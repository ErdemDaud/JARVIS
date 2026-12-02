"""Everything that has been said, kept.

Until now a conversation lived in the agent's memory and died with the process.
This is the durable side of it: conversations grouped by the day they happened
on, each turn recorded with what it cost and whether it went well, and a vector
for every thing the user said so the pool can later be asked what they actually
keep coming back for.

SQLite rather than a vector database on purpose. One person generates a few
thousand turns a year; at that size a table and a numpy dot product beat a
service, and the whole record stays a single file that can be deleted.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field

from .settings import DATA_DIR

DB_PATH = DATA_DIR / "conversations.db"

# A pause longer than this starts a new conversation. Long enough to survive
# making a coffee, short enough that this morning and tonight are not one thread.
IDLE_ROLLOVER_SECONDS = 2 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL DEFAULT '',
    day         TEXT NOT NULL,              -- local YYYY-MM-DD, for grouping
    started_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    pinned      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS turns (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    at              REAL NOT NULL,
    role            TEXT NOT NULL,          -- user | assistant
    text            TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT '',   -- voice | text | phone
    model           TEXT NOT NULL DEFAULT '',
    model_role      TEXT NOT NULL DEFAULT '',
    provider        TEXT NOT NULL DEFAULT '',
    latency         REAL NOT NULL DEFAULT 0,
    tools           TEXT NOT NULL DEFAULT '[]',
    ok              INTEGER NOT NULL DEFAULT 1,
    problems        TEXT NOT NULL DEFAULT '[]'  -- discarded, tool_error, fallback…
);

CREATE TABLE IF NOT EXISTS vectors (
    turn_id INTEGER PRIMARY KEY REFERENCES turns(id) ON DELETE CASCADE,
    model   TEXT NOT NULL,
    dims    INTEGER NOT NULL,
    vector  BLOB NOT NULL
);

CREATE INDEX IF NOT EXISTS turns_by_conversation ON turns(conversation_id, at);
CREATE INDEX IF NOT EXISTS conversations_by_day ON conversations(day, updated_at);
"""


@dataclass
class Turn:
    role: str
    text: str
    at: float = 0.0
    source: str = ""
    model: str = ""
    model_role: str = ""
    provider: str = ""
    latency: float = 0.0
    tools: list = field(default_factory=list)
    ok: bool = True
    problems: list = field(default_factory=list)


class ConversationStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: int | None = None
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(DB_PATH, timeout=10.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        # The embedding worker writes vectors while the sidebar reads the list.
        # In the default journal mode those block each other; write-ahead
        # logging lets them run at once, which is the whole difference between
        # a sidebar that opens instantly and one that occasionally hangs.
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        return db

    # ── choosing which conversation is live ────────────────────────────
    @staticmethod
    def recording() -> bool:
        from .settings import settings

        return bool(settings.get("insight.enabled", False))

    def current_id(self) -> int:
        """The conversation new turns land in, opening one if needed."""
        with self._lock:
            if self._current is not None:
                return self._current

            with self._connect() as db:
                row = db.execute(
                    "SELECT id, updated_at FROM conversations ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
            # Resuming the last thread is right after a restart, but not after a
            # night's gap — that is a new day and a new conversation.
            if row and time.time() - row["updated_at"] < IDLE_ROLLOVER_SECONDS:
                self._current = row["id"]
            else:
                self._current = self._create()
            return self._current

    def _create(self, title: str = "") -> int:
        now = time.time()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        with self._connect() as db:
            cur = db.execute(
                "INSERT INTO conversations (title, day, started_at, updated_at) VALUES (?,?,?,?)",
                (title, day, now, now),
            )
            return int(cur.lastrowid)

    def start_new(self, title: str = "") -> int:
        with self._lock:
            self._current = self._create(title)
            return self._current

    def open(self, conversation_id: int) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT id FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row is None:
            return False
        with self._lock:
            self._current = int(conversation_id)
        return True

    # ── writing ────────────────────────────────────────────────────────
    def record(self, turn: Turn) -> int:
        """Write a turn down, unless recording is switched off.

        Returns 0 when nothing was written, so callers need no second check.
        """
        if not self.recording():
            return 0

        conversation_id = self.current_id()
        at = turn.at or time.time()
        with self._connect() as db:
            cur = db.execute(
                """INSERT INTO turns
                   (conversation_id, at, role, text, source, model, model_role,
                    provider, latency, tools, ok, problems)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (conversation_id, at, turn.role, turn.text, turn.source, turn.model,
                 turn.model_role, turn.provider, turn.latency,
                 json.dumps(turn.tools, ensure_ascii=False), int(turn.ok),
                 json.dumps(turn.problems, ensure_ascii=False)),
            )
            db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (at, conversation_id))

            # The first thing said names the thread, until something renames it.
            if turn.role == "user":
                row = db.execute(
                    "SELECT title FROM conversations WHERE id = ?", (conversation_id,)
                ).fetchone()
                if row and not row["title"]:
                    db.execute(
                        "UPDATE conversations SET title = ? WHERE id = ?",
                        (_title_from(turn.text), conversation_id),
                    )
            return int(cur.lastrowid)

    def store_vector(self, turn_id: int, model: str, vector) -> None:
        import numpy as np

        array = np.asarray(vector, dtype=np.float32)
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO vectors (turn_id, model, dims, vector) VALUES (?,?,?,?)",
                (turn_id, model, int(array.size), array.tobytes()),
            )

    def rename(self, conversation_id: int, title: str) -> bool:
        with self._connect() as db:
            cur = db.execute(
                "UPDATE conversations SET title = ? WHERE id = ?",
                (title.strip()[:80], conversation_id),
            )
            return cur.rowcount > 0

    def delete(self, conversation_id: int) -> bool:
        with self._connect() as db:
            cur = db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        with self._lock:
            if self._current == conversation_id:
                self._current = None
        return cur.rowcount > 0

    def forget_recent(self, exchanges: int = 1) -> int:
        """Erase the last few exchanges from the record entirely.

        For the moment after something was said that should not have been kept.
        The rows go, and the vectors with them, so neither the transcript nor a
        semantic search can bring it back.
        """
        conversation_id = self._current
        if conversation_id is None:
            # Nothing is open in this process yet — a fresh start, or a restart
            # since the thing being taken back was said. Fall back to the most
            # recent thread rather than refusing, because "forget that" is asked
            # about what was just said, not about whatever is loaded.
            with self._connect() as db:
                row = db.execute(
                    "SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
            if row is None:
                return 0
            conversation_id = row["id"]

        wanted = max(1, exchanges) * 2      # a user turn and its reply
        with self._connect() as db:
            rows = db.execute(
                "SELECT id FROM turns WHERE conversation_id = ? ORDER BY at DESC LIMIT ?",
                (conversation_id, wanted),
            ).fetchall()
            if not rows:
                return 0
            ids = [r["id"] for r in rows]
            marks = ",".join("?" * len(ids))
            db.execute(f"DELETE FROM vectors WHERE turn_id IN ({marks})", ids)
            db.execute(f"DELETE FROM turns WHERE id IN ({marks})", ids)

            # A thread with nothing left in it should not linger in the list.
            left = db.execute(
                "SELECT COUNT(*) AS n FROM turns WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()["n"]
            if left == 0:
                db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
                self._current = None
        return len(ids)

    def wipe(self) -> int:
        with self._connect() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM conversations").fetchone()["n"]
            db.execute("DELETE FROM conversations")
        with self._lock:
            self._current = None
        return int(count)

    # ── reading ────────────────────────────────────────────────────────
    def by_day(self, limit: int = 200) -> list[dict]:
        """Conversations newest first, carrying the day they belong to."""
        with self._connect() as db:
            rows = db.execute(
                """SELECT c.id, c.title, c.day, c.started_at, c.updated_at, c.pinned,
                          COUNT(t.id) AS turns
                   FROM conversations c
                   LEFT JOIN turns t ON t.conversation_id = c.id
                   GROUP BY c.id
                   HAVING turns > 0
                   ORDER BY c.updated_at DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        current = self._current
        return [{**dict(r), "active": r["id"] == current} for r in rows]

    def transcript(self, conversation_id: int, limit: int = 400) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT role, text, at, source, model, tools, ok
                   FROM turns WHERE conversation_id = ? ORDER BY at LIMIT ?""",
                (conversation_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def summary(self, conversation_id: int) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                """SELECT c.id, c.title, c.day, c.started_at, c.updated_at,
                          COUNT(t.id) AS turns
                   FROM conversations c LEFT JOIN turns t ON t.conversation_id = c.id
                   WHERE c.id = ? GROUP BY c.id""",
                (conversation_id,),
            ).fetchone()
        return dict(row) if row else None

    def vectors(self, role: str = "user"):
        """Every stored vector with its turn, for clustering or search."""
        import numpy as np

        with self._connect() as db:
            rows = db.execute(
                """SELECT v.turn_id, v.dims, v.vector, t.text, t.at, t.conversation_id
                   FROM vectors v JOIN turns t ON t.id = v.turn_id
                   WHERE t.role = ?""",
                (role,),
            ).fetchall()
        if not rows:
            return [], np.zeros((0, 0), dtype=np.float32)

        meta = [{"turn_id": r["turn_id"], "text": r["text"], "at": r["at"],
                 "conversation_id": r["conversation_id"]} for r in rows]
        matrix = np.vstack([np.frombuffer(r["vector"], dtype=np.float32) for r in rows])
        return meta, matrix

    def pending_vectors(self, limit: int = 200) -> list[tuple[int, str]]:
        """User turns that have not been embedded yet."""
        with self._connect() as db:
            rows = db.execute(
                """SELECT t.id, t.text FROM turns t
                   LEFT JOIN vectors v ON v.turn_id = t.id
                   WHERE v.turn_id IS NULL AND t.role = 'user' AND length(t.text) > 3
                   ORDER BY t.at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [(r["id"], r["text"]) for r in rows]

    # ── what it is all for ─────────────────────────────────────────────
    def usage(self, days: int = 30) -> dict:
        """What the assistant is actually being asked to do, and where it fails."""
        since = time.time() - days * 86400
        with self._connect() as db:
            totals = db.execute(
                """SELECT COUNT(*) AS turns,
                          SUM(CASE WHEN role='user' THEN 1 ELSE 0 END) AS asks,
                          SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS failures,
                          AVG(CASE WHEN role='assistant' AND latency>0 THEN latency END) AS mean_latency
                   FROM turns WHERE at >= ?""",
                (since,),
            ).fetchone()

            by_model = db.execute(
                """SELECT model, model_role, COUNT(*) AS turns,
                          SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS failures,
                          AVG(latency) AS mean_latency
                   FROM turns WHERE role='assistant' AND at >= ? AND model <> ''
                   GROUP BY model ORDER BY turns DESC""",
                (since,),
            ).fetchall()

            by_source = db.execute(
                """SELECT source, COUNT(*) AS turns FROM turns
                   WHERE role='user' AND at >= ? AND source <> ''
                   GROUP BY source ORDER BY turns DESC""",
                (since,),
            ).fetchall()

            rows = db.execute(
                "SELECT tools, problems FROM turns WHERE role='assistant' AND at >= ?",
                (since,),
            ).fetchall()

        tool_counts: dict[str, int] = {}
        problem_counts: dict[str, int] = {}
        for row in rows:
            for name in json.loads(row["tools"] or "[]"):
                tool_counts[name] = tool_counts.get(name, 0) + 1
            for name in json.loads(row["problems"] or "[]"):
                problem_counts[name] = problem_counts.get(name, 0) + 1

        return {
            "days": days,
            "turns": totals["turns"] or 0,
            "asks": totals["asks"] or 0,
            "failures": totals["failures"] or 0,
            "mean_latency": round(totals["mean_latency"] or 0, 2),
            "models": [dict(r) for r in by_model],
            "sources": [dict(r) for r in by_source],
            "tools": sorted(tool_counts.items(), key=lambda kv: -kv[1]),
            "problems": sorted(problem_counts.items(), key=lambda kv: -kv[1]),
        }


def _title_from(text: str) -> str:
    """A thread's name is the first thing said in it, trimmed to fit a list."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= 48:
        return cleaned
    return cleaned[:48].rsplit(" ", 1)[0] + "…"


store = ConversationStore()
