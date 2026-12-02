"""Claude backend, via the official Anthropic SDK.

Adaptive thinking stays on but runs at low effort: a spoken assistant needs the
first syllable quickly, and low effort keeps tool calls well-formed without the
latency of a long deliberation.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator

from ..settings import settings
from .base import Chunk, Provider, ProviderError, ToolCall

# Models that take adaptive thinking + output_config.effort and reject
# temperature / budget_tokens.
_ADAPTIVE_PREFIXES = (
    "claude-fable-5",
    "claude-mythos-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-5",
    "claude-sonnet-4-6",
)

KNOWN_MODELS = [
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-4-5",
]


class AnthropicProvider(Provider):
    name = "anthropic"
    supports_vision = True

    def __init__(self) -> None:
        self._client = None
        self._client_key = ""

    @property
    def api_key(self) -> str:
        return (settings.get("llm.anthropic.api_key") or "").strip()

    @property
    def model(self) -> str:
        return settings.get("llm.anthropic.model", "claude-opus-5")

    def available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "No Anthropic API key is configured."
        return True, ""

    def _get_client(self):
        if not self.api_key:
            raise ProviderError("No Anthropic API key is configured.")
        if self._client is None or self._client_key != self.api_key:
            from anthropic import AsyncAnthropic

            self._client = AsyncAnthropic(api_key=self.api_key)
            self._client_key = self.api_key
        return self._client

    # ------------------------------------------------------------ shaping --
    @staticmethod
    def _to_anthropic(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Translate the internal OpenAI-shaped history into Claude blocks."""
        out: list[dict[str, Any]] = []
        for message in messages:
            role = message.get("role")

            if role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": message.get("tool_call_id", ""),
                    "content": str(message.get("content", ""))[:4000],
                }
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
                continue

            if role == "assistant":
                blocks: list[dict[str, Any]] = []
                if message.get("content"):
                    blocks.append({"type": "text", "text": message["content"]})
                for call in message.get("tool_calls") or []:
                    arguments = call["function"].get("arguments") or {}
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except json.JSONDecodeError:
                            arguments = {}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["function"]["name"],
                            "input": arguments if isinstance(arguments, dict) else {},
                        }
                    )
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
                continue

            out.append({"role": "user", "content": str(message.get("content", ""))})

        # Claude requires the first message to come from the user.
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def _request_kwargs(self, system: str, messages: list[dict], tools: list[dict] | None) -> dict:
        model = self.model
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max(2048, int(settings.get("llm.max_tokens", 900))),
            "system": system,
            "messages": self._to_anthropic(messages),
        }
        if tools:
            kwargs["tools"] = tools

        if model.startswith(_ADAPTIVE_PREFIXES):
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": settings.get("llm.anthropic.effort", "low")}
        else:
            kwargs["temperature"] = settings.get("llm.temperature", 0.5)
        return kwargs

    # ------------------------------------------------------------- stream --
    async def stream(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        import anthropic

        client = self._get_client()
        kwargs = self._request_kwargs(system, messages, tools)

        try:
            async with client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "content_block_delta" and event.delta.type == "text_delta":
                        yield Chunk("text", text=event.delta.text)
                final = await stream.get_final_message()
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Claude returned {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"Claude is unreachable: {exc}") from exc

        if final.stop_reason == "refusal":
            detail = getattr(final.stop_details, "explanation", "") or "the request was declined"
            yield Chunk("text", text=f"I am unable to help with that: {detail}")

        calls = [
            ToolCall(id=block.id or f"call_{uuid.uuid4().hex[:8]}", name=block.name, arguments=dict(block.input or {}))
            for block in final.content
            if block.type == "tool_use"
        ]
        if calls:
            yield Chunk("tools", tool_calls=calls)

        yield Chunk(
            "end",
            meta={
                "model": final.model,
                "provider": self.name,
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
            },
        )

    async def describe_image(self, image_b64: str, prompt: str) -> str:
        client = self._get_client()
        response = await client.messages.create(
            model=self.model,
            max_tokens=1024,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": image_b64,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )
        return "".join(block.text for block in response.content if block.type == "text")
