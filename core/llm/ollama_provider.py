"""Local Ollama backend — private, offline, free."""

from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator

import httpx

from ..settings import settings
from .base import Chunk, Provider, ProviderError, ToolCall


def _error_text(body: str) -> str:
    """Unwrap Ollama's nested {"error": "{\"error\": {...}}"} envelopes."""
    seen = body
    for _ in range(3):
        try:
            parsed = json.loads(seen)
        except (json.JSONDecodeError, TypeError):
            break
        if isinstance(parsed, dict):
            nested = parsed.get("error", parsed.get("message"))
            if isinstance(nested, dict):
                seen = nested.get("message") or json.dumps(nested)
            elif isinstance(nested, str):
                seen = nested
            else:
                break
        else:
            break
    return str(seen)[:200]


def _adapt(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Render the shared history the way Ollama wants it.

    Ollama expects tool arguments as a JSON object (not the OpenAI-style
    encoded string) and identifies tool results by ``tool_name``.
    """
    out: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "content": str(message.get("content", "")),
                    "tool_name": message.get("name", ""),
                }
            )
        elif role == "assistant" and message.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": call["function"]["name"],
                                "arguments": call["function"].get("arguments") or {},
                            }
                        }
                        for call in message["tool_calls"]
                    ],
                }
            )
        else:
            out.append({"role": role, "content": str(message.get("content", ""))})
    return out


def keep_alive_setting() -> Any:
    """How long Ollama should hold the model in VRAM after answering."""
    return settings.get("performance.keep_alive", "5m")


def _tool_calls_from_text(text: str) -> list[ToolCall]:
    """Recover a tool call a model printed instead of emitting properly.

    Returns an empty list for anything that is not unambiguously one or more
    tool calls, so ordinary prose is never mistaken for one.
    """
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1] if "\n" in body else ""
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
    body = body.strip()
    if not body or body[0] not in "{[":
        return []

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return []

    items = parsed if isinstance(parsed, list) else [parsed]
    calls: list[ToolCall] = []
    for item in items:
        if not isinstance(item, dict):
            return []
        name = item.get("name") or ((item.get("function") or {}).get("name") if isinstance(item.get("function"), dict) else None)
        if not name or not isinstance(name, str):
            return []
        args = item.get("arguments")
        if args is None:
            args = item.get("parameters")
        if args is None and isinstance(item.get("function"), dict):
            args = item["function"].get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        calls.append(ToolCall(id=f"call_{uuid.uuid4().hex[:8]}", name=name, arguments=args or {}))
    return calls


def fast_host(url: str) -> str:
    """Prefer the IPv4 literal over the name for a local Ollama.

    "localhost" resolves to ::1 before 127.0.0.1 on Windows, and Ollama binds
    IPv4 only, so the name costs about two seconds per request while the IPv6
    attempt times out. Rewriting it is safe: they are the same machine.
    """
    return (url or "").replace("//localhost:", "//127.0.0.1:").rstrip("/")


class OllamaProvider(Provider):
    name = "ollama"
    # True in principle: Ollama can see whenever a multimodal model is pulled.
    # describe_image reports it clearly when none is.
    supports_vision = True

    @property
    def host(self) -> str:
        return fast_host(settings.get("llm.ollama.host", "http://127.0.0.1:11434"))

    @property
    def model(self) -> str:
        return settings.get("llm.ollama.model", "qwen3:8b")

    @property
    def is_cloud(self) -> bool:
        """Cloud models run on Ollama's servers, not on this machine."""
        return self.model.endswith(":cloud")

    def available(self) -> tuple[bool, str]:
        try:
            resp = httpx.get(f"{self.host}/api/tags", timeout=2.0)
            resp.raise_for_status()
        except Exception:
            return False, "Ollama is not responding on " + self.host

        # Cloud models never appear in /api/tags — that endpoint lists what has
        # been pulled to disk. Reachability plus a signed-in account is all they
        # need, and the server reports a clear error if the account lacks access.
        if self.is_cloud:
            return True, ""

        installed = {m["name"] for m in resp.json().get("models", [])}
        if self.model not in installed and self.model.split(":")[0] not in {
            m.split(":")[0] for m in installed
        }:
            return False, f"Ollama has no model named {self.model}"
        return True, ""

    async def list_models(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(f"{self.host}/api/tags")
                resp.raise_for_status()
                return sorted(m["name"] for m in resp.json().get("models", []))
        except Exception:
            return []

    async def stream(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *_adapt(messages)],
            "stream": True,
            "keep_alive": keep_alive_setting(),
            # Qwen3 and friends reason before answering. That costs a spoken
            # assistant seconds per turn, so it is off unless asked for.
            # Models without a thinking mode ignore the field.
            "think": bool(settings.get("llm.ollama.think", False)),
            "options": {
                "temperature": settings.get("llm.temperature", 0.5),
                "num_predict": settings.get("llm.max_tokens", 900),
                "num_ctx": int(settings.get("llm.ollama.context_length", 8192)),
            },
        }
        if tools:
            payload["tools"] = tools

        pending: list[ToolCall] = []
        # Some models — qwen2.5-coder among them — print a tool call as JSON in
        # the reply instead of emitting a real one. Holding back a reply that
        # starts with '{' or a code fence lets that be recovered without
        # delaying an ordinary answer, which flushes on its first character.
        held = ""
        streaming_text = False
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0)) as client:
                async with client.stream("POST", f"{self.host}/api/chat", json=payload) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "replace")
                        detail = _error_text(body)
                        if resp.status_code in (401, 403):
                            raise ProviderError(
                                f"{self.model} was refused: {detail} "
                                "(cloud models need 'ollama signin', and some need a subscription)"
                            )
                        raise ProviderError(f"Ollama returned {resp.status_code}: {detail}")

                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        message = event.get("message") or {}
                        text = message.get("content") or ""
                        if text:
                            if streaming_text:
                                yield Chunk("text", text=text)
                            else:
                                held += text
                                stripped = held.lstrip()
                                if stripped and stripped[0] not in "{`":
                                    streaming_text = True
                                    yield Chunk("text", text=held)
                                    held = ""

                        for call in message.get("tool_calls") or []:
                            fn = call.get("function") or {}
                            args = fn.get("arguments")
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except json.JSONDecodeError:
                                    args = {}
                            pending.append(
                                ToolCall(
                                    id=call.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                                    name=fn.get("name", ""),
                                    arguments=args or {},
                                )
                            )

                        if event.get("done"):
                            break
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama is unreachable: {exc}") from exc

        if held:
            recovered = _tool_calls_from_text(held) if not pending else []
            if recovered:
                pending.extend(recovered)
            else:
                yield Chunk("text", text=held)   # it really was text, just brace-first

        if pending:
            yield Chunk("tools", tool_calls=pending)
        yield Chunk("end", meta={"model": self.model, "provider": self.name})

    async def _unused_rotation(self) -> list[str]:
        """The models the MODEL button cycles through, installed ones only."""
        installed = [m["name"] for m in await self.installed()]
        configured = settings.get("llm.ollama.rotation") or []

        ordered = [name for name in configured if name in installed]
        # Anything pulled but not listed still deserves a place in the cycle.
        ordered += [name for name in installed if name not in ordered]
        return ordered or installed

    async def next_model(self) -> str | None:
        """Step to the next installed model and return its name."""
        models = await self.rotation()
        if len(models) < 2:
            return None
        try:
            index = models.index(self.model)
        except ValueError:
            index = -1
        chosen = models[(index + 1) % len(models)]

        # Hand the old model's VRAM back before the new one claims its own.
        await self.release_vram()
        settings.set("llm.ollama.model", chosen)
        return chosen

    async def release_vram(self) -> bool:
        """Drop the model from VRAM now, without waiting for keep_alive."""
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self.host}/api/generate",
                    json={"model": self.model, "keep_alive": 0},
                )
                return resp.status_code == 200
        except Exception:
            return False

    async def installed(self) -> list[dict[str, Any]]:
        """Every pulled model with the capabilities Ollama reports for it."""
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(f"{self.host}/api/tags")
                resp.raise_for_status()
                return resp.json().get("models", [])
        except Exception:
            return []

    async def vision_model(self) -> str | None:
        """The configured vision model if it can actually see, else one that can.

        The setting is a free choice in the interface, and it once ended up
        pointing at llama3.1 — a model with no vision at all. Every dropped image
        then went to something that cannot look at it. Ollama reports what each
        model can do, so a configured model without the vision capability is
        passed over rather than trusted.
        """
        models = await self.installed()
        seeing = [m["name"] for m in models if "vision" in (m.get("capabilities") or [])]

        configured = (settings.get("llm.ollama.vision_model") or "").strip()
        if configured and (configured in seeing or not models):
            # `not models` means Ollama could not be asked; trust the setting
            # rather than refusing outright.
            return configured
        if configured and seeing:
            print(f"[vision] {configured} cannot see images; using {seeing[0]} instead")
        return seeing[0] if seeing else None

    async def vision_capable(self) -> list[str]:
        return [m["name"] for m in await self.installed()
                if "vision" in (m.get("capabilities") or [])]

    async def describe_image(self, image_b64: str, prompt: str) -> str:
        model = await self.vision_model()
        if model is None:
            raise ProviderError(
                f"no Ollama model here can see images ({self.model} is text-only). "
                "Pull one with 'ollama pull qwen2.5vl:7b'"
            )

        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt, "images": [image_b64]}],
            "stream": False,
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(f"{self.host}/api/chat", json=payload)
            if resp.status_code != 200:
                raise ProviderError(f"{model} could not read the image: {_error_text(resp.text)}")
            return (resp.json().get("message") or {}).get("content", "")
