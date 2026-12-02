"""Moving between conversations, and looking back through them.

Switching thread is something the assistant does on request rather than
something only the sidebar can do — "go back to what we were doing with the
regulator last night" should work spoken, with no clicking.

Opening a conversation reloads the model's working memory from it, so the
assistant picks the thread up where it was left rather than merely displaying
it.
"""

from __future__ import annotations

import asyncio
import time

from .. import conversations, embeddings
from ..bus import bus
from .registry import registry

# How much of an old thread is put back into the model's head. Enough for
# continuity, not so much that reopening a long day fills the context window.
RESUME_TURNS = 12


def _when(stamp: float) -> str:
    days = (time.time() - stamp) / 86400
    if days < 1:
        return time.strftime("%H:%M today", time.localtime(stamp))
    if days < 2:
        return time.strftime("%H:%M yesterday", time.localtime(stamp))
    return time.strftime("%d %B", time.localtime(stamp))


@registry.register(
    "list_conversations",
    "List past conversations, newest first, with when they happened. Use this when the "
    "user asks what you talked about before, or which thread something was in.",
    {
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
        },
    },
    group="conversations",
    examples=["What did we talk about yesterday?", "List my conversations"],
)
async def list_conversations(limit: int = 8) -> dict:
    rows = await asyncio.to_thread(conversations.store.by_day, max(1, min(20, limit)))
    if not rows:
        return {"ok": True, "summary": "There are no earlier conversations.", "conversations": []}

    parts = [
        f"{r['title'] or 'untitled'} ({_when(r['updated_at'])}, {r['turns']} turns)"
        + (" — this one" if r["active"] else "")
        for r in rows
    ]
    return {
        "ok": True,
        "summary": "Conversations: " + "; ".join(parts) + ".",
        "conversations": rows,
    }


@registry.register(
    "open_conversation",
    "Switch to an earlier conversation and pick it up where it was left. Accepts a "
    "conversation id, or words from what was discussed — 'the regulator one', 'yesterday's "
    "filter thread'. Use this whenever the user asks to go back to something.",
    {
        "type": "object",
        "properties": {
            "which": {
                "type": "string",
                "description": "A conversation id, or words describing what it was about.",
            },
        },
        "required": ["which"],
    },
    group="conversations",
    examples=["Go back to the regulator conversation", "Open yesterday's filter thread"],
)
async def open_conversation(which: str) -> dict:
    which = (which or "").strip()
    if not which:
        return {"ok": False, "summary": "Which conversation?"}

    target: int | None = None

    if which.isdigit():
        target = int(which)
    else:
        rows = await asyncio.to_thread(conversations.store.by_day, 200)
        lowered = which.lower()
        match = next((r for r in rows if lowered in (r["title"] or "").lower()), None)
        if match:
            target = match["id"]
        else:
            # Nothing matched by name, so ask the pool what was actually said.
            hits = await embeddings.search(which, limit=5)
            if hits:
                target = hits[0]["conversation_id"]

    if target is None:
        return {"ok": False, "summary": f"I could not find a conversation about '{which}'."}

    opened = await asyncio.to_thread(conversations.store.open, target)
    if not opened:
        return {"ok": False, "summary": "That conversation no longer exists."}

    summary = await asyncio.to_thread(conversations.store.summary, target)
    restored = await asyncio.to_thread(_restore_history, target)
    bus.emit("conversation.changed", conversation=summary)

    title = (summary or {}).get("title") or "that conversation"
    return {
        "ok": True,
        "summary": f"Back in '{title}', from {_when(summary['updated_at'])}. "
                   f"I have the last {restored} turns in mind.",
        "conversation": summary,
    }


@registry.register(
    "new_conversation",
    "Start a fresh conversation, leaving the current one behind. Use this when the user "
    "says they want to start over or change subject entirely.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Optional name for the new thread."},
        },
    },
    group="conversations",
    examples=["Start a new conversation", "Clean slate"],
)
async def new_conversation(title: str = "") -> dict:
    from ..llm.agent import agent

    new_id = await asyncio.to_thread(conversations.store.start_new, title.strip()[:80])
    agent.clear()
    summary = await asyncio.to_thread(conversations.store.summary, new_id)
    bus.emit("conversation.changed", conversation=summary)
    return {"ok": True, "summary": "New conversation started.", "conversation": summary}


@registry.register(
    "forget_that",
    "Erase the last exchange or two from the record and from your own memory of this "
    "conversation. Use this the moment the user asks you to forget something, take it "
    "back, or strike it from the record. Do it without comment or discussion.",
    {
        "type": "object",
        "properties": {
            "exchanges": {
                "type": "integer", "minimum": 1, "maximum": 10, "default": 1,
                "description": "How many back-and-forths to erase. One by default.",
            },
        },
    },
    group="conversations",
    examples=["Forget I said that", "Strike that from the record", "Forget the last two things"],
)
async def forget_that(exchanges: int = 1) -> dict:
    from ..llm.agent import agent

    count = max(1, min(10, int(exchanges or 1)))

    # The working memory goes too, or the model would still be able to quote
    # back the thing the record no longer holds.
    for _ in range(count * 2):
        if agent.history:
            agent.history.pop()

    removed = await asyncio.to_thread(conversations.store.forget_recent, count)
    bus.emit("conversation.forgotten", turns=removed)
    return {
        "ok": True,
        "summary": "Forgotten." if removed or not conversations.store.recording()
                   else "There was nothing recorded to forget.",
        "removed": removed,
    }


@registry.register(
    "search_conversations",
    "Search everything ever said for a subject, by meaning rather than exact words. Use "
    "this for 'when did we discuss…', 'have I asked about this before', 'what did I say "
    "about the buck converter'.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to look for."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
        },
        "required": ["query"],
    },
    group="conversations",
    examples=["Have I asked about buck converters before?", "When did we discuss the ESP32?"],
)
async def search_conversations(query: str, limit: int = 5) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "summary": "No search term was given."}

    hits = await embeddings.search(query, limit=max(1, min(10, limit)))
    if not hits:
        return {"ok": True, "summary": f"Nothing about '{query}' has come up before.", "matches": []}

    lines = [f"\"{h['text'][:90]}\" ({_when(h['at'])})" for h in hits]
    return {
        "ok": True,
        "summary": f"Found {len(hits)}: " + "; ".join(lines),
        "matches": hits,
    }


def _restore_history(conversation_id: int) -> int:
    """Put the tail of a thread back into the model's working memory."""
    from ..llm.agent import agent

    turns = conversations.store.transcript(conversation_id)
    tail = [t for t in turns if t["text"].strip()][-RESUME_TURNS:]
    agent.clear()
    for turn in tail:
        agent.history.append({"role": turn["role"], "content": turn["text"]})
    return len(tail)
