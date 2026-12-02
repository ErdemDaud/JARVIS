"""Text to speech: engines, playback and barge-in.

Three engines are supported and picked in settings:

* ``edge``   — Microsoft neural voices. No download, excellent quality, needs the
               network. en-GB-RyanNeural is the closest thing to the film voice.
* ``kokoro`` — Kokoro-82M running locally (GPU if present). Best offline quality.
* ``piper``  — small offline ONNX voices; fastest on a CPU-only machine.

Everything is normalised to 24 kHz mono float32 and pushed through one output
stream, which also feeds the level and spectrum the HUD draws while JARVIS talks.
"""

from __future__ import annotations

import asyncio
import io
import re
import threading
import time
from collections import deque

import numpy as np

from ..bus import bus
from ..settings import MODELS_DIR, settings
from . import devices

RATE = 24000
BLOCK = 1024
SPECTRUM_BANDS = 28

# Things that read badly when spoken aloud.
_MARKDOWN = re.compile(r"[*_`#>]|\[(.*?)\]\(.*?\)")
_MULTISPACE = re.compile(r"\s+")


def _friendly_speech_error(exc: Exception) -> str:
    """Turn transport noise into something worth reading in the console."""
    text = str(exc)
    if "getaddrinfo" in text or "Cannot connect to host" in text or "Temporary failure" in text:
        return "the voice service is unreachable — no network"
    if "timed out" in text.lower():
        return "the voice service timed out"
    return text[:160]


def clean_for_speech(text: str) -> str:
    text = _MARKDOWN.sub(r"\1", text or "")
    text = text.replace("&", " and ").replace("…", "...")
    return _MULTISPACE.sub(" ", text).strip()


def decode_compressed_audio(data: bytes, target_rate: int = RATE) -> np.ndarray:
    """Decode MP3/WAV bytes to mono float32 at ``target_rate`` using PyAV."""
    import av

    container = av.open(io.BytesIO(data))
    resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=target_rate)
    pieces: list[np.ndarray] = []
    try:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                pieces.append(resampled.to_ndarray().reshape(-1))
        for resampled in resampler.resample(None):  # flush
            pieces.append(resampled.to_ndarray().reshape(-1))
    finally:
        container.close()
    if not pieces:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(pieces).astype(np.float32)


def resample_linear(audio: np.ndarray, source_rate: int, target_rate: int = RATE) -> np.ndarray:
    if source_rate == target_rate or audio.size == 0:
        return audio.astype(np.float32)
    duration = audio.shape[0] / source_rate
    target_length = int(duration * target_rate)
    source_x = np.linspace(0, duration, audio.shape[0], endpoint=False)
    target_x = np.linspace(0, duration, target_length, endpoint=False)
    return np.interp(target_x, source_x, audio).astype(np.float32)


# ------------------------------------------------------------------ engines --


class EdgeEngine:
    name = "edge"

    async def synthesize(self, text: str) -> np.ndarray:
        import edge_tts

        communicate = edge_tts.Communicate(
            text=text,
            voice=settings.get("tts.edge.voice", "en-GB-RyanNeural"),
            rate=settings.get("tts.edge.rate", "+0%"),
            pitch=settings.get("tts.edge.pitch", "+0Hz"),
        )
        # Waking from sleep often means one failed lookup before Wi-Fi is back,
        # so a single quick retry saves the whole reply.
        last: Exception | None = None
        for attempt in range(2):
            try:
                buffer = bytearray()
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        buffer.extend(chunk["data"])
                break
            except Exception as exc:
                last = exc
                if attempt == 0:
                    await asyncio.sleep(0.7)
        else:
            raise last

        if not buffer:
            return np.zeros(0, dtype=np.float32)
        return await asyncio.to_thread(decode_compressed_audio, bytes(buffer))


