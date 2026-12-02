"""Who is allowed to talk to this assistant.

Until now the answer was "whoever is sitting at this machine", because the
server only ever listened on loopback. Letting a phone in means listening on
the network, and on the network the assistant is a very powerful thing to leave
open: it types on the keyboard, opens applications and can shut the machine
down. So nothing outside loopback is trusted without a token.

Pairing is deliberately old-fashioned. The desktop shows a QR containing a
short-lived code; the phone trades that code for a long-lived token, once. The
code dies on use or after five minutes, and only the token's hash is ever
written to disk, so a stolen devices file cannot be replayed.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field

from .settings import DATA_DIR

DEVICES_PATH = DATA_DIR / "devices.json"

PAIRING_TTL_SECONDS = 300
TOKEN_BYTES = 32
CODE_DIGITS = 8

# What a paired phone may do. The desktop window keeps everything; a phone gets
# conversation, documents and drawings but nothing that drives the machine —
# press_keys and type_text are a remote keyboard, and a lost phone should not be.
PROFILES: dict[str, set[str]] = {
    "full": set(),
    "phone": {
        "press_keys",
        "type_text",
        "power_action",
        "terminate_process",
        "open_app",
        "close_app",
        "focus_window",
        "lock_workstation",
        "media_control",
        "clipboard",
        "set_volume",
    },
}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class Device:
    device_id: str
    name: str
    token_hash: str
    profile: str = "phone"
    created_at: float = 0.0
    last_seen: float = 0.0

    def summary(self) -> dict:
        data = asdict(self)
        data.pop("token_hash")          # never leaves the machine
        return data


@dataclass
class PairingCode:
    code: str
    expires_at: float
    used: bool = False


class DeviceRegistry:
    def __init__(self) -> None:
        self._devices: dict[str, Device] = {}
        self._by_hash: dict[str, str] = {}
        self._pending: PairingCode | None = None
        self._lock = threading.Lock()
        self._load()

    # ── persistence ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not DEVICES_PATH.exists():
            return
        try:
            raw = json.loads(DEVICES_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[security] could not read paired devices: {exc}")
            return
        for item in raw if isinstance(raw, list) else []:
            try:
                device = Device(**item)
            except TypeError:
                continue
            self._devices[device.device_id] = device
            self._by_hash[device.token_hash] = device.device_id

    def _save(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            DEVICES_PATH.write_text(
                json.dumps([asdict(d) for d in self._devices.values()], indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"[security] could not save paired devices: {exc}")

    # ── pairing ────────────────────────────────────────────────────────
    def start_pairing(self) -> PairingCode:
        """Mint a fresh code, replacing any earlier one that is still waiting."""
        with self._lock:
            code = "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))
            self._pending = PairingCode(code=code, expires_at=time.time() + PAIRING_TTL_SECONDS)
            return self._pending

    def pending_code(self) -> PairingCode | None:
        with self._lock:
            pending = self._pending
            if pending is None or pending.used or time.time() > pending.expires_at:
                return None
            return pending

    def cancel_pairing(self) -> None:
        with self._lock:
            self._pending = None

    def redeem(self, code: str, name: str, profile: str = "phone") -> tuple[str, Device] | None:
        """Trade a pairing code for a token. Returns None if the code is no good."""
        code = (code or "").strip()
        with self._lock:
            pending = self._pending
            if pending is None or pending.used:
                return None
            if time.time() > pending.expires_at:
                self._pending = None
                return None
            if not secrets.compare_digest(pending.code, code):
                return None

            pending.used = True
            self._pending = None

            token = secrets.token_urlsafe(TOKEN_BYTES)
            device = Device(
                device_id=secrets.token_hex(8),
                name=(name or "Phone").strip()[:40] or "Phone",
                token_hash=_hash(token),
                profile=profile if profile in PROFILES else "phone",
                created_at=time.time(),
                last_seen=time.time(),
            )
            self._devices[device.device_id] = device
            self._by_hash[device.token_hash] = device.device_id
            self._save()
            return token, device

    # ── using a token ──────────────────────────────────────────────────
    def resolve(self, token: str) -> Device | None:
        if not token:
            return None
        with self._lock:
            device_id = self._by_hash.get(_hash(token))
            if device_id is None:
                return None
            device = self._devices[device_id]
            device.last_seen = time.time()
            return device

    def devices(self) -> list[Device]:
        with self._lock:
            return sorted(self._devices.values(), key=lambda d: d.last_seen, reverse=True)

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            device = self._devices.pop(device_id, None)
            if device is None:
                return False
            self._by_hash.pop(device.token_hash, None)
            self._save()
            return True

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._devices)
            self._devices.clear()
            self._by_hash.clear()
            self._save()
            return count


def blocked_tools(profile: str) -> set[str]:
    return PROFILES.get(profile, PROFILES["phone"])


registry = DeviceRegistry()
