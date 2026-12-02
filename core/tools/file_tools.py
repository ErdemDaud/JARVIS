"""Finding a document the user names out loud.

Dragging a file onto the window means reaching for the mouse. Naming it does
not — "open my CV from the desktop" should be enough, and that is what this is
for.

The search is deliberately narrow. It looks in the handful of folders people
actually keep documents in, never the whole disk: a model that can read any
path is a much larger thing to hand over than one that can read the desktop,
and the wider search would also be slower and full of noise.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from .. import documents
from ..bus import bus
from .registry import registry

# How deep below each root to look. Two levels catches Desktop/Work/plan.pdf
# without descending into a source tree someone happens to keep in Documents.
MAX_DEPTH = 2

# Source trees living on the desktop would otherwise fill the index with
# READMEs and config files nobody means when they say "open my plan".
SKIP_DIRS = {
    "node_modules", "__pycache__", "venv", ".venv", "env", ".git", "dist", "build",
    "site-packages", "AppData", ".idea", ".vscode",
}
MAX_CANDIDATES = 4000
INDEX_TTL_SECONDS = 60

_index: list[Path] = []
_indexed_at = 0.0


def search_roots() -> list[Path]:
    """Desktop, Documents and Downloads — including OneDrive's localised copies."""
    home = Path.home()
    roots: list[Path] = []

    for name in ("Desktop", "Documents", "Downloads"):
        candidate = home / name
        if candidate.is_dir():
            roots.append(candidate)

    # OneDrive redirects these and localises their names, so a Turkish Windows
    # keeps the real desktop in OneDrive/Masaüstü while ~/Desktop still exists.
    onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if onedrive:
        base = Path(onedrive)
        if base.is_dir():
            for child in base.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    roots.append(child)

    seen: set[str] = set()
    unique = []
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _walk(root: Path, depth: int) -> list[Path]:
    if depth > MAX_DEPTH:
        return []
    found: list[Path] = []
    try:
        for entry in root.iterdir():
            if entry.name.startswith(".") or entry.name.startswith("~$"):
                continue
            if entry.is_file():
                if entry.suffix.lower() in documents.SUPPORTED:
                    found.append(entry)
            elif entry.is_dir():
                if entry.name in SKIP_DIRS:
                    continue
                # A folder with a .git in it is a code checkout, not paperwork.
                if (entry / ".git").exists():
                    continue
                found.extend(_walk(entry, depth + 1))
            if len(found) > MAX_CANDIDATES:
                break
    except (PermissionError, OSError):
        pass
    return found


def build_index(force: bool = False) -> list[Path]:
    """Every readable document under the search roots, cached briefly."""
    global _index, _indexed_at
    if not force and _index and time.time() - _indexed_at < INDEX_TTL_SECONDS:
        return _index

    files: list[Path] = []
    for root in search_roots():
        files.extend(_walk(root, 0))
    _index = files
    _indexed_at = time.time()
    return _index


def _score(path: Path, terms: list[str]) -> int:
    """How well a filename answers the words the user said.

    Every term must appear somewhere, so "erdem cv" cannot match a file that is
    merely called "cv-template". Beyond that, an exact stem beats a prefix,
    which beats a scattered match, and newer files win ties.
    """
    stem = path.stem.lower()
    haystack = f"{stem} {path.suffix.lower()}"
    if not all(term in haystack for term in terms):
        return 0

    joined = " ".join(terms)
    score = 10
    if stem == joined:
        score += 100
    elif stem.startswith(joined):
        score += 60
    elif joined in stem:
        score += 40
    # A short name that matches is more likely the one meant than a long one
    # that merely contains the words.
    score += max(0, 30 - len(stem) // 2)
    return score


def _rank(terms: list[str], require_all: bool, limit: int) -> list[Path]:
    scored = []
    for path in build_index():
        value = _score(path, terms) if require_all else _loose_score(path, terms)
        if value:
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = 0.0
            scored.append((value, modified, path))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored[:limit]]


