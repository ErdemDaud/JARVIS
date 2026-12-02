"""Configuration store for JARVIS.

A single JSON document on disk, deep-merged over the defaults below so that a
config written by an older build never loses new keys. Values are addressed by
dot-path (``settings.get("llm.ollama.model")``) which keeps the rest of the code
free of dictionary spelunking.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
DATA_DIR = BASE_DIR / "data"
CAPTURES_DIR = DATA_DIR / "captures"
MODELS_DIR = DATA_DIR / "models"

DEFAULTS: dict[str, Any] = {
    "assistant": {
        "name": "JARVIS",
        "user_title": "Sir",
        "verbosity": "concise",  # concise | balanced | detailed
        # Where "what's the weather?" means when no city is named.
        "home_location": "Hatay",
    },
    "llm": {
        "provider": "ollama",  # ollama | groq | anthropic
        # Providers tried in order when the active one fails outright.
        "fallback_order": ["ollama", "groq", "anthropic"],
        # The ring the MODEL button and "switch model" walk through. Only one
        # runs at a time, so these take turns rather than coexisting.
        # Which model plays which part, assigned from measured behaviour rather
        # than from size: the coder is the only one that reliably produces a
        # working schematic, and llama is by far the quickest to first word.
        "roles": {
            "qwen2.5-coder:7b": "technical",
            "llama3.1:latest": "conversational",
        },
        "rotation": [
            {"provider": "ollama", "model": "llama3.1:latest"},
            {"provider": "ollama", "model": "qwen3:8b"},
            {"provider": "ollama", "model": "qwen2.5-coder:7b"},
            {"provider": "ollama", "model": "qwen3:14b"},
            {"provider": "groq", "model": "llama-3.3-70b-versatile"},
        ],
        "temperature": 0.5,
        "max_tokens": 900,
        "history_turns": 12,
        "ollama": {
            # 127.0.0.1 rather than localhost, deliberately. On Windows
            # "localhost" resolves to ::1 first and Ollama listens only on
            # IPv4, so every single request waited about two seconds for the
            # IPv6 attempt to fail. Measured here: 2179 ms against 163 ms.
            "host": "http://127.0.0.1:11434",
            "model": "llama3.1:latest",
            # The tool schema alone is ~3k tokens, so Ollama's 4k default would
            # leave almost no room for the conversation.
            "context_length": 8192,
            # Used only for looking at the screen. Empty means "find an
            # installed model that reports the vision capability".
            # Reads schematics, scanned plans and screenshots.
            "vision_model": "qwen2.5vl:7b",
            # The models the MODEL button and "switch model" cycle through.
            # Empty falls back to everything Ollama has pulled.
            # Thinking models pad every reply with reasoning tokens, which a
            # spoken assistant pays for in latency. Off by default.
            "think": False,
        },
        "groq": {
            "api_key": "",
            "model": "llama-3.3-70b-versatile",
        },
        "anthropic": {
            "api_key": "",
            "model": "claude-opus-5",
            # Low effort keeps a spoken assistant snappy; thinking stays adaptive.
            "effort": "low",
        },
    },
    "stt": {
        "engine": "faster-whisper",  # faster-whisper | transformers | none
        "model": "small.en",
        "device": "auto",  # auto | cuda | cpu
        "compute_type": "auto",  # auto | float16 | int8_float16 | int8
        "beam_size": 1,
        "language": "en",
        # Segments shorter than this (seconds) are discarded as noise.
        "min_segment_seconds": 0.35,
    },
    "tts": {
        "engine": "edge",  # edge | kokoro | piper | windows | none
        "auto_speak": True,
        "volume": 0.9,
        "edge": {
            "voice": "en-GB-RyanNeural",
            "rate": "+8%",
            "pitch": "-3Hz",
        },
        "windows": {
            # Blank means whatever voice Windows has set as the default.
            "voice": "David",
        },
        "kokoro": {
            "voice": "bm_george",
            "speed": 1.05,
        },
        "piper": {
            "voice": "en_GB-alan-medium",
            "length_scale": 0.95,
        },
    },
    "audio": {
        "input_device": None,
        "output_device": None,
        # wake_word: hands free. The acoustic model listens for "Hey Jarvis";
        #            the assistant's own name is matched on the transcript.
        # push_to_talk: hotkey / reactor click only
        # open_mic: every detected utterance is transcribed and answered
        "mode": "wake_word",
        "barge_in": True,
        "input_gain": 1.0,
        "wake": {
            "engine": "openwakeword",  # openwakeword | none
            "model": "hey_jarvis",
            "threshold": 0.45,
            "cooldown_seconds": 1.5,
        },
        "vad": {
            "engine": "silero",  # silero | energy
            "threshold": 0.45,
            # How long a pause ends the utterance. Short values clip people who
            # think mid-sentence; 1.5s is a comfortable speaking rhythm.
            "silence_ms": 1500,
            "min_speech_ms": 220,
            "max_utterance_seconds": 22.0,
            "preroll_ms": 320,
        },
    },
    # The record of what has been said, and what it is used for. Local only,
    # and off until asked for — a permanent transcript is not something to
    # start keeping on someone's behalf.
    "insight": {
        "enabled": False,
        "keep_days": 0,      # 0 keeps everything
    },
    "performance": {
        # How long Ollama keeps a model resident in VRAM after answering.
        # Switching the reasoning core off releases it immediately regardless.
        "keep_alive": "5m",
    },
    "ui": {
        # Which front end the window opens into: "sphere", "arc" or "mesh".
        "skin": "sphere",
        "always_on_top": False,
        "frameless": True,
        "width": 1360,
        "height": 860,
        "reactor_quality": "high",  # high | medium | low
    },
    "hotkeys": {
        "talk": "ctrl+alt+j",
        # Ctrl+Alt+Space is commonly claimed by IMEs, so it is not the default.
        "toggle_window": "ctrl+alt+k",
    },
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
        # Off by default. Turning it on binds to the network so a paired phone
        # can reach the assistant; unpaired devices still get nothing.
        "lan_access": False,
    },
    # Keys that must never be echoed back to the UI in the clear.
    "_secret_paths": [
        "llm.groq.api_key",
        "llm.anthropic.api_key",
    ],
}


def _prune(data: dict, allowed: dict) -> dict:
    """Drop keys the schema no longer defines.

    Without this, a setting removed from DEFAULTS lives on in config.json for
    ever, because the merge below happily preserves whatever the file contains.
    """
    out = {}
    for key, value in data.items():
        if key not in allowed:
            continue
        if isinstance(value, dict) and isinstance(allowed[key], dict):
            out[key] = _prune(value, allowed[key])
        else:
            out[key] = value
    return out


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class Settings:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._listeners: list[Callable[[dict], None]] = []
        self.load()

    # ------------------------------------------------------------------ io --
    def load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = _deep_merge(DEFAULTS, _prune(raw, DEFAULTS))
                except (json.JSONDecodeError, OSError) as exc:
                    print(f"[settings] could not read {self.path.name}: {exc}")
            self._data["_secret_paths"] = DEFAULTS["_secret_paths"]
        self.save()

    def save(self) -> None:
        with self._lock:
            payload = copy.deepcopy(self._data)
            payload.pop("_secret_paths", None)
            tmp = self.path.with_suffix(".json.tmp")
            try:
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as exc:
                print(f"[settings] could not write {self.path.name}: {exc}")

    # --------------------------------------------------------------- access --
    def get(self, path: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in path.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return copy.deepcopy(node) if isinstance(node, (dict, list)) else node

    def set(self, path: str, value: Any, *, save: bool = True) -> None:
        with self._lock:
            parts = path.split(".")
            node = self._data
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
        if save:
            self.save()
        self._notify()

    def update(self, patch: dict[str, Any]) -> None:
        """Merge a nested dict (or a flat dot-path dict) into the config."""
        with self._lock:
            for key, value in patch.items():
                if "." in key:
                    self.set(key, value, save=False)
                elif isinstance(value, dict) and isinstance(self._data.get(key), dict):
                    self._data[key] = _deep_merge(self._data[key], value)
                else:
                    self._data[key] = value
        self.save()
        self._notify()

    def as_dict(self, *, redact: bool = True) -> dict[str, Any]:
        with self._lock:
            payload = copy.deepcopy(self._data)
        secrets = payload.pop("_secret_paths", [])
        if redact:
            for path in secrets:
                parts = path.split(".")
                node = payload
                for part in parts[:-1]:
                    node = node.get(part) if isinstance(node, dict) else None
                    if node is None:
                        break
                if isinstance(node, dict):
                    raw = node.get(parts[-1]) or ""
                    node[parts[-1]] = ""
                    node[parts[-1] + "_set"] = bool(raw)
                    node[parts[-1] + "_hint"] = (
                        f"{raw[:4]}…{raw[-4:]}" if len(raw) > 10 else ""
                    )
        return payload

    # -------------------------------------------------------------- signals --
    def on_change(self, callback: Callable[[dict], None]) -> None:
        self._listeners.append(callback)

    def _notify(self) -> None:
        snapshot = self.as_dict()
        for callback in list(self._listeners):
            try:
                callback(snapshot)
            except Exception as exc:  # a bad listener must not break config writes
                print(f"[settings] listener failed: {exc}")


for _directory in (DATA_DIR, CAPTURES_DIR, MODELS_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

settings = Settings()
