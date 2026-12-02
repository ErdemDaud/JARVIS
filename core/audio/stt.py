"""Speech to text, on this machine.

faster-whisper (CTranslate2) is the engine. On a CUDA box it runs float16 on the
GPU and transcribes a five second utterance in a fraction of a second; without
CUDA it drops to int8 on the CPU automatically rather than failing.
"""

from __future__ import annotations

import os
import threading
import time

import numpy as np

from ..bus import bus
from ..settings import MODELS_DIR, settings

SAMPLE_RATE = 16000

# Biases the decoder towards the vocabulary this assistant actually hears.
HOTWORD_PROMPT = (
    "Jarvis. Hey Jarvis. Sir. Open Spotify, Chrome, Visual Studio Code, Steam, Discord. "
    "System diagnostics, CPU, GPU, RAM, screenshot, volume, timer, clipboard."
)

MODEL_CHOICES = [
    {"id": "tiny.en", "label": "Tiny (English) — fastest, ~75 MB"},
    {"id": "base.en", "label": "Base (English) — ~145 MB"},
    {"id": "small.en", "label": "Small (English) — balanced, ~490 MB"},
    {"id": "distil-small.en", "label": "Distil Small (English) — fast + accurate, ~340 MB"},
    {"id": "medium.en", "label": "Medium (English) — ~1.5 GB"},
    {"id": "distil-large-v3", "label": "Distil Large v3 — best quality, ~1.5 GB"},
    {"id": "large-v3-turbo", "label": "Large v3 Turbo — best quality, ~1.6 GB"},
]


def _enable_torch_cuda_libraries() -> None:
    """Let CTranslate2 find cuBLAS/cuDNN from the installed PyTorch wheel.

    On Windows those DLLs normally only live inside torch's package directory,
    so without this the CUDA build of CTranslate2 fails to load.
    """
    try:
        import torch

        lib_dir = os.path.join(os.path.dirname(torch.__file__), "lib")
        if os.path.isdir(lib_dir):
            os.add_dll_directory(lib_dir)
    except Exception:
        pass


def _cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


class Transcriber:
    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self._signature: tuple | None = None
        self.device = "cpu"
        self.compute_type = "int8"
        self.status = "idle"
        self.last_error = ""

    # ------------------------------------------------------------ loading --
    def _resolve_placement(self) -> tuple[str, str]:
        requested = settings.get("stt.device", "auto")
        compute = settings.get("stt.compute_type", "auto")

        device = requested
        if requested == "auto":
            device = "cuda" if _cuda_available() else "cpu"
        if device == "cuda" and compute == "auto":
            compute = "float16"
        elif compute == "auto":
            compute = "int8"
        return device, compute

    def ensure_loaded(self) -> tuple[bool, str]:
        model_name = settings.get("stt.model", "small.en")
        device, compute = self._resolve_placement()
        signature = (model_name, device, compute)

        with self._lock:
            if self._model is not None and self._signature == signature:
                return True, ""

            self._model = None
            self.status = "loading"
            bus.emit("stt.loading", model=model_name, device=device)

            from faster_whisper import WhisperModel

            if device == "cuda":
                _enable_torch_cuda_libraries()

            started = time.perf_counter()
            try:
                model = WhisperModel(
                    model_name,
                    device=device,
                    compute_type=compute,
                    download_root=str(MODELS_DIR / "whisper"),
                )
            except Exception as exc:
                if device == "cuda":
                    print(f"[stt] CUDA load failed ({exc}); retrying on CPU.")
                    try:
                        model = WhisperModel(
                            model_name,
                            device="cpu",
                            compute_type="int8",
                            download_root=str(MODELS_DIR / "whisper"),
                        )
                        device, compute = "cpu", "int8"
                    except Exception as cpu_exc:
                        self.status = "error"
                        self.last_error = str(cpu_exc)
                        bus.emit("stt.error", message=self.last_error)
                        return False, self.last_error
                else:
                    self.status = "error"
                    self.last_error = str(exc)
                    bus.emit("stt.error", message=self.last_error)
                    return False, self.last_error

            self._model = model
            self._signature = (model_name, device, compute)
            self.device, self.compute_type = device, compute
            self.status = "ready"
            self.last_error = ""

            # The first decode compiles CUDA kernels and costs several seconds;
            # spend that now rather than on the user's first sentence.
            try:
                warmup = np.zeros(SAMPLE_RATE, dtype=np.float32)
                list(model.transcribe(warmup, language="en", beam_size=1)[0])
            except Exception:
                pass

            elapsed = time.perf_counter() - started
            print(f"[stt] {model_name} ready on {device}/{compute} in {elapsed:.1f}s")
            bus.emit("stt.ready", model=model_name, device=device, compute_type=compute)
            return True, ""

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._signature = None
            self.status = "idle"

    # ------------------------------------------------------- transcription --
    def transcribe(self, audio: np.ndarray) -> dict:
        duration = len(audio) / SAMPLE_RATE
        if duration < settings.get("stt.min_segment_seconds", 0.35):
            return {"ok": False, "text": "", "reason": "too short"}

        ok, error = self.ensure_loaded()
        if not ok:
            return {"ok": False, "text": "", "reason": error}

        started = time.perf_counter()
        language = settings.get("stt.language", "en") or None
        try:
            segments, info = self._model.transcribe(
                audio.astype(np.float32),
                language=language,
                beam_size=int(settings.get("stt.beam_size", 1)),
                temperature=0.0,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300},
                condition_on_previous_text=False,
                initial_prompt=HOTWORD_PROMPT,
                no_speech_threshold=0.5,
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            self.last_error = str(exc)
            bus.emit("stt.error", message=self.last_error)
            return {"ok": False, "text": "", "reason": self.last_error}

        elapsed = time.perf_counter() - started
        return {
            "ok": bool(text),
            "text": text,
            "language": getattr(info, "language", language or "en"),
            "duration": round(duration, 2),
            "elapsed": round(elapsed, 2),
            "realtime_factor": round(duration / elapsed, 1) if elapsed > 0 else 0,
            "device": self.device,
        }


transcriber = Transcriber()