def _loose_score(path: Path, terms: list[str]) -> int:
    """Score a partial match, for when no filename contains every word.

    People describe files by what they are, not what they are called: someone
    who says "erdem CV" may well have saved it as "Erdem Daud.pdf". Offering
    that as a candidate beats answering "I found nothing".
    """
    stem = path.stem.lower()
    hits = sum(1 for term in terms if term in stem)
    if not hits:
        return 0
    return hits * 8 + max(0, 20 - len(stem) // 2)


def find(query: str, limit: int = 5) -> list[Path]:
    terms = [t for t in query.lower().replace("_", " ").replace("-", " ").split() if t]
    if not terms:
        return []

    strict = _rank(terms, require_all=True, limit=limit)
    return strict or _rank(terms, require_all=False, limit=limit)


@registry.register(
    "open_local_document",
    "Find a document by name in the user's Desktop, Documents or Downloads and open it "
    "for reading. Use this whenever the user refers to a file they have not dropped on "
    "the window — 'open my CV', 'the plan on my desktop', 'that datasheet in downloads'. "
    "Once it is open, read it with read_document or search_document.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "What the user called the file, such as 'erdem cv' or 'motor plan'.",
            }
        },
        "required": ["name"],
    },
    group="documents",
    examples=["Open my CV from the desktop", "Find the datasheet in my downloads"],
)
async def open_local_document(name: str) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "summary": "No file name was given."}

    matches = await asyncio.to_thread(find, name)
    if not matches:
        roots = ", ".join(r.name for r in search_roots()[:3])
        return {
            "ok": False,
            "summary": f"I found nothing called '{name}' in {roots}.",
        }

    if len(matches) > 1:
        # Two files with the same words in the name is exactly when guessing is
        # wrong, so the choice goes back to the user.
        best, runner_up = matches[0], matches[1]
        if _score(best, name.lower().split()) == _score(runner_up, name.lower().split()):
            listing = "; ".join(f"{p.name} in {p.parent.name}" for p in matches[:4])
            return {
                "ok": False,
                "summary": f"Several files match '{name}': {listing}. Which one?",
                "candidates": [str(p) for p in matches[:4]],
            }

    target = matches[0]
    try:
        data = await asyncio.to_thread(target.read_bytes)
    except OSError as exc:
        return {"ok": False, "summary": f"I could not read {target.name}: {exc}"}

    try:
        if target.suffix.lower() in documents.IMAGE_TYPES:
            from ..server import _read_image

            doc = await _read_image(target.name, data)
        else:
            doc = await asyncio.to_thread(documents.store.add, target.name, data)
    except ValueError as exc:
        return {"ok": False, "summary": str(exc)}
    except Exception as exc:
        return {"ok": False, "summary": f"I could not open {target.name}: {exc}"}

    inventory = [d.summary() for d in documents.store.all()]
    bus.emit("documents.added", document=doc.summary(), documents=inventory)
    bus.emit("documents.changed", documents=inventory)

    where = target.parent.name
    if doc.kind == "image":
        summary = f"Opened {target.name} from {where} and looked at it."
    else:
        plural = "" if doc.page_count == 1 else "s"
        summary = f"Opened {target.name} from {where}: {doc.page_count} page{plural}."
    return {"ok": True, "summary": summary, "document": doc.name, "path": str(target)}


@registry.register(
    "list_local_documents",
    "List the documents sitting in the user's Desktop, Documents and Downloads folders.",
    {
        "type": "object",
        "properties": {
            "filter": {"type": "string", "description": "Optional word the name must contain."},
        },
    },
    group="documents",
    examples=["What PDFs do I have on my desktop?", "What files can you open?"],
)
async def list_local_documents(filter: str = "") -> dict:
    files = await asyncio.to_thread(build_index)
    needle = (filter or "").strip().lower()
    if needle:
        files = [p for p in files if needle in p.name.lower()]

    if not files:
        return {"ok": True, "summary": "There are no readable documents in those folders.", "files": []}

    newest = sorted(files, key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:12]
    listing = "; ".join(f"{p.name} in {p.parent.name}" for p in newest)
    return {
        "ok": True,
        "summary": f"{len(files)} document{'s' if len(files) != 1 else ''} available. Most recent: {listing}.",
        "files": [str(p) for p in newest],
    }
