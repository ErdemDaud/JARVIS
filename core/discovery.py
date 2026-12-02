"""Letting the phone find this machine without being told where it is.

A home router hands out addresses by DHCP, so the machine's IP changes on its
own schedule. Typing it into the phone once would work until the next lease.
Instead the assistant announces itself on the local network as
``_jarvis._tcp.local``; the phone looks up that name and gets whatever address
is current, which is what makes reconnecting after a network change automatic.

Nothing here leaves the local network — mDNS is link-local by design.
"""

from __future__ import annotations

import socket

SERVICE_TYPE = "_jarvis._tcp.local."

_zeroconf = None
_info = None


def lan_address() -> str:
    """The address this machine has on the local network.

    Asking the routing table which interface would reach the internet is the
    reliable way to pick one on a machine with several — no packet is sent.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def advertise(port: int) -> bool:
    """Start announcing the assistant on the local network."""
    global _zeroconf, _info
    if _zeroconf is not None:
        return True

    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        print("[discovery] zeroconf is not installed; the phone will need the address typed in")
        return False

    address = lan_address()
    if address == "127.0.0.1":
        print("[discovery] no local network address; not advertising")
        return False

    try:
        hostname = socket.gethostname().split(".")[0]
        _info = ServiceInfo(
            SERVICE_TYPE,
            f"JARVIS on {hostname}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(address)],
            port=port,
            properties={"host": hostname, "version": "1"},
            server=f"{hostname}.local.",
        )
        _zeroconf = Zeroconf()
        _zeroconf.register_service(_info)
        print(f"[discovery] announcing on {address}:{port} as {SERVICE_TYPE}")
        return True
    except Exception as exc:
        print(f"[discovery] could not announce: {exc}")
        _zeroconf = None
        _info = None
        return False


def withdraw() -> None:
    global _zeroconf, _info
    if _zeroconf is None:
        return
    try:
        if _info is not None:
            _zeroconf.unregister_service(_info)
        _zeroconf.close()
    except Exception:
        pass
    finally:
        _zeroconf = None
        _info = None
