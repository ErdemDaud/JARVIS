"""The voice loop.

One thread owns the microphone. Every 32 ms frame is metered for the HUD, shown
to the wake-word model and, once capture has begun, to the VAD that decides when
the user has finished speaking. Transcription runs on its own worker so the mic
never stalls, and the finished text is handed to the async world through the
callback the server installs.
"""

from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Awaitable, Callable

import numpy as np

from ..bus import bus
from ..settings import settings
from . import devices, vad, wake
from .speech import RATE as OUTPUT_RATE
from .speech import player, speech_service
from .stt import SAMPLE_RATE, transcriber

FRAME = vad.FRAME  # 512 samples == 32 ms
SPECTRUM_BANDS = 28

IDLE = "idle"
LISTENING = "listening"
THINKING = "thinking"
SPEAKING = "speaking"


def _tone(frequencies: list[float], duration: float = 0.09, gain: float = 0.16) -> np.ndarray:
    """A short two-note motif used for wake / stop cues."""
    pieces = []
    for index, frequency in enumerate(frequencies):
        samples = int(OUTPUT_RATE * duration)
        t = np.linspace(0, duration, samples, endpoint=False)
        envelope = np.hanning(samples)
        wave = np.sin(2 * np.pi * frequency * t) * envelope * gain
        wave += np.sin(2 * np.pi * frequency * 2 * t) * envelope * gain * 0.25
        pieces.append(wave.astype(np.float32))
        if index < len(frequencies) - 1:
            pieces.append(np.zeros(int(OUTPUT_RATE * 0.012), dtype=np.float32))
    return np.concatenate(pieces)


CUE_WAKE = _tone([880, 1318])
CUE_DONE = _tone([1318, 880], duration=0.07)
CUE_ERROR = _tone([440, 330], duration=0.11)