class KokoroEngine:
    name = "kokoro"

    def __init__(self) -> None:
        self._pipeline = None
        self._voice = ""

    def _ensure(self, voice: str):
        # 'b' selects the British G2P frontend, 'a' the American one.
        lang_code = "b" if voice.startswith(("bm_", "bf_")) else "a"
        if self._pipeline is None or self._voice[:1] != voice[:1]:
            from kokoro import KPipeline

            self._pipeline = KPipeline(lang_code=lang_code)
            self._voice = voice
        return self._pipeline

    def _run(self, text: str) -> np.ndarray:
        voice = settings.get("tts.kokoro.voice", "bm_george")
        pipeline = self._ensure(voice)
        speed = float(settings.get("tts.kokoro.speed", 1.0))
        chunks = []
        for result in pipeline(text, voice=voice, speed=speed):
            audio = result[2] if isinstance(result, tuple) else getattr(result, "audio", None)
            if audio is None:
                continue
            chunks.append(np.asarray(audio, dtype=np.float32).reshape(-1))
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks)  # Kokoro emits 24 kHz natively

    async def synthesize(self, text: str) -> np.ndarray:
        return await asyncio.to_thread(self._run, text)


class PiperEngine:
    name = "piper"
    BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

    def __init__(self) -> None:
        self._voice = None
        self._voice_id = ""

    def _model_path(self, voice_id: str):
        import httpx

        directory = MODELS_DIR / "piper"
        directory.mkdir(parents=True, exist_ok=True)
        onnx = directory / f"{voice_id}.onnx"
        config = directory / f"{voice_id}.onnx.json"
        if onnx.exists() and config.exists():
            return onnx

        # en_GB-alan-medium -> en/en_GB/alan/medium/en_GB-alan-medium.onnx
        locale, speaker, quality = voice_id.split("-", 2)
        remote = f"{self.BASE_URL}/{locale.split('_')[0]}/{locale}/{speaker}/{quality}/{voice_id}.onnx"
        for url, destination in ((remote, onnx), (remote + ".json", config)):
            with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as response:
                response.raise_for_status()
                with open(destination, "wb") as handle:
                    for block in response.iter_bytes():
                        handle.write(block)
        return onnx

    def _run(self, text: str) -> np.ndarray:
        from piper import PiperVoice

        voice_id = settings.get("tts.piper.voice", "en_GB-alan-medium")
        if self._voice is None or self._voice_id != voice_id:
            self._voice = PiperVoice.load(str(self._model_path(voice_id)))
            self._voice_id = voice_id

        pieces: list[np.ndarray] = []
        rate = 22050
        for chunk in self._voice.synthesize(text):
            raw = getattr(chunk, "audio_int16_bytes", None)
            if raw is None:
                raw = bytes(chunk)
            rate = getattr(chunk, "sample_rate", rate)
            pieces.append(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0)

        if not pieces:
            return np.zeros(0, dtype=np.float32)
        return resample_linear(np.concatenate(pieces), rate)

    async def synthesize(self, text: str) -> np.ndarray:
        return await asyncio.to_thread(self._run, text)


class WindowsEngine:
    """The voices Windows itself ships (SAPI5).

    Not as good as the neural engines, but it needs no network and no download,
    and it synthesises in about ten milliseconds. That makes it the safety net:
    when the network drops mid-conversation, JARVIS keeps talking instead of
    going silent.
    """

    name = "windows"
    SAPI_24KHZ_16BIT_MONO = 26  # SpeechAudioFormatType — matches RATE exactly

    def _run(self, text: str) -> np.ndarray:
        import comtypes.client

        try:
            comtypes.CoInitialize()
        except OSError:
            pass  # already initialised on this thread

        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        wanted = (settings.get("tts.windows.voice") or "").strip().lower()
        if wanted:
            for token in voice.GetVoices():
                if wanted in token.GetDescription().lower():
                    voice.Voice = token
                    break

        stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
        stream.Format.Type = self.SAPI_24KHZ_16BIT_MONO
        voice.AudioOutputStream = stream
        voice.Speak(text)

        raw = bytes(bytearray(stream.GetData()))
        if not raw:
            return np.zeros(0, dtype=np.float32)
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    async def synthesize(self, text: str) -> np.ndarray:
        return await asyncio.to_thread(self._run, text)

    @staticmethod
    def available_voices() -> list[str]:
        try:
            import comtypes.client

            try:
                comtypes.CoInitialize()
            except OSError:
                pass
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            return [t.GetDescription() for t in voice.GetVoices()]
        except Exception:
            return []


