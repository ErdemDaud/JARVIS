"""The reasoning loop: prompt, stream, call tools, stream again.

Text is emitted twice — once as raw deltas for the on-screen transcript, and once
as completed sentences, which is what the speech engine consumes. Speaking
sentence-by-sentence while the model is still writing is what makes the reply
start almost immediately.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, Awaitable, Callable

from ..bus import bus
from ..settings import settings
from ..tools import registry
from .anthropic_provider import AnthropicProvider
from .base import Chunk, Provider, ProviderError, ToolCall
from .groq_provider import GroqProvider
from .ollama_provider import OllamaProvider
from .prompts import build_system_prompt

MAX_TOOL_ROUNDS = 4
CONFIRMATION_TIMEOUT = 45.0

PROVIDERS: dict[str, Provider] = {
    "ollama": OllamaProvider(),
    "groq": GroqProvider(),
    "anthropic": AnthropicProvider(),
}

_SENTENCE_END = re.compile(r"([.!?…]+[\"')\]]*)(\s|$)")
_ABBREVIATIONS = ("mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "st.", "e.g.", "i.e.", "vs.")


_WORD_SPLIT = re.compile(r"[^A-Za-z0-9’']+")
_SYMBOLS = re.compile(r"[^A-Za-z0-9\s.,;:!?'’-]")
# Template leakage, not LaTeX. An earlier version listed "end{" here, which
# matched \end{equation} and threw away every correct answer that showed its
# working.
_BREAKAGE_MARKERS = ("<|", "</s", "href=", "/usr/", "im_end", "im_start")

# Maths and markdown are stripped before symbol density is measured. A worked
# answer — R = (12 - 2.1) / 0.02 wrapped in \[ ... \] — is thick with braces,
# backslashes and dollar signs, and reads as corruption to a naive count. That
# is exactly the kind of answer the technical model is meant to give.
_NOTATION = re.compile(
    r"```.*?```"                     # fenced code
    r"|`[^`]*`"                      # inline code
    r"|\$\$.*?\$\$"                # $$ display maths $$
    r"|\$[^\$\n]*\$"                 # $ inline maths $
    r"|\\\[.*?\\\]"                  # escaped display maths
    r"|\\\(.*?\\\)"                  # escaped inline maths
    r"|\\[a-zA-Z]+{?[^}]*}?"          # LaTeX commands
    r"|[*_#>|]+",                    # markdown furniture
    re.S,
)

DEGENERATE_MIN_WORDS = 40


def looks_degenerate(text: str) -> bool:
    """Spot a local model that has come off the rails.

    Small quantised models occasionally emit long runs of punctuation soup or
    the same phrase over and over — usually after a bad runner load. Speaking
    that aloud is worse than saying nothing, so it is caught and reported.
    """
    words = [w.lower() for w in _WORD_SPLIT.split(text) if w]
    if len(words) < DEGENERATE_MIN_WORDS:
        return False

    # Density is measured on prose only. Formulae and code are the shape of a
    # good technical answer, not evidence of a broken one.
    prose = _NOTATION.sub(" ", text)
    symbol_density = len(_SYMBOLS.findall(prose)) / max(1, len(prose))
    unique_ratio = len(set(words)) / len(words)
    bigrams = list(zip(words, words[1:]))
    repeat_ratio = max(bigrams.count(b) for b in set(bigrams)) / len(bigrams) if bigrams else 0
    markers = sum(text.count(m) for m in _BREAKAGE_MARKERS)

    # A worked calculation says "resistor", "voltage", "R" and "V" over and over
    # — its vocabulary is narrow by nature, and judging it on that alone threw
    # away correct answers. Repetition is the signal that actually distinguishes
    # a stuck model, so a narrow vocabulary now only corroborates it.
    looping = repeat_ratio > 0.10 or (unique_ratio < 0.40 and repeat_ratio > 0.05)
    return symbol_density > 0.045 or looping or markers >= 3


class SentenceStream:
    """Turns a token stream into speakable sentences."""

    def __init__(self, soft_limit: int = 180):
        self._buffer = ""
        self._soft_limit = soft_limit

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        out: list[str] = []

        while True:
            match = _SENTENCE_END.search(self._buffer)
            if match is None:
                break
            end = match.end(1)
            candidate = self._buffer[:end].strip()
            if len(candidate) < 3 or candidate.lower().endswith(_ABBREVIATIONS):
                break
            out.append(candidate)
            self._buffer = self._buffer[end:].lstrip()

        # A very long clause with no terminator still needs to be spoken.
        if len(self._buffer) > self._soft_limit:
            split = max(self._buffer.rfind(", "), self._buffer.rfind("; "))
            if split > 40:
                out.append(self._buffer[: split + 1].strip())
                self._buffer = self._buffer[split + 2 :]

        return [s for s in out if s]

    def flush(self) -> str:
        remainder, self._buffer = self._buffer.strip(), ""
        return remainder


# --------------------------------------------------------------- confirmations --

_pending: dict[str, asyncio.Future] = {}


def resolve_confirmation(request_id: str, approved: bool) -> bool:
    future = _pending.pop(request_id, None)
    if future is None or future.done():
        return False
    future.set_result(approved)
    return True


async def _ask_permission(tool_name: str, arguments: dict) -> bool:
    request_id = uuid.uuid4().hex[:10]
    loop = asyncio.get_running_loop()
    future: asyncio.Future = loop.create_future()
    _pending[request_id] = future

    tool = registry.get(tool_name)
    bus.emit(
        "tool.confirm_required",
        id=request_id,
        tool=tool_name,
        description=tool.description if tool else "",
        arguments=arguments,
        timeout=CONFIRMATION_TIMEOUT,
    )
    try:
        return await asyncio.wait_for(future, timeout=CONFIRMATION_TIMEOUT)
    except asyncio.TimeoutError:
        return False
    finally:
        _pending.pop(request_id, None)
        bus.emit("tool.confirm_closed", id=request_id)


# ---------------------------------------------------------------------- agent --


class Agent:
    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        # Deliberately runtime-only: the reasoning core comes back on at every
        # start, so a session that was switched off cannot be left off by
        # accident the next day.
        self.enabled = True

    # ------------------------------------------------------------ plumbing --
    def provider(self) -> Provider:
        return PROVIDERS.get(settings.get("llm.provider", "ollama"), PROVIDERS["ollama"])

    def _provider_chain(self) -> list[Provider]:
        active = settings.get("llm.provider", "ollama")
        order = [active] + [
            name for name in settings.get("llm.fallback_order", []) if name != active
        ]
        chain = []
        for name in order:
            provider = PROVIDERS.get(name)
            if provider is None:
                continue
            if provider is not PROVIDERS.get(active):
                usable, _ = provider.available()
                if not usable:
                    continue
            chain.append(provider)
        return chain or [PROVIDERS["ollama"]]

    def clear(self) -> None:
        self.history.clear()

    def _trim(self) -> None:
        limit = int(settings.get("llm.history_turns", 12)) * 2
        if len(self.history) <= limit:
            return
        trimmed = self.history[-limit:]
        # Never start the window on an orphaned tool result.
        while trimmed and trimmed[0].get("role") == "tool":
            trimmed.pop(0)
        self.history = trimmed

    # -------------------------------------------------------------- tools --
    async def _run_tool(
        self,
        call: ToolCall,
        on_tool: Callable[[str, dict], Awaitable[None]] | None,
        blocked: set[str] | None = None,
    ) -> dict:
        tool = registry.get(call.name)
        if tool is None:
            return {"ok": False, "summary": f"There is no tool called {call.name}.", "tool": call.name}

        # Hiding a tool from the schema is guidance; this is the enforcement. A
        # model that names a blocked tool anyway gets refused here.
        if blocked and call.name in blocked:
            result = {
                "ok": False,
                "summary": f"{call.name.replace('_', ' ')} is not available from this device.",
                "tool": call.name,
            }
            bus.emit("tool.finished", **result)
            if on_tool:
                await on_tool("finished", result)
            return result

        bus.emit("tool.started", tool=call.name, arguments=call.arguments)
        if on_tool:
            await on_tool("started", {"tool": call.name, "arguments": call.arguments})

        if tool.confirm:
            approved = await _ask_permission(call.name, call.arguments)
            if not approved:
                result = {
                    "ok": False,
                    "summary": f"{call.name} was not approved, so nothing was done.",
                    "tool": call.name,
                    "declined": True,
                }
                bus.emit("tool.finished", **result)
                if on_tool:
                    await on_tool("finished", result)
                return result

        result = await registry.execute(call.name, call.arguments)
        bus.emit("tool.finished", **{k: v for k, v in result.items() if k != "image_base64"})
        if on_tool:
            await on_tool("finished", result)
        return result

    # --------------------------------------------------------------- turn --
    async def respond(
        self,
        user_text: str,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        on_sentence: Callable[[str], Awaitable[None]] | None = None,
        on_tool: Callable[[str, dict], Awaitable[None]] | None = None,
        on_abort: Callable[[], Awaitable[None]] | None = None,
        blocked: set[str] | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            return await self._respond(user_text, on_delta, on_sentence, on_tool, on_abort, blocked)

    async def _respond(self, user_text, on_delta, on_sentence, on_tool, on_abort=None,
                       blocked=None) -> dict[str, Any]:
        user_text = (user_text or "").strip()
        if not user_text:
            return {"text": "", "provider": "", "model": "", "tools": []}

        self.history.append({"role": "user", "content": user_text})
        self._trim()

        system = build_system_prompt()
        schema = registry.openai_schema(blocked)
        sentences = SentenceStream()
        spoken_text = ""
        tool_runs: list[dict] = []
        meta: dict[str, Any] = {}

        for round_index in range(MAX_TOOL_ROUNDS):
            provider, chunks = await self._stream_with_fallback(system, schema)
            if provider is None:
                message = chunks  # error string
                self.history.append({"role": "assistant", "content": message})
                if on_delta:
                    await on_delta(message)
                if on_sentence:
                    await on_sentence(message)
                return {"text": message, "provider": "", "model": "", "tools": tool_runs, "error": True}

            round_text = ""
            calls: list[ToolCall] = []
            degenerate = False
            checked_at = 0

            async for chunk in chunks:
                if chunk.kind == "text" and chunk.text:
                    round_text += chunk.text
                    spoken_text += chunk.text
                    if on_delta:
                        await on_delta(chunk.text)
                    if on_sentence:
                        for sentence in sentences.feed(chunk.text):
                            await on_sentence(sentence)

                    # Re-check every couple of hundred characters rather than
                    # per token — the scan is linear in the text so far.
                    if len(round_text) - checked_at > 220:
                        checked_at = len(round_text)
                        if looks_degenerate(round_text):
                            degenerate = True
                            spoken_text = spoken_text[: -len(round_text)] if round_text else spoken_text
                            bus.emit(
                                "llm.degenerate",
                                provider=provider.name,
                                model=provider.model,
                                preview=round_text[:400],
                            )
                            if on_abort:  # stop playback and clear the transcript
                                await on_abort()
                            # Stop the generation itself. Closing the iterator
                            # unwinds into the provider's HTTP stream, so a model
                            # that has come off the rails does not keep going to
                            # its token limit.
                            await chunks.aclose()
                            break
                elif chunk.kind == "tools":
                    calls = chunk.tool_calls
                elif chunk.kind == "end":
                    meta = chunk.meta

            if not calls or degenerate:
                if not degenerate and looks_degenerate(round_text):
                    degenerate = True
                    bus.emit(
                        "llm.degenerate",
                        provider=provider.name,
                        model=provider.model,
                        preview=round_text[:400],
                    )

                if degenerate:
                    # Drop the corrupted turn so it cannot poison the next one.
                    while self.history and self.history[-1]["role"] != "user":
                        self.history.pop()
                    if self.history:
                        self.history.pop()
                    notice = (
                        f"The {provider.name} model returned corrupted output, so I have "
                        "discarded it. Restarting it usually clears this, or switch models in settings."
                    )
                    self.history.append({"role": "assistant", "content": notice})
                    if on_sentence:
                        await on_sentence(notice)
                    return {
                        "text": notice,
                        "provider": provider.name,
                        "model": provider.model,
                        "tools": tool_runs,
                        "degenerate": True,
                    }

                if on_sentence:
                    tail = sentences.flush()
                    if tail:
                        await on_sentence(tail)
                self.history.append({"role": "assistant", "content": round_text.strip()})
                self._trim()
                return {
                    "text": spoken_text.strip(),
                    "provider": meta.get("provider", provider.name),
                    "model": meta.get("model", provider.model),
                    "tools": tool_runs,
                }

            # Record the assistant's tool request, then the results.
            self.history.append(
                {
                    "role": "assistant",
                    "content": round_text.strip(),
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                # Kept as a dict: each provider renders it in
                                # the shape its API expects.
                                "arguments": call.arguments,
                            },
                        }
                        for call in calls
                    ],
                }
            )

            results = await asyncio.gather(*(self._run_tool(call, on_tool, blocked) for call in calls))
            for call, result in zip(calls, results):
                tool_runs.append(
                    {
                        "tool": call.name,
                        "arguments": call.arguments,
                        "ok": result.get("ok", False),
                        "summary": result.get("summary", ""),
                    }
                )
                # Keep bulk and file paths out of the model's view: it reads
                # them aloud, and the persona is meant to avoid exactly that.
                payload = {
                    k: v
                    for k, v in result.items()
                    if k not in ("image_base64", "telemetry", "path", "results", "articles", "notes")
                }
                self.history.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": json.dumps(payload)[:3000],
                    }
                )

            if round_index == MAX_TOOL_ROUNDS - 1:
                closing = results[-1].get("summary", "Done.") if results else "Done."
                self.history.append({"role": "assistant", "content": closing})
                if on_delta:
                    await on_delta(closing)
                if on_sentence:
                    await on_sentence(closing)
                return {
                    "text": (spoken_text + " " + closing).strip(),
                    "provider": provider.name,
                    "model": provider.model,
                    "tools": tool_runs,
                }

        return {"text": spoken_text.strip(), "provider": "", "model": "", "tools": tool_runs}

    async def _stream_with_fallback(self, system: str, schema: list[dict]):
        """Return (provider, chunk-iterator) or (None, error-message)."""
        errors: list[str] = []
        for provider in self._provider_chain():
            tools = schema if provider.supports_tools else None
            try:
                iterator = provider.stream(system, self.history, tools)
                first = await iterator.__anext__()
            except StopAsyncIteration:
                errors.append(f"{provider.name} returned nothing")
                continue
            except (ProviderError, Exception) as exc:
                errors.append(f"{provider.name}: {exc}")
                bus.emit("llm.error", provider=provider.name, message=str(exc))
                continue

            if provider.name != settings.get("llm.provider"):
                bus.emit("llm.fallback", provider=provider.name)

            async def replay(first_chunk: Chunk = first, rest=iterator):
                # Closing this wrapper must close the provider's generator too,
                # otherwise an aborted turn leaves the HTTP stream open until
                # the garbage collector gets round to it.
                try:
                    yield first_chunk
                    async for chunk in rest:
                        yield chunk
                finally:
                    await rest.aclose()

            return provider, replay()

        detail = errors[0] if errors else "no language model is configured"
        return None, f"I have no working language model at the moment. {detail}."


agent = Agent()