class VoicePipeline:
    def __init__(self) -> None:
        self.state = IDLE
        self.running = False
        self.error = ""
        self.wake_ready = False
        self.vad_engine = "none"

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._frames: queue.Queue[np.ndarray] = queue.Queue(maxsize=256)
        self._stream = None
        self._stt_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt")
        self._stop_event = threading.Event()

        self._vad = None
        self._preroll: list[np.ndarray] = []
        self._capture: list[np.ndarray] = []
        self._capturing = False
        self._speech_frames = 0
        self._silence_frames = 0
        self._capture_started = 0.0
        self._trigger = threading.Event()
        self._abort = threading.Event()
        self._last_meter = 0.0
        self._busy = False

        self.on_utterance: Callable[[str], Awaitable[None]] | None = None

    # ------------------------------------------------------------ lifecycle --
    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self.running:
            return
        self._loop = loop
        self._stop_event.clear()
        self.running = True

        self._vad, self.vad_engine = vad.create(
            settings.get("audio.vad.engine", "silero"),
            float(settings.get("audio.vad.threshold", 0.45)),
        )
        self.apply_mode()

        self._thread = threading.Thread(target=self._run, name="jarvis-mic", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._close_stream()
        player.shutdown()

    def apply_mode(self) -> None:
        """(Re)arm the wake word when the listening mode calls for it."""
        mode = settings.get("audio.mode", "wake_word")
        if mode == "wake_word" and settings.get("audio.wake.engine", "openwakeword") != "none":
            ok, error = wake.detector.load(settings.get("audio.wake.model", "hey_jarvis"))
            self.wake_ready = ok
            if not ok:
                self.error = error
                bus.emit("wake.unavailable", message=error)
        else:
            self.wake_ready = False
        bus.emit("audio.mode", mode=mode, wake_ready=self.wake_ready, vad=self.vad_engine)

    # --------------------------------------------------------------- input --
    def _open_stream(self) -> None:
        import sounddevice as sd

        device = devices.resolve(settings.get("audio.input_device"), "input")
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            blocksize=FRAME,
            channels=1,
            dtype="float32",
            device=device,
            callback=self._on_audio,
        )
        self._stream.start()
        info = sd.query_devices(device if device is not None else sd.default.device[0])
        bus.emit("mic.opened", device=info["name"])

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _on_audio(self, indata, _frames, _time, status) -> None:
        if status:
            pass  # over/underflows are transient; the meter will show the gap
        gain = float(settings.get("audio.input_gain", 1.0))
        frame = indata[:, 0].copy()
        if gain != 1.0:
            frame *= gain
        try:
            self._frames.put_nowait(frame)
        except queue.Full:
            pass

    # ------------------------------------------------------------ main loop --
    def _run(self) -> None:
        try:
            self._open_stream()
        except Exception as exc:
            self.error = str(exc)
            self.running = False
            bus.emit("mic.error", message=str(exc))
            print(f"[audio] microphone unavailable: {exc}")
            return

        while not self._stop_event.is_set():
            try:
                frame = self._frames.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._process(frame)
            except Exception as exc:
                print(f"[audio] frame error: {exc}")

        self._close_stream()

    def _process(self, frame: np.ndarray) -> None:
        mode = settings.get("audio.mode", "wake_word")
        speaking = speech_service.speaking
        self._meter(frame, speaking)

        if self._abort.is_set():
            self._abort.clear()
            if self._capturing:
                self._reset_capture()
                self._set_state(IDLE)
                bus.emit("listening.cancelled")

        # Wake word stays armed while JARVIS talks — that is barge-in. It is only
        # muted while a previous utterance is still being transcribed or answered
        # in silence, where a second trigger would collide with the first.
        if self.wake_ready and mode == "wake_word" and (speaking or not self._busy):
            fired = wake.detector.feed(
                frame,
                float(settings.get("audio.wake.threshold", 0.45)),
                float(settings.get("audio.wake.cooldown_seconds", 1.5)),
            )
            if fired:
                bus.emit("wake.detected", score=round(float(wake.detector.score), 3))
                if speaking:
                    if settings.get("audio.barge_in", True):
                        speech_service.interrupt()
                    else:
                        return
                self._begin_capture()
                return

        if self._trigger.is_set():
            self._trigger.clear()
            if self._capturing:
                self._finish_capture()
            else:
                if speaking and settings.get("audio.barge_in", True):
                    speech_service.interrupt()
                self._begin_capture()
            return

        if self._capturing:
            self._continue_capture(frame)
            return

        # Rolling pre-roll so the first syllable is never clipped.
        self._preroll.append(frame)
        max_preroll = int(settings.get("audio.vad.preroll_ms", 320) / 32) + 1
        if len(self._preroll) > max_preroll:
            self._preroll.pop(0)

        if mode == "open_mic" and not speaking and not self._busy:
            if self._vad(frame) >= float(settings.get("audio.vad.threshold", 0.45)):
                self._begin_capture()

    def _meter(self, frame: np.ndarray, speaking: bool) -> None:
        now = time.monotonic()
        if now - self._last_meter < 0.05:
            return
        self._last_meter = now
        if speaking:
            return  # the player publishes its own levels while talking

        level = float(np.sqrt(np.mean(np.square(frame))))
        spectrum = np.abs(np.fft.rfft(frame * np.hanning(frame.size)))
        edges = np.geomspace(1, spectrum.size - 1, SPECTRUM_BANDS + 1).astype(int)
        bands = [
            float(spectrum[edges[i] : max(edges[i] + 1, edges[i + 1])].mean())
            for i in range(SPECTRUM_BANDS)
        ]
        peak = max(bands) or 1.0
        bus.emit(
            "audio.level",
            source="input",
            level=round(min(1.0, level * 6), 3),
            bands=[round(min(1.0, b / peak), 3) for b in bands],
            wake_score=round(float(wake.detector.score), 3) if self.wake_ready else 0.0,
        )

    # ---------------------------------------------------------- capturing --
    def _begin_capture(self) -> None:
        if self._capturing:
            return
        self._capturing = True
        self._capture = list(self._preroll)
        self._preroll.clear()
        self._speech_frames = 0
        self._silence_frames = 0
        self._capture_started = time.monotonic()
        if self._vad is not None:
            self._vad.reset()
        player.enqueue(CUE_WAKE)
        self._set_state(LISTENING)
        bus.emit("listening.started")

    def _continue_capture(self, frame: np.ndarray) -> None:
        self._capture.append(frame)
        probability = self._vad(frame)
        threshold = float(settings.get("audio.vad.threshold", 0.45))

        if probability >= threshold:
            self._speech_frames += 1
            self._silence_frames = 0
        else:
            self._silence_frames += 1

        elapsed = time.monotonic() - self._capture_started
        silence_ms = self._silence_frames * 32
        min_speech_ms = int(settings.get("audio.vad.min_speech_ms", 220))

        if self._speech_frames * 32 >= min_speech_ms and silence_ms >= int(
            settings.get("audio.vad.silence_ms", 700)
        ):
            self._finish_capture()
            return

        # Nothing was ever said after the wake word.
        if self._speech_frames == 0 and elapsed > 4.5:
            self._reset_capture()
            self._set_state(IDLE)
            bus.emit("listening.timeout")
            return

        if elapsed > float(settings.get("audio.vad.max_utterance_seconds", 22.0)):
            self._finish_capture()

    def _reset_capture(self) -> None:
        self._capturing = False
        self._capture = []
        self._speech_frames = 0
        self._silence_frames = 0

    def _finish_capture(self) -> None:
        if not self._capturing:
            return
        audio = np.concatenate(self._capture) if self._capture else np.zeros(0, dtype=np.float32)
        spoke = self._speech_frames * 32
        self._reset_capture()
        player.enqueue(CUE_DONE)

        if spoke < int(settings.get("audio.vad.min_speech_ms", 220)) or audio.size == 0:
            self._set_state(IDLE)
            bus.emit("listening.empty")
            return

        self._busy = True
        self._set_state(THINKING)
        bus.emit("stt.transcribing", seconds=round(audio.size / SAMPLE_RATE, 2))
        self._stt_pool.submit(self._transcribe_and_dispatch, audio)

    # -------------------------------------------------------- transcription --
    def _transcribe_and_dispatch(self, audio: np.ndarray) -> None:
        try:
            result = transcriber.transcribe(audio)
        except Exception as exc:
            result = {"ok": False, "text": "", "reason": str(exc)}

        text = (result.get("text") or "").strip()
        if not result.get("ok") or not text:
            self._busy = False
            self._set_state(IDLE)
            player.enqueue(CUE_ERROR)
            bus.emit("stt.empty", reason=result.get("reason", "nothing intelligible"))
            return

        bus.emit(
            "stt.final",
            text=text,
            duration=result.get("duration"),
            elapsed=result.get("elapsed"),
            realtime_factor=result.get("realtime_factor"),
            device=result.get("device"),
        )

        # Without a wake-word model, require the name to be spoken instead.
        mode = settings.get("audio.mode", "wake_word")
        if mode == "wake_word" and not self.wake_ready and not _mentions_name(text):
            self._busy = False
            self._set_state(IDLE)
            bus.emit("wake.ignored", text=text)
            return

        # The wake phrase itself lands in the pre-roll, so it is stripped in
        # every mode before the request reaches the model.
        text = _strip_wake_word(text)

        if not _is_meaningful(text):
            self._busy = False
            self._set_state(IDLE)
            bus.emit("stt.ignored", text=result.get("text", ""))
            return

        if self._loop is not None and self.on_utterance is not None:
            asyncio.run_coroutine_threadsafe(self._dispatch(text), self._loop)
        else:
            self._busy = False
            self._set_state(IDLE)

    async def _dispatch(self, text: str) -> None:
        try:
            await self.on_utterance(text)
        except Exception as exc:
            print(f"[audio] dispatch failed: {exc}")
            bus.emit("assistant.error", message=str(exc))
        finally:
            self._busy = False
            if not self._capturing:  # a barge-in may already have taken over
                self._set_state(IDLE)

    # --------------------------------------------------------------- state --
    def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        bus.emit("state", state=state)

    def set_state(self, state: str) -> None:
        self._set_state(state)

    def trigger(self) -> None:
        """Push-to-talk: start listening, or finish the current utterance."""
        self._trigger.set()

    def cancel(self) -> None:
        self._abort.set()
        speech_service.interrupt()

    def status(self) -> dict:
        return {
            "running": self.running,
            "state": self.state,
            "mode": settings.get("audio.mode", "wake_word"),
            "wake_ready": self.wake_ready,
            "wake_error": wake.detector.error,
            "vad": self.vad_engine,
            "stt": {
                "status": transcriber.status,
                "model": settings.get("stt.model"),
                "device": transcriber.device,
                "compute_type": transcriber.compute_type,
                "error": transcriber.last_error,
            },
            "tts": {
                "engine": settings.get("tts.engine"),
                "speaking": speech_service.speaking,
                "error": speech_service.last_error,
            },
            "error": self.error,
        }


