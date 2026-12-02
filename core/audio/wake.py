"""Wake word spotting.

openWakeWord ships a pre-trained "Hey Jarvis" model, which is exactly the phrase
this assistant wants. It runs on 80 ms frames of 16 kHz audio and costs almost
nothing on the CPU, so it can stay armed continuously — including while JARVIS is
speaking, which is what makes barge-in work.
"""

from __future__ import annotations

import threading
import time

import numpy as np

from ..settings import MODELS_DIR

MODEL_ALIASES = {
    "hey_jarvis": "hey_jarvis_v0.1",
    "alexa": "alexa_v0.1",
    "hey_mycroft": "hey_mycroft_v0.1",
    "hey_rhasspy": "hey_rhasspy_v0.1",
}

CHUNK = 1280  # samples @ 16 kHz == 80 ms, the frame size openWakeWord expects


class WakeWordDetector:
    def __init__(self) -> None:
        self._model = None
        self._model_name = ""
        self._buffer = np.zeros(0, dtype=np.int16)
        self._last_fire = 0.0
        self._lock = threading.Lock()
        self.available = False
        self.error = ""
        self.score = 0.0

    def load(self, name: str = "hey_jarvis") -> tuple[bool, str]:
        with self._lock:
            if self._model is not None and self._model_name == name:
                return True, ""
            try:
                import openwakeword
                from openwakeword.model import Model

                resolved = MODEL_ALIASES.get(name, name)
                target = MODELS_DIR / "wakeword"
                target.mkdir(parents=True, exist_ok=True)

                # Fetches the wake model plus the shared melspectrogram and
                # embedding front-ends on first run only.
                openwakeword.utils.download_models(model_names=[resolved])

                self._model = Model(wakeword_models=[resolved], inference_framework="onnx")
                self._model_name = name
                self.available = True
                self.error = ""
                print(f"[wake] '{name}' armed")
                return True, ""
            except Exception as exc:
                self._model = None
                self.available = False
                self.error = str(exc)
                print(f"[wake] unavailable: {exc}")
                return False, str(exc)

    def reset(self) -> None:
        self._buffer = np.zeros(0, dtype=np.int16)
        if self._model is not None:
            try:
                self._model.reset()
            except Exception:
                pass

    def feed(self, frame: np.ndarray, threshold: float, cooldown: float) -> bool:
        """Push float32 audio; returns True on a fresh detection."""
        if self._model is None:
            return False

        pcm = np.clip(frame, -1.0, 1.0)
        self._buffer = np.concatenate([self._buffer, (pcm * 32767).astype(np.int16)])

        fired = False
        while len(self._buffer) >= CHUNK:
            block, self._buffer = self._buffer[:CHUNK], self._buffer[CHUNK:]
            try:
                scores = self._model.predict(block)
            except Exception as exc:
                self.error = str(exc)
                return False
            self.score = float(max(scores.values())) if scores else 0.0
            now = time.monotonic()
            if self.score >= threshold and now - self._last_fire > cooldown:
                self._last_fire = now
                self.reset()
                fired = True
        return fired


detector = WakeWordDetector()
