"""Durable notes.

Anything JARVIS is told to remember lands in data/memory.json and a short digest
is folded into the system prompt on every turn, so recall works even on a small
local model that has no context of previous sessions.
"""

from __future__ import annotations

import datetime as dt
import json
import threading

from ..settings import DATA_DIR
from .registry import registry

MEMORY_PATH = DATA_DIR / "memory.json"
_lock = threading.Lock()
_DIGEST_LIMIT = 12


def _load() -> list[dict]:
    if not MEMORY_PATH.exists():
        return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _store(entries: list[dict]) -> None:
    try:
        MEMORY_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"[memory] write failed: {exc}")


def digest() -> str:
    """A compact block of remembered facts for the system prompt."""
    entries = _load()[-_DIGEST_LIMIT:]
    if not entries:
        return ""
    return "\n".join(f"- {e['text']}" for e in entries)


@registry.register(
    "remember",
    "Store a fact, preference or instruction for future sessions. Use whenever the user "
    "says to remember something.",
    {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "The fact, phrased so it stands alone."},
            "tag": {"type": "string", "description": "Optional category, e.g. 'preference'."},
        },
        "required": ["text"],
    },
    group="memory",
    examples=["Remember that my desk setup uses two monitors"],
)
def remember(text: str, tag: str = "") -> dict:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "summary": "There was nothing to remember."}
    with _lock:
        entries = _load()
        entries.append(
            {"text": text, "tag": tag.strip(), "created": dt.datetime.now().isoformat(timespec="seconds")}
        )
        _store(entries)
    return {"ok": True, "summary": "Noted.", "count": len(entries)}


@registry.register(
    "recall",
    "Search stored notes. Omit the query to list everything remembered.",
    {
        "type": "object",
        "properties": {"query": {"type": "string"}},
    },
    group="memory",
    examples=["What do you remember about my setup?"],
)
def recall(query: str = "") -> dict:
    entries = _load()
    needle = (query or "").strip().lower()
    if needle:
        entries = [e for e in entries if needle in e["text"].lower() or needle in e.get("tag", "").lower()]
    if not entries:
        return {"ok": True, "summary": "Nothing on file for that.", "notes": []}
    spoken = "; ".join(e["text"] for e in entries[-8:])
    return {"ok": True, "summary": spoken, "notes": entries}


@registry.register(
    "forget",
    "Delete stored notes matching a phrase, or clear the whole store with all=true.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "all": {"type": "boolean", "default": False},
        },
    },
    group="memory",
)
def forget(query: str = "", all: bool = False) -> dict:
    with _lock:
        entries = _load()
        if all:
            _store([])
            return {"ok": True, "summary": f"Cleared {len(entries)} notes."}

        needle = (query or "").strip().lower()
        if not needle:
            return {"ok": False, "summary": "Say what should be forgotten."}
        kept = [e for e in entries if needle not in e["text"].lower()]
        removed = len(entries) - len(kept)
        _store(kept)
    if removed:
        return {"ok": True, "summary": f"Forgot {removed} note{'s' if removed > 1 else ''}."}
    return {"ok": False, "summary": "No notes matched that."}
