"""Reading whatever the user dropped on the window.

The model never receives a whole document. It asks for pages or searches for a
phrase, and gets back only what it asked for — which is what keeps a 60-page
datasheet usable inside an 8k context.
"""

from __future__ import annotations

import asyncio
import re

from .. import documents
from .registry import registry

# One tool result should not eat the whole window.
MAX_RESULT_CHARS = 6000


def _clip(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[:MAX_RESULT_CHARS].rsplit(" ", 1)[0] + " […]"


@registry.register(
    "list_documents",
    "List the documents the user has dropped on the window, with their page counts.",
    group="documents",
    examples=["What documents do you have?", "Which files did I give you?"],
)
def list_documents() -> dict:
    docs = documents.store.all()
    if not docs:
        return {"ok": True, "summary": "Nothing has been dropped on the window yet.", "documents": []}

    parts = [f"{d.name}, {d.page_count} pages" for d in docs]
    return {
        "ok": True,
        "summary": "Open documents: " + "; ".join(parts) + ".",
        "documents": [d.summary() for d in docs],
    }


@registry.register(
    "read_document",
    "Read specific pages of an open document. Use this before answering anything "
    "about a file the user dropped in.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Document name or part of it. Leave empty for the most recent one.",
            },
            "page": {"type": "integer", "minimum": 1, "description": "First page to read. Defaults to 1."},
            "pages": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2,
                      "description": "How many pages to read from there."},
        },
    },
    group="documents",
    examples=["Read the datasheet", "What does page 3 say?"],
)
def read_document(name: str = "", page: int = 1, pages: int = 2) -> dict:
    doc = documents.store.get(name)
    if doc is None:
        return {"ok": False, "summary": _not_found(name)}

    page = max(1, int(page or 1))
    span = max(1, min(5, int(pages or 2)))
    if page > doc.page_count:
        return {
            "ok": False,
            "summary": f"{doc.name} has {doc.page_count} pages, so there is no page {page}.",
        }

    last = min(doc.page_count, page + span - 1)
    body = "\n\n".join(f"[page {n}]\n{doc.pages[n - 1]}" for n in range(page, last + 1))
    remaining = doc.page_count - last

    summary = f"{doc.name}, pages {page} to {last} of {doc.page_count}."
    if remaining:
        summary += f" {remaining} pages remain."
    return {
        "ok": True,
        "summary": summary,
        "document": doc.name,
        "page_range": [page, last],
        "page_count": doc.page_count,
        "text": _clip(body),
    }


@registry.register(
    "search_document",
    "Find a word or phrase inside an open document and read the surrounding text. "
    "Faster than paging through when looking for one specific detail, such as a pin "
    "number, a voltage rating or a part code.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The word or phrase to find."},
            "name": {"type": "string", "description": "Document name, or empty for the most recent one."},
            "matches": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
        },
        "required": ["query"],
    },
    group="documents",
    examples=["Find the supply voltage in the datasheet", "Search the plan for 'ground'"],
)
def search_document(query: str, name: str = "", matches: int = 4) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "summary": "No search term was given."}

    doc = documents.store.get(name)
    if doc is None:
        return {"ok": False, "summary": _not_found(name)}

    limit = max(1, min(8, int(matches or 4)))
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    hits = []
    for number, text in enumerate(doc.pages, start=1):
        for found in pattern.finditer(text):
            start = max(0, found.start() - 220)
            end = min(len(text), found.end() + 220)
            hits.append({"page": number, "excerpt": text[start:end].strip()})
            if len(hits) >= limit:
                break
        if len(hits) >= limit:
            break

    if not hits:
        return {
            "ok": True,
            "summary": f"'{query}' does not appear in {doc.name}.",
            "document": doc.name,
            "matches": [],
        }

    body = "\n\n".join(f"[page {h['page']}]\n…{h['excerpt']}…" for h in hits)
    pages_hit = sorted({h["page"] for h in hits})
    return {
        "ok": True,
        "summary": f"'{query}' appears in {doc.name} on page{'s' if len(pages_hit) > 1 else ''} "
                   + ", ".join(str(p) for p in pages_hit) + ".",
        "document": doc.name,
        "matches": hits,
        "text": _clip(body),
    }


@registry.register(
    "look_at_page",
    "Look at a page that has no selectable text — a schematic, a scanned plan or a "
    "drawing — by rendering it and reading it with the vision model. Use this when "
    "read_document reports a page is an image.",
    {
        "type": "object",
        "properties": {
            "page": {"type": "integer", "minimum": 1, "description": "Which page to look at."},
            "name": {"type": "string", "description": "Document name, or empty for the most recent."},
            "question": {
                "type": "string",
                "description": "What to look for. Leave empty for a full description.",
            },
        },
        "required": ["page"],
    },
    group="documents",
    examples=["Look at page 4 of the plan", "What is on the schematic page?"],
)
async def look_at_page(page: int, name: str = "", question: str = "") -> dict:
    import base64

    from ..llm import vision

    doc = documents.store.get(name)
    if doc is None:
        return {"ok": False, "summary": _not_found(name)}

    try:
        png = await asyncio.to_thread(documents.render_page, doc, int(page))
    except ValueError as exc:
        return {"ok": False, "summary": str(exc)}
    except Exception as exc:
        return {"ok": False, "summary": f"I could not render page {page}: {exc}"}

    prompt = question.strip() or (
        "Describe this page completely and literally. If it is a schematic or a circuit "
        "diagram, transcribe every component designator, value, pin name and connection, "
        "and describe how the parts are wired. Do not speculate about what you cannot see."
    )
    result = await vision.describe_image(base64.b64encode(png).decode("ascii"), prompt)
    if not result.get("ok"):
        return {"ok": False, "summary": result.get("summary", "No model here can see images.")}

    return {
        "ok": True,
        "summary": f"Page {page} of {doc.name}: {result['text'][:280]}",
        "document": doc.name,
        "page": int(page),
        "text": _clip(result["text"]),
    }


@registry.register(
    "close_document",
    "Forget a document that was dropped in, or all of them.",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Document to close. Empty closes the most recent."},
            "all": {"type": "boolean", "default": False, "description": "Close every open document."},
        },
    },
    group="documents",
    examples=["Close the datasheet", "Forget the documents"],
)
def close_document(name: str = "", all: bool = False) -> dict:
    from ..bus import bus

    if all:
        count = len(documents.store.all())
        documents.store.clear()
        bus.emit("documents.changed", documents=[])
        return {"ok": True, "summary": f"Closed {count} document{'s' if count != 1 else ''}."}

    doc = documents.store.remove(name)
    if doc is None:
        return {"ok": False, "summary": _not_found(name)}
    bus.emit("documents.changed", documents=[d.summary() for d in documents.store.all()])
    return {"ok": True, "summary": f"Closed {doc.name}."}


def _not_found(name: str) -> str:
    open_docs = documents.store.all()
    if not open_docs:
        return "Nothing has been dropped on the window yet."
    names = ", ".join(d.name for d in open_docs)
    if name:
        return f"I have no document matching '{name}'. Open right now: {names}."
    return f"Open right now: {names}."