# openWakeWord only ships an acoustic model for "hey jarvis", so that phrase is
# what physically opens the microphone. The assistant answers to whatever name is
# configured, though, so the transcript is matched against both: the acoustic
# phrase and the configured name are stripped alike, and either one satisfies the
# spoken-name gate when no wake model is loaded.
_ACOUSTIC_NAME = "jarvis"
_prefix_cache: tuple[str, re.Pattern] | None = None


def _spoken_names() -> list[str]:
    names = {_ACOUSTIC_NAME}
    configured = re.sub(r"[^a-z ]", "", (settings.get("assistant.name") or "").lower()).strip()
    if configured:
        names.add(configured)
    return sorted(names, key=len, reverse=True)


def _mentions_name(text: str) -> bool:
    """True when the assistant is addressed by name anywhere in the sentence."""
    pattern = "|".join(re.escape(n) for n in _spoken_names())
    return re.search(r"\b(" + pattern + r")\b", text, re.IGNORECASE) is not None


def _wake_prefix() -> re.Pattern:
    """The leading-name pattern, rebuilt whenever the assistant is renamed."""
    global _prefix_cache
    names = _spoken_names()
    key = "|".join(names)
    if _prefix_cache is None or _prefix_cache[0] != key:
        alternatives = "|".join(re.escape(n) for n in names)
        _prefix_cache = (
            key,
            re.compile(
                r"^\s*(hey|ok|okay|hi|hello)?[\s,]*(" + alternatives + r")\b[\s,.!?—-]*",
                re.IGNORECASE,
            ),
        )
    return _prefix_cache[1]

