"""The models the user cycles between.

Only one model ever runs at a time, so the roster is a simple ring: llama or
qwen3 8B for everyday questions, the coder for anything that has to produce
code or a netlist, the 14B when an answer is worth waiting for, and Groq when
the local card is busy or the question needs a much larger model.

Entries span providers, which is the whole point — switching from a local model
to Groq is the same gesture as switching between two local ones. Moving away
from Ollama hands its video memory back first, because on an 8 GB card the next
model cannot load until the last one lets go.
"""

from __future__ import annotations

import asyncio

from ..settings import settings
from .agent import PROVIDERS

# Shown instead of the raw model id, which is neither readable nor speakable.
LABELS = {
    "llama3.1:latest": "LLaMA 3.1 8B",
    "llama3.1:8b": "LLaMA 3.1 8B",
    "qwen2.5-coder:7b": "Qwen2.5 Coder 7B",
    "qwen3:14b": "Qwen3 14B",
    "qwen3:8b": "Qwen3 8B",
    "qwen2.5vl:7b": "Qwen2.5-VL 7B",
    "llama-3.3-70b-versatile": "Groq LLaMA 3.3 70B",
}

# What each one is actually for. The model switcher shows this, and the
# assistant reads it out when asked which model to use.
NOTES = {
    "llama3.1:latest": "Balanced everyday answers, and the quickest to first word.",
    "qwen3:8b": "Same speed as LLaMA but a newer generation. Good default.",
    "qwen2.5-coder:7b": "Code, SPICE netlists and schematic sources. Best for circuit work.",
    "qwen3:14b": "Strongest local reasoning. Spills past 8 GB, so it is slower.",
    "llama-3.3-70b-versatile": "Far larger than anything local, and runs off the card entirely.",
}


def label_for(model: str) -> str:
    if model in LABELS:
        return LABELS[model]
    # "qwen2.5-coder:7b" -> "Qwen2.5 Coder 7B"
    base, _, tag = model.partition(":")
    pretty = base.replace("-", " ").replace("_", " ").title()
    return f"{pretty} {tag.upper()}" if tag and tag != "latest" else pretty


def entries() -> list[dict]:
    """The configured ring, normalised."""
    raw = settings.get("llm.rotation") or []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        provider = (item.get("provider") or "").strip()
        model = (item.get("model") or "").strip()
        if provider in PROVIDERS and model:
            out.append({"provider": provider, "model": model})
    return out


def current() -> dict:
    provider = settings.get("llm.provider", "ollama")
    model = settings.get(f"llm.{provider}.model", "")
    return {"provider": provider, "model": model}


def _matches(entry: dict, active: dict) -> bool:
    return entry["provider"] == active["provider"] and entry["model"] == active["model"]


def _availability(entry: dict, probes: dict) -> tuple[bool, str]:
    """Whether this entry could answer right now, and why not if it cannot."""
    usable, reason = probes["providers"][entry["provider"]]
    if not usable:
        return False, reason

    if entry["provider"] == "ollama" and entry["model"] not in probes["installed"]:
        return False, f"not pulled yet — run 'ollama pull {entry['model']}'"
    return True, ""


async def _probe() -> dict:
    """Ask each provider once, not once per entry.

    Four of the five entries are Ollama, and the old code checked Ollama four
    times over — four health calls and four model listings for one panel. The
    answers are identical, so they are gathered once and shared.
    """
    names = {e["provider"] for e in entries()}
    checks = await asyncio.gather(
        *(asyncio.to_thread(PROVIDERS[n].available) for n in names)
    )
    providers = dict(zip(names, checks))

    installed: set[str] = set()
    if providers.get("ollama", (False, ""))[0]:
        installed = {m["name"] for m in await PROVIDERS["ollama"].installed()}
    return {"providers": providers, "installed": installed}


async def catalogue() -> list[dict]:
    """Every entry with its label, note and availability, for the UI."""
    active = current()
    probes = await _probe()
    results = [_availability(e, probes) for e in entries()]
    return [
        {
            "provider": entry["provider"],
            "model": entry["model"],
            "label": label_for(entry["model"]),
            "note": NOTES.get(entry["model"], ""),
            "local": entry["provider"] == "ollama",
            "available": ok,
            "reason": reason,
            "active": _matches(entry, active),
        }
        for entry, (ok, reason) in zip(entries(), results)
    ]


async def _activate(entry: dict) -> dict:
    """Point the assistant at one entry, freeing the last model's VRAM first."""
    was = current()
    if was["provider"] == "ollama" and not _matches(entry, was):
        await PROVIDERS["ollama"].release_vram()

    settings.set("llm.provider", entry["provider"])
    settings.set(f"llm.{entry['provider']}.model", entry["model"])
    return {
        "ok": True,
        "provider": entry["provider"],
        "model": entry["model"],
        "label": label_for(entry["model"]),
    }


async def step(direction: int = 1) -> dict:
    """Move to the next usable entry in the ring.

    Unavailable entries are skipped rather than selected and then failed on —
    cycling onto Groq with no key would otherwise leave the assistant mute.
    """
    ring = entries()
    if len(ring) < 2:
        return {"ok": False, "reason": "only one model is configured"}

    active = current()
    start = next((i for i, e in enumerate(ring) if _matches(e, active)), -1)

    for hop in range(1, len(ring) + 1):
        candidate = ring[(start + hop * direction) % len(ring)]
        if _matches(candidate, active):
            continue
        ok, reason = await _availability(candidate)
        if ok:
            return await _activate(candidate)

    return {"ok": False, "reason": "no other model is ready to take over"}


async def select(ref: str) -> dict:
    """Pick an entry by model id, label, or a distinctive part of either."""
    ref = (ref or "").strip().lower()
    if not ref:
        return {"ok": False, "reason": "no model was named"}

    ring = entries()
    match = next((e for e in ring if e["model"].lower() == ref), None)
    if match is None:
        match = next((e for e in ring if label_for(e["model"]).lower() == ref), None)
    if match is None:
        match = next(
            (e for e in ring if ref in e["model"].lower() or ref in label_for(e["model"]).lower()),
            None,
        )
    if match is None:
        names = ", ".join(label_for(e["model"]) for e in ring)
        return {"ok": False, "reason": f"'{ref}' is not one of my models. I have: {names}."}

    ok, reason = await _availability(match)
    if not ok:
        return {"ok": False, "reason": f"{label_for(match['model'])} is unavailable — {reason}"}
    return await _activate(match)
