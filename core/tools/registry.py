"""Tool registry shared by every LLM provider.

Each tool declares a JSON-Schema parameter object once; the registry renders it
into whichever dialect the active provider expects (OpenAI-style for Ollama and
Groq, Anthropic-style for Claude). Tool functions return a dict that always
carries ``ok`` and ``summary`` — ``summary`` is the sentence handed back to the
model, so it should read like an observation, not like UI copy.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., Any]
    # Tools flagged confirm=True are never auto-run from a voice command; the UI
    # must send back an explicit approval first.
    confirm: bool = False
    group: str = "general"
    examples: list[str] = field(default_factory=list)

    @property
    def is_async(self) -> bool:
        return inspect.iscoroutinefunction(self.fn)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any] | None = None,
        *,
        confirm: bool = False,
        group: str = "general",
        examples: list[str] | None = None,
    ) -> Callable:
        schema = parameters or {"type": "object", "properties": {}}
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})

        def decorator(fn: Callable) -> Callable:
            self._tools[name] = Tool(
                name=name,
                description=description,
                parameters=schema,
                fn=fn,
                confirm=confirm,
                group=group,
                examples=examples or [],
            )
            return fn

        return decorator

    # ----------------------------------------------------------- inventory --
    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda t: t.name)

    def catalogue(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "group": t.group,
                "confirm": t.confirm,
                "examples": t.examples,
            }
            for t in self.all()
        ]

    # ------------------------------------------------------------- schemas --
    def openai_schema(self, blocked: set[str] | None = None) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in self.all()
            if not blocked or t.name not in blocked
        ]

    def anthropic_schema(self, blocked: set[str] | None = None) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.parameters,
            }
            for t in self.all()
            if not blocked or t.name not in blocked
        ]

    # ------------------------------------------------------------- execute --
    def _coerce(self, tool: Tool, arguments: dict[str, Any]) -> dict[str, Any]:
        """Force arguments into the types the schema declares.

        Smaller models routinely send ``max_results="5"`` or ``analyse="true"``
        instead of a number or a boolean, which used to blow up inside the tool
        with an unhelpful comparison error.
        """
        properties = tool.parameters.get("properties", {})
        out: dict[str, Any] = {}

        for key, value in arguments.items():
            declared = (properties.get(key) or {}).get("type")
            try:
                if declared == "integer" and not isinstance(value, bool):
                    out[key] = int(float(value))
                elif declared == "number" and not isinstance(value, bool):
                    out[key] = float(value)
                elif declared == "boolean":
                    if isinstance(value, str):
                        out[key] = value.strip().lower() in ("true", "yes", "1", "on")
                    else:
                        out[key] = bool(value)
                elif declared == "array" and not isinstance(value, list):
                    if isinstance(value, str):
                        try:
                            parsed = json.loads(value)
                        except json.JSONDecodeError:
                            parsed = [p.strip() for p in value.split(",") if p.strip()]
                        out[key] = parsed if isinstance(parsed, list) else [parsed]
                    else:
                        out[key] = [value]
                elif declared == "string" and not isinstance(value, str):
                    out[key] = "" if value is None else str(value)
                else:
                    out[key] = value
            except (TypeError, ValueError):
                out[key] = value  # let the tool decide what to do with it
        return out

    async def execute(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        tool = self._tools.get(name)
        arguments = arguments or {}
        if tool is None:
            return {"ok": False, "summary": f"There is no tool named '{name}'."}

        arguments = self._coerce(tool, arguments)

        # Drop keys the tool does not accept — small models hallucinate extras.
        signature = inspect.signature(tool.fn)
        accepts_kwargs = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
        )
        if not accepts_kwargs:
            arguments = {k: v for k, v in arguments.items() if k in signature.parameters}

        started = time.perf_counter()
        try:
            if tool.is_async:
                result = await tool.fn(**arguments)
            else:
                result = await asyncio.to_thread(lambda: tool.fn(**arguments))
        except TypeError as exc:
            return {"ok": False, "summary": f"'{name}' rejected those arguments: {exc}"}
        except Exception as exc:
            return {"ok": False, "summary": f"'{name}' failed: {exc}"}

        if not isinstance(result, dict):
            result = {"ok": True, "summary": str(result)}
        result.setdefault("ok", True)
        result.setdefault("summary", "Done.")
        result["tool"] = name
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return result


registry = ToolRegistry()