# Whisper invents these on silence, breath and keyboard noise. Acting on them is
# what made JARVIS take a screenshot when nothing had actually been asked.
_NOISE_TRANSCRIPTS = {
    "", ".", "..", "...", "!", "?", "-",
    "you", "yeah", "yes", "no", "ok", "okay", "oh", "uh", "um", "hmm", "mm",
    "the", "a", "so", "and", "bye", "hi", "hello", "thanks", "thank you",
    "thanks for watching", "thank you for watching", "subscribe", "bye bye",
    "please subscribe", "music", "applause", "silence", "blank_audio",
}


def _strip_wake_word(text: str) -> str:
    """Remove a leading 'Hey Jarvis' so only the actual request remains."""
    stripped = _wake_prefix().sub("", text, count=1).strip()
    return stripped or ""


def _is_meaningful(text: str) -> bool:
    """Reject transcripts that carry no request.

    Short commands like "stop" or "louder" must still get through, so this
    filters on content rather than length.
    """
    cleaned = re.sub(r"[^a-z0-9\s']", " ", text.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return False
    if cleaned in _NOISE_TRANSCRIPTS:
        return False
    # A lone filler word repeated ("you you you") is still noise.
    words = cleaned.split()
    if len(set(words)) == 1 and words[0] in _NOISE_TRANSCRIPTS:
        return False
    return True


voice = VoicePipeline()
