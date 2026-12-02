"""A tiny thread-safe pub/sub bus.

Audio capture, playback and wake-word detection all run on their own threads and
need to push events into the asyncio world that serves the WebSocket clients.
``EventBus.emit`` is safe to call from any thread; subscribers each get a bounded
queue so a slow client can never stall the audio pipeline — its backlog is
dropped instead.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

# Event types whose payloads are cheap and frequent; dropping them under
# pressure is preferable to letting a queue grow.
LOSSY_EVENTS = {"audio.level", "audio.spectrum", "telemetry"}


class EventBus:
    def __init__(self, maxsize: int = 256):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queues: set[asyncio.Queue] = set()
        self._maxsize = maxsize

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # ------------------------------------------------------------ publish --
    def emit(self, event_type: str, **payload: Any) -> None:
        message = {"type": event_type, "ts": time.time(), **payload}
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._dispatch, message)
        except RuntimeError:
            pass  # loop shutting down

    def _dispatch(self, message: dict) -> None:
        lossy = message["type"] in LOSSY_EVENTS
        for queue in list(self._queues):
            if queue.full():
                if lossy:
                    continue
                try:
                    queue.get_nowait()  # make room, keep the newest
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    # ---------------------------------------------------------- subscribe --
    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._maxsize)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    @property
    def client_count(self) -> int:
        return len(self._queues)


bus = EventBus()
