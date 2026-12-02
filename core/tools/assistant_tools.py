"""Tools that let JARVIS reconfigure itself on command."""

from __future__ import annotations

from ..bus import bus
from ..settings import settings
from .registry import registry

PROVIDER_LABELS = {
    "ollama": "the local Ollama model",
    "groq": "the Groq cloud model",
    "anthropic": "Claude",
}

VOICE_PRESETS = {
    "edge": [
        "en-GB-RyanNeural",
        "en-GB-ThomasNeural",
        "en-GB-SoniaNeural",
        "en-US-ChristopherNeural",
        "en-US-GuyNeural",
        "en-AU-WilliamNeural",
    ],
    "kokoro": ["bm_george", "bm_lewis", "bm_daniel", "bf_emma", "am_michael", "af_heart"],
    "piper": ["en_GB-alan-medium", "en_GB-northern_english_male-medium", "en_US-ryan-high"],
    # Shipped with Windows, so these are the two that are always there.
    "windows": ["David", "Zira"],
}


@registry.register(
    "set_language_model",
    "Switch which language model answers: the local Ollama model, Groq, or Claude.",
    {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "enum": ["ollama", "groq", "anthropic"]},
            "model": {"type": "string", "description": "Optional specific model id."},
        },
        "required": ["provider"],
    },
    group="assistant",
    examples=["Switch to Claude", "Use the local model"],
)
def set_language_model(provider: str, model: str = "") -> dict:
    provider = (provider or "").lower().strip()
    aliases = {
        "claude": "anthropic",
        "local": "ollama",
        "llama": "ollama",
        "cloud": "groq",
        "groq": "groq",
    }
    provider = aliases.get(provider, provider)
    if provider not in PROVIDER_LABELS:
        return {"ok": False, "summary": f"'{provider}' is not one of my brains."}

    if provider != "ollama" and not settings.get(f"llm.{provider}.api_key"):
        return {
            "ok": False,
            "summary": f"{PROVIDER_LABELS[provider].capitalize()} has no API key configured yet.",
            "needs_key": provider,
        }

    settings.set("llm.provider", provider)
    if model:
        settings.set(f"llm.{provider}.model", model)

    active = settings.get(f"llm.{provider}.model")
    bus.emit("config.changed", config=settings.as_dict())
    return {"ok": True, "summary": f"Now running on {PROVIDER_LABELS[provider]}, {active}."}


@registry.register(
    "switch_model",
    "Change which language model is answering, or step to the next one in the ring. "
    "Use this for 'switch to qwen', 'use the coder', 'use Groq', 'change the model', "
    "'switch models', 'which model is best for this'.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Part of a model name or label — 'coder', 'qwen3', "
                "'llama', 'groq'. Omit to step to the next one.",
            }
        },
    },
    group="assistant",
    examples=["Switch to the coder model", "Use Groq", "Switch models", "Which models do you have?"],
)
async def switch_model(name: str = "") -> dict:
    from ..llm import roster

    result = await roster.select(name) if name.strip() else await roster.step(1)
    if not result.get("ok"):
        return {"ok": False, "summary": result.get("reason", "I could not switch models.")}

    bus.emit("model.changed", **{k: result[k] for k in ("provider", "model", "label")})
    bus.emit("config.changed", config=settings.as_dict())
    return {"ok": True, "summary": f"Switched to {result['label']}.", "model": result["model"]}


@registry.register(
    "list_models",
    "List the language models available and what each one is best at.",
    group="assistant",
    examples=["Which models do you have?", "What can you run?"],
)
async def list_models() -> dict:
    from ..llm import roster

    models = await roster.catalogue()
    parts = []
    for m in models:
        state = "active" if m["active"] else ("ready" if m["available"] else m["reason"])
        parts.append(f"{m['label']} ({state})")
    return {
        "ok": True,
        "summary": "I can run " + "; ".join(parts) + ".",
        "models": models,
    }


@registry.register(
    "set_voice",
    "Change the speaking voice or the speech engine.",
    {
        "type": "object",
        "properties": {
            "engine": {"type": "string", "enum": ["edge", "kokoro", "piper", "windows"]},
            "voice": {"type": "string", "description": "Voice id for that engine."},
        },
    },
    group="assistant",
    examples=["Use a different voice"],
)
def set_voice(engine: str = "", voice: str = "") -> dict:
    engine = (engine or settings.get("tts.engine", "edge")).lower()
    if engine not in VOICE_PRESETS:
        return {"ok": False, "summary": f"'{engine}' is not a speech engine I run."}

    if voice:
        known = VOICE_PRESETS[engine]
        match = next((v for v in known if v.lower() == voice.lower()), None)
        if match is None:
            match = next((v for v in known if voice.lower() in v.lower()), None)
        if match is None:
            return {"ok": False, "summary": f"{voice} is not available on the {engine} engine."}
        settings.set(f"tts.{engine}.voice", match)

    settings.set("tts.engine", engine)
    from ..audio import speech

    speech.reset_engine()
    bus.emit("config.changed", config=settings.as_dict())
    return {
        "ok": True,
        "summary": f"Voice set to {settings.get(f'tts.{engine}.voice')} on the {engine} engine.",
    }


@registry.register(
    "set_listening_mode",
    "Change how the microphone behaves: 'wake_word' waits for 'Hey Jarvis', 'push_to_talk' "
    "only listens when triggered, 'open_mic' answers every utterance.",
    {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["wake_word", "push_to_talk", "open_mic"]}
        },
        "required": ["mode"],
    },
    group="assistant",
    examples=["Stop listening for the wake word"],
)
def set_listening_mode(mode: str) -> dict:
    mode = (mode or "").lower().strip()
    if mode not in ("wake_word", "push_to_talk", "open_mic"):
        return {"ok": False, "summary": f"'{mode}' is not a listening mode."}
    settings.set("audio.mode", mode)

    from ..audio import pipeline

    pipeline.voice.apply_mode()
    bus.emit("config.changed", config=settings.as_dict())
    spoken = {
        "wake_word": "I will wait for 'Hey Jarvis'.",
        "push_to_talk": "Microphone is on the trigger only.",
        "open_mic": "Open microphone — I am listening continuously.",
    }[mode]
    return {"ok": True, "summary": spoken}


@registry.register(
    "stop_speaking",
    "Immediately stop the current spoken reply.",
    group="assistant",
    examples=["Be quiet", "Stop talking"],
)
def stop_speaking() -> dict:
    from ..audio.speech import speech_service

    speech_service.interrupt()
    return {"ok": True, "summary": "Silenced."}
