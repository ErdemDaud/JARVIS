"""Clock, timers and reminders.

Timers are real asyncio tasks; when one elapses it calls the announcer that the
voice pipeline installs at start-up, so JARVIS actually speaks up.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..bus import bus
from .registry import registry

_counter = itertools.count(1)
_timers: dict[int, dict] = {}
_announce: Callable[[str], Awaitable[None]] | None = None


def set_announcer(callback: Callable[[str], Awaitable[None]]) -> None:
    """Install the coroutine used to speak a fired timer."""
    global _announce
    _announce = callback


def _describe(seconds: int) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    chunks = []
    if hours:
        chunks.append(f"{hours} hour{'s' if hours > 1 else ''}")
    if minutes:
        chunks.append(f"{minutes} minute{'s' if minutes > 1 else ''}")
    if secs and not hours:
        chunks.append(f"{secs} second{'s' if secs > 1 else ''}")
    return " and ".join(chunks) or "0 seconds"


async def _run_timer(timer_id: int) -> None:
    entry = _timers.get(timer_id)
    if entry is None:
        return
    try:
        await asyncio.sleep(max(0.0, entry["fires_at"] - dt.datetime.now().timestamp()))
    except asyncio.CancelledError:
        return

    _timers.pop(timer_id, None)
    label = entry["label"]
    message = f"Timer complete{f': {label}' if label else ''}."
    bus.emit("timer.fired", id=timer_id, label=label, message=message)
    if _announce is not None:
        try:
            await _announce(message)
        except Exception as exc:
            print(f"[timers] announcement failed: {exc}")


@registry.register(
    "get_datetime",
    "The current date and time, optionally in another city's timezone.",
    {
        "type": "object",
        "properties": {
            "timezone": {
                "type": "string",
                "description": "IANA zone such as 'Europe/London'. Omit for local time.",
            }
        },
    },
    group="time",
    examples=["What time is it in Tokyo?"],
)
def get_datetime(timezone: str = "") -> dict:
    zone = None
    if timezone:
        try:
            zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return {"ok": False, "summary": f"'{timezone}' is not a timezone I recognise."}

    now = dt.datetime.now(zone) if zone else dt.datetime.now()
    where = f" in {timezone.split('/')[-1].replace('_', ' ')}" if timezone else ""
    return {
        "ok": True,
        "summary": f"It is {now.strftime('%H:%M')}{where} on {now.strftime('%A, %d %B %Y')}.",
        "iso": now.isoformat(timespec="seconds"),
    }


@registry.register(
    "set_timer",
    "Start a countdown timer. JARVIS announces it out loud when it elapses.",
    {
        "type": "object",
        "properties": {
            "seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
            "label": {"type": "string", "description": "What the timer is for."},
        },
        "required": ["seconds"],
    },
    group="time",
    examples=["Set a timer for ten minutes"],
)
async def set_timer(seconds: int, label: str = "") -> dict:
    seconds = max(1, min(86400, int(seconds)))
    timer_id = next(_counter)
    fires_at = dt.datetime.now().timestamp() + seconds

    entry = {"id": timer_id, "label": label.strip(), "fires_at": fires_at, "seconds": seconds}
    _timers[timer_id] = entry
    entry["task"] = asyncio.create_task(_run_timer(timer_id))

    bus.emit("timer.started", id=timer_id, label=entry["label"], fires_at=fires_at, seconds=seconds)
    suffix = f" for {label}" if label else ""
    return {
        "ok": True,
        "summary": f"Timer set for {_describe(seconds)}{suffix}.",
        "id": timer_id,
        "fires_at": fires_at,
    }


@registry.register(
    "list_timers",
    "List timers that are still counting down.",
    group="time",
)
def list_timers() -> dict:
    now = dt.datetime.now().timestamp()
    active = [
        {
            "id": entry["id"],
            "label": entry["label"],
            "remaining_seconds": max(0, round(entry["fires_at"] - now)),
        }
        for entry in _timers.values()
    ]
    if not active:
        return {"ok": True, "summary": "No timers are running.", "timers": []}
    spoken = ", ".join(
        f"{t['label'] or 'unnamed'} with {_describe(t['remaining_seconds'])} left" for t in active
    )
    return {"ok": True, "summary": f"{len(active)} running: {spoken}.", "timers": active}


@registry.register(
    "cancel_timer",
    "Cancel a running timer by its id, or all of them.",
    {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "Omit to cancel every timer."},
        },
    },
    group="time",
)
def cancel_timer(id: int | None = None) -> dict:
    if id is None:
        count = len(_timers)
        for entry in list(_timers.values()):
            entry["task"].cancel()
        _timers.clear()
        bus.emit("timer.cancelled", id=None)
        return {"ok": True, "summary": f"Cancelled {count} timer{'s' if count != 1 else ''}."}

    entry = _timers.pop(int(id), None)
    if entry is None:
        return {"ok": False, "summary": f"There is no timer {id}."}
    entry["task"].cancel()
    bus.emit("timer.cancelled", id=int(id))
    return {"ok": True, "summary": f"Timer {id} cancelled."}


def active_timers() -> list[dict]:
    now = dt.datetime.now().timestamp()
    return [
        {"id": e["id"], "label": e["label"], "remaining_seconds": max(0, round(e["fires_at"] - now))}
        for e in _timers.values()
    ]
