"""Screen understanding — routed to whichever configured backend can see.

Taking the screenshot and reading it are separate capabilities. The capture
always succeeds; reading it needs a multimodal model, which the default local
text model is not. When nothing can see, say so in a way that tells the user
what to install rather than leaking an API error.
"""

from __future__ import annotations

import asyncio

from ..settings import settings
from .agent import PROVIDERS

# The vision model reads schematics, scanned plans and screenshots. It is the
# only model here that can see, so everything visual passes through it first.
SUGGESTED_LOCAL_MODEL = "qwen2.5vl:7b"


async def describe_image(image_b64: str, prompt: str) -> dict:
    """Try the active provider first, then any other provider that can see."""
    active = settings.get("llm.provider", "ollama")
    order = [active] + [name for name in ("anthropic", "groq", "ollama") if name != active]

    errors: list[str] = []
    for name in order:
        provider = PROVIDERS.get(name)
        if provider is None or not provider.supports_vision:
            continue

        usable, reason = await asyncio.to_thread(provider.available)
        if not usable:
            errors.append(f"{name}: {reason}")
            continue

        try:
            text = (await provider.describe_image(image_b64, prompt)).strip()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            continue

        if text:
            return {"ok": True, "summary": text, "text": text, "provider": name}

    return {
        "ok": False,
        "summary": (
            "The screen is captured and saved, but I have no model that can read it. "
            f"Pull a local one with 'ollama pull {SUGGESTED_LOCAL_MODEL}', "
            "or add a Groq or Claude key in settings."
        ),
        "text": "",
        "detail": "; ".join(errors),
    }
