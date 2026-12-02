"""Provider-neutral chat types.

Messages use the OpenAI wire shape internally because two of the three backends
speak it natively; the Anthropic provider translates on the way out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    """One piece of a streamed reply."""

    kind: str  # "text" | "tools" | "end"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    pass


class Provider:
    name = "base"
    supports_tools = True
    supports_vision = False

    def available(self) -> tuple[bool, str]:
        """(usable, reason-if-not)."""
        return True, ""

    @property
    def model(self) -> str:
        raise NotImplementedError

    async def stream(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        raise NotImplementedError
        yield  # pragma: no cover - makes this an async generator for type checkers

    async def describe_image(self, image_b64: str, prompt: str) -> str:
        raise ProviderError(f"{self.name} cannot look at images.")
