"""Groq cloud backend — OpenAI-compatible, very fast."""

from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator

import httpx

from ..settings import settings
from .base import Chunk, Provider, ProviderError, ToolCall

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"


def _adapt(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenAI-compatible shape: tool arguments travel as an encoded string."""
    out: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": message.get("tool_call_id", ""),
                    "content": str(message.get("content", "")),
                }
            )
        elif role == "assistant" and message.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["function"]["name"],
                                "arguments": json.dumps(call["function"].get("arguments") or {}),
                            },
                        }
                        for call in message["tool_calls"]
                    ],
                }
            )
        else:
            out.append({"role": role, "content": str(message.get("content", ""))})
    return out


class GroqProvider(Provider):
    name = "groq"
    supports_vision = True

    @property
    def api_key(self) -> str:
        return (settings.get("llm.groq.api_key") or "").strip()

    @property
    def model(self) -> str:
        return settings.get("llm.groq.model", "llama-3.3-70b-versatile")

    def available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "No Groq API key is configured."
        return True, ""

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def list_models(self) -> list[str]:
        if not self.api_key:
            return []
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    "https://api.groq.com/openai/v1/models", headers=self._headers()
                )
                resp.raise_for_status()
                return sorted(m["id"] for m in resp.json().get("data", []))
        except Exception:
            return []

    async def stream(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        if not self.api_key:
            raise ProviderError("No Groq API key is configured.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *_adapt(messages)],
            "stream": True,
            "temperature": settings.get("llm.temperature", 0.5),
            "max_tokens": settings.get("llm.max_tokens", 900),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        # Groq streams tool arguments as fragments keyed by index.
        partial: dict[int, dict[str, Any]] = {}

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=5.0)) as client:
                async with client.stream("POST", ENDPOINT, headers=self._headers(), json=payload) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "replace")
                        raise ProviderError(f"Groq returned {resp.status_code}: {body[:240]}")

                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue

                        choices = event.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        if delta.get("content"):
                            yield Chunk("text", text=delta["content"])

                        for fragment in delta.get("tool_calls") or []:
                            index = fragment.get("index", 0)
                            slot = partial.setdefault(index, {"id": "", "name": "", "args": ""})
                            if fragment.get("id"):
                                slot["id"] = fragment["id"]
                            fn = fragment.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["args"] += fn["arguments"]
        except httpx.HTTPError as exc:
            raise ProviderError(f"Groq is unreachable: {exc}") from exc

        calls: list[ToolCall] = []
        for slot in partial.values():
            if not slot["name"]:
                continue
            try:
                arguments = json.loads(slot["args"]) if slot["args"].strip() else {}
            except json.JSONDecodeError:
                arguments = {}
            calls.append(
                ToolCall(
                    id=slot["id"] or f"call_{uuid.uuid4().hex[:8]}",
                    name=slot["name"],
                    arguments=arguments if isinstance(arguments, dict) else {},
                )
            )
        if calls:
            yield Chunk("tools", tool_calls=calls)
        yield Chunk("end", meta={"model": self.model, "provider": self.name})

    async def describe_image(self, image_b64: str, prompt: str) -> str:
        if not self.api_key:
            raise ProviderError("No Groq API key is configured.")
        payload = {
            "model": VISION_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                        },
                    ],
                }
            ],
            "max_tokens": 600,
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(ENDPOINT, headers=self._headers(), json=payload)
            if resp.status_code != 200:
                raise ProviderError(f"Groq vision call failed: {resp.text[:200]}")
            return resp.json()["choices"][0]["message"]["content"]