ENGINES = {
    "edge": EdgeEngine,
    "kokoro": KokoroEngine,
    "piper": PiperEngine,
    "windows": WindowsEngine,
}
_engine_cache: dict[str, object] = {}


def get_engine():
    name = settings.get("tts.engine", "edge")
    factory = ENGINES.get(name, EdgeEngine)
    if name not in _engine_cache:
        _engine_cache[name] = factory()
    return _engine_cache[name]


def reset_engine() -> None:
    _engine_cache.clear()


# ------------------------------------------------------------------- player --


class Player:
    """Single output stream with an interruptible queue."""

    def __init__(self) -> None:
        self._queue: deque[np.ndarray] = deque()
        self._current: np.ndarray | None = None
        self._cursor = 0
        self._lock = threading.Lock()
        self._stream = None
        self._device: int | None = None
        self._last_emit = 0.0
        self._idle_since = time.monotonic()

    # -------------------------------------------------------------- stream --
    def _ensure_stream(self) -> None:
        device = devices.resolve(settings.get("audio.output_device"), "output")
        if self._stream is not None and self._device == device:
            return
        self._close_stream()

        import sounddevice as sd

        self._stream = sd.OutputStream(
            samplerate=RATE,
            channels=1,
            dtype="float32",
            blocksize=BLOCK,
            device=device,
            callback=self._callback,
        )
        self._device = device
        self._stream.start()

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
        self._stream = None

    def _callback(self, outdata, frames, _time, _status) -> None:
        gain = float(settings.get("tts.volume", 0.9))
        produced = 0
        out = outdata.reshape(-1)

        with self._lock:
            while produced < frames:
                if self._current is None or self._cursor >= len(self._current):
                    if not self._queue:
                        break
                    self._current = self._queue.popleft()
                    self._cursor = 0
                take = min(frames - produced, len(self._current) - self._cursor)
                out[produced : produced + take] = self._current[self._cursor : self._cursor + take]
                self._cursor += take
                produced += take

        if produced < frames:
            out[produced:] = 0.0
        if gain != 1.0:
            out *= gain

        self._publish_levels(out[:produced] if produced else None)

    def _publish_levels(self, block: np.ndarray | None) -> None:
        now = time.monotonic()
        if now - self._last_emit < 0.04:
            return
        self._last_emit = now

        if block is None or block.size == 0:
            if now - self._idle_since < 0.5:
                bus.emit("audio.level", source="output", level=0.0, bands=[0.0] * SPECTRUM_BANDS)
            return

        self._idle_since = now
        level = float(np.sqrt(np.mean(np.square(block))))
        spectrum = np.abs(np.fft.rfft(block * np.hanning(block.size)))
        if spectrum.size >= SPECTRUM_BANDS:
            edges = np.geomspace(1, spectrum.size - 1, SPECTRUM_BANDS + 1).astype(int)
            bands = [float(spectrum[edges[i] : max(edges[i] + 1, edges[i + 1])].mean()) for i in range(SPECTRUM_BANDS)]
            peak = max(bands) or 1.0
            bands = [round(min(1.0, b / peak), 3) for b in bands]
        else:
            bands = [0.0] * SPECTRUM_BANDS

        bus.emit(
            "audio.level",
            source="output",
            level=round(min(1.0, level * 4), 3),
            bands=bands,
        )

    # ------------------------------------------------------------ playback --
    def enqueue(self, audio: np.ndarray) -> None:
        if audio is None or audio.size == 0:
            return
        self._ensure_stream()
        with self._lock:
            self._queue.append(np.ascontiguousarray(audio, dtype=np.float32))

    def stop(self) -> None:
        with self._lock:
            self._queue.clear()
            self._current = None
            self._cursor = 0

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._queue) or (
                self._current is not None and self._cursor < len(self._current)
            )

    def queued_seconds(self) -> float:
        with self._lock:
            pending = sum(len(chunk) for chunk in self._queue)
            if self._current is not None:
                pending += max(0, len(self._current) - self._cursor)
        return pending / RATE

    def shutdown(self) -> None:
        self.stop()
        self._close_stream()


player = Player()


# ------------------------------------------------------------------ service --


class SpeechService:
    """Serialises synthesis so sentences are spoken in the order they arrive."""

    # After a network engine fails, stop retrying it for this long. Without it
    # every sentence of a reply would pay its own DNS timeout during an outage.
    FALLBACK_COOLDOWN = 60.0

    def __init__(self) -> None:
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker: asyncio.Task | None = None
        self._speaking = False
        self._generation = 0
        self.last_error = ""
        self._fallback_until = 0.0
        self._fallback = WindowsEngine()

    @property
    def on_fallback(self) -> bool:
        return time.monotonic() < self._fallback_until

    async def _synthesize(self, text: str) -> np.ndarray:
        """Speak with the chosen engine, or the offline one if it is unreachable."""
        engine = get_engine()
        offline_only = isinstance(engine, WindowsEngine)

        if not offline_only and self.on_fallback:
            return await self._fallback.synthesize(text)

        try:
            audio = await engine.synthesize(text)
            if not offline_only and self._fallback_until:
                self._fallback_until = 0.0
                self.last_error = ""
                bus.emit("speech.restored", engine=settings.get("tts.engine"))
            return audio
        except Exception as exc:
            self.last_error = str(exc)
            if offline_only:
                raise

            self._fallback_until = time.monotonic() + self.FALLBACK_COOLDOWN
            bus.emit(
                "speech.degraded",
                engine=settings.get("tts.engine"),
                message=_friendly_speech_error(exc),
                seconds=int(self.FALLBACK_COOLDOWN),
            )
            return await self._fallback.synthesize(text)

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            text = await self._queue.get()
            generation = self._generation
            try:
                audio = await self._synthesize(clean_for_speech(text))
            except Exception as exc:
                self.last_error = str(exc)
                bus.emit("speech.error", message=_friendly_speech_error(exc),
                         engine=settings.get("tts.engine"))
                audio = np.zeros(0, dtype=np.float32)

            if generation != self._generation:
                continue  # interrupted while we were synthesising

            if audio.size:
                if not self._speaking:
                    self._speaking = True
                    bus.emit("speech.started")
                player.enqueue(audio)

            # Nothing more queued: wait for the stream to drain before
            # declaring the turn finished, unless a new sentence shows up.
            while self._queue.empty() and player.busy and generation == self._generation:
                await asyncio.sleep(0.06)
            if self._queue.empty() and generation == self._generation and self._speaking and not player.busy:
                self._speaking = False
                bus.emit("speech.ended")

    async def warm_up(self) -> None:
        """Synthesise a throwaway phrase so the first real reply starts fast."""
        if settings.get("tts.engine") == "none":
            return
        try:
            await self._synthesize("Systems online.")
        except Exception as exc:
            self.last_error = str(exc)
            bus.emit("speech.error", message=_friendly_speech_error(exc),
                     engine=settings.get("tts.engine"))

    async def say(self, text: str) -> None:
        text = clean_for_speech(text)
        if not text or not settings.get("tts.auto_speak", True):
            return
        if settings.get("tts.engine") == "none":
            return
        self.start()
        await self._queue.put(text)

    def interrupt(self) -> None:
        self._generation += 1
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        player.stop()
        if self._speaking:
            self._speaking = False
            bus.emit("speech.ended", interrupted=True)

    @property
    def speaking(self) -> bool:
        return self._speaking or player.busy

    async def wait_until_quiet(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while self.speaking and time.monotonic() < deadline:
            await asyncio.sleep(0.05)


speech_service = SpeechService()
