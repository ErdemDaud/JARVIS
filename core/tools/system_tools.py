"""Hardware telemetry and machine control."""

from __future__ import annotations

import ctypes
import datetime as dt
import platform
import shutil
import socket
import subprocess
import time

import psutil

from .registry import registry

_BOOT_TIME = psutil.boot_time()


def _pct(value: float) -> str:
    return f"{value:.0f}%"


def _gpu_snapshot() -> dict | None:
    """Query NVIDIA telemetry when the tooling is present."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [
                exe,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        line = out.stdout.strip().splitlines()[0]
        name, util, used, total, temp = [p.strip() for p in line.split(",")]
        return {
            "name": name,
            "utilization": float(util),
            "memory_used_gb": round(float(used) / 1024, 1),
            "memory_total_gb": round(float(total) / 1024, 1),
            "temperature_c": float(temp),
        }
    except Exception:
        return None


_last_snapshot: dict | None = None


def cached_snapshot() -> dict:
    """The most recent telemetry, without touching nvidia-smi.

    Reading the GPU shells out and costs ~60 ms, which has no business running
    on the event loop every time the interface asks for state.
    """
    return _last_snapshot if _last_snapshot is not None else snapshot()


def snapshot() -> dict:
    """Full telemetry dict. Called on a timer for the HUD, not only by the LLM."""
    global _last_snapshot
    memory = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage("C:\\")
    except OSError:
        disk = psutil.disk_usage("/")

    freq = psutil.cpu_freq()
    battery = psutil.sensors_battery()
    net = psutil.net_io_counters()

    data = {
        "cpu": {
            "percent": psutil.cpu_percent(interval=None),
            "cores": psutil.cpu_count(logical=True),
            "physical_cores": psutil.cpu_count(logical=False) or 0,
            "frequency_ghz": round((freq.current or 0) / 1000, 2) if freq else 0.0,
            "per_core": psutil.cpu_percent(interval=None, percpu=True),
        },
        "memory": {
            "percent": memory.percent,
            "used_gb": round(memory.used / 1024**3, 1),
            "total_gb": round(memory.total / 1024**3, 1),
        },
        "disk": {
            "percent": disk.percent,
            "free_gb": round(disk.free / 1024**3, 1),
            "total_gb": round(disk.total / 1024**3, 1),
        },
        "battery": (
            {
                "present": True,
                "percent": round(battery.percent),
                "plugged": bool(battery.power_plugged),
                "minutes_left": (
                    round(battery.secsleft / 60)
                    if battery.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN)
                    else None
                ),
            }
            if battery
            else {"present": False, "percent": 100, "plugged": True, "minutes_left": None}
        ),
        "gpu": _gpu_snapshot(),
        "network": {
            "sent_mb": round(net.bytes_sent / 1024**2, 1),
            "received_mb": round(net.bytes_recv / 1024**2, 1),
        },
        "uptime_seconds": int(time.time() - _BOOT_TIME),
        "host": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "clock": dt.datetime.now().strftime("%H:%M:%S"),
    }
    _last_snapshot = data
    return data


@registry.register(
    "get_system_status",
    "Read live machine telemetry: CPU load, memory, disk, GPU, battery and uptime. "
    "Use this whenever the user asks how the system, computer or hardware is doing.",
    group="system",
    examples=["How is the system holding up?", "Run diagnostics"],
)
def get_system_status() -> dict:
    data = snapshot()
    parts = [
        f"CPU at {_pct(data['cpu']['percent'])} across {data['cpu']['cores']} threads",
        f"memory at {_pct(data['memory']['percent'])} ({data['memory']['used_gb']} of {data['memory']['total_gb']} GB)",
        f"{data['disk']['free_gb']} GB free on the system drive",
    ]
    if data["gpu"]:
        parts.append(
            f"the {data['gpu']['name']} at {_pct(data['gpu']['utilization'])} and {data['gpu']['temperature_c']:.0f} degrees"
        )
    if data["battery"]["present"]:
        state = "on mains power" if data["battery"]["plugged"] else "on battery"
        parts.append(f"battery {data['battery']['percent']}% {state}")
    uptime_hours = data["uptime_seconds"] / 3600
    parts.append(f"uptime {uptime_hours:.1f} hours")
    return {"ok": True, "summary": ", ".join(parts) + ".", "telemetry": data}


# --------------------------------------------------------------------- audio --

def _endpoint_volume():
    """Windows Core Audio master volume interface (absolute, not key simulation)."""
    import comtypes
    from pycaw.pycaw import AudioUtilities

    # Tools run on worker threads, and COM has to be initialised on each one.
    try:
        comtypes.CoInitialize()
    except OSError:
        pass  # already initialised in another apartment model

    return AudioUtilities.GetSpeakers().EndpointVolume


@registry.register(
    "set_volume",
    "Control the Windows master output volume. Use action='set' with level 0-100 for an "
    "absolute level, 'up'/'down' for a relative nudge, or 'mute'/'unmute'.",
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["set", "up", "down", "mute", "unmute", "toggle_mute"],
            },
            "level": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Target level for 'set', or step size for up/down. Defaults to 10 for steps.",
            },
        },
        "required": ["action"],
    },
    group="system",
    examples=["Set the volume to forty percent", "Mute the speakers"],
)
def set_volume(action: str, level: int | None = None) -> dict:
    try:
        volume = _endpoint_volume()
    except Exception as exc:
        return {"ok": False, "summary": f"The audio endpoint is unavailable: {exc}"}

    action = (action or "").lower()
    current = round(volume.GetMasterVolumeLevelScalar() * 100)

    if action == "set":
        if level is None:
            return {"ok": False, "summary": "No level was given for an absolute volume change."}
        target = max(0, min(100, int(level)))
    elif action == "up":
        target = min(100, current + int(level or 10))
    elif action == "down":
        target = max(0, current - int(level or 10))
    elif action in ("mute", "unmute", "toggle_mute"):
        muted = bool(volume.GetMute())
        new_state = not muted if action == "toggle_mute" else (action == "mute")
        volume.SetMute(int(new_state), None)
        return {
            "ok": True,
            "summary": f"Output {'muted' if new_state else 'unmuted'}.",
            "muted": new_state,
            "volume": current,
        }
    else:
        return {"ok": False, "summary": f"'{action}' is not a volume action."}

    volume.SetMute(0, None)
    volume.SetMasterVolumeLevelScalar(target / 100.0, None)
    return {"ok": True, "summary": f"Volume set to {target} percent.", "volume": target}


@registry.register(
    "get_volume",
    "Read the current Windows master output volume and mute state.",
    group="system",
)
def get_volume() -> dict:
    try:
        volume = _endpoint_volume()
        level = round(volume.GetMasterVolumeLevelScalar() * 100)
        muted = bool(volume.GetMute())
    except Exception as exc:
        return {"ok": False, "summary": f"The audio endpoint is unavailable: {exc}"}
    state = " and muted" if muted else ""
    return {"ok": True, "summary": f"Volume is at {level} percent{state}.", "volume": level, "muted": muted}


# --------------------------------------------------------------------- power --

@registry.register(
    "lock_workstation",
    "Lock the Windows session immediately.",
    group="system",
    examples=["Lock the machine"],
)
def lock_workstation() -> dict:
    ok = bool(ctypes.windll.user32.LockWorkStation())
    return {
        "ok": ok,
        "summary": "Workstation locked." if ok else "Windows refused the lock request.",
    }


@registry.register(
    "power_action",
    "Sleep, restart, shut down or sign out of the machine. Destructive — only call this "
    "when the user has clearly asked for it.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["sleep", "restart", "shutdown", "sign_out"]},
            "delay_seconds": {"type": "integer", "minimum": 0, "maximum": 3600, "default": 0},
        },
        "required": ["action"],
    },
    confirm=True,
    group="system",
)
def power_action(action: str, delay_seconds: int = 0) -> dict:
    action = (action or "").lower()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if action == "sleep":
            subprocess.run(
                ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                check=False,
                creationflags=flags,
            )
            return {"ok": True, "summary": "Going to sleep."}
        if action == "restart":
            subprocess.run(["shutdown", "/r", "/t", str(delay_seconds)], check=False, creationflags=flags)
            return {"ok": True, "summary": f"Restart scheduled in {delay_seconds} seconds."}
        if action == "shutdown":
            subprocess.run(["shutdown", "/s", "/t", str(delay_seconds)], check=False, creationflags=flags)
            return {"ok": True, "summary": f"Shutdown scheduled in {delay_seconds} seconds."}
        if action == "sign_out":
            subprocess.run(["shutdown", "/l"], check=False, creationflags=flags)
            return {"ok": True, "summary": "Signing out."}
    except Exception as exc:
        return {"ok": False, "summary": f"The power request failed: {exc}"}
    return {"ok": False, "summary": f"'{action}' is not a power action."}


@registry.register(
    "list_processes",
    "List the heaviest running processes by CPU or memory use.",
    {
        "type": "object",
        "properties": {
            "sort_by": {"type": "string", "enum": ["cpu", "memory"], "default": "memory"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 6},
        },
    },
    group="system",
    examples=["What is eating my memory?"],
)
def list_processes(sort_by: str = "memory", limit: int = 6) -> dict:
    rows: dict[str, dict] = {}
    for proc in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            info = proc.info
            name = info["name"] or "unknown"
            entry = rows.setdefault(name, {"name": name, "memory_mb": 0.0, "cpu": 0.0, "count": 0})
            entry["memory_mb"] += (info["memory_info"].rss if info["memory_info"] else 0) / 1024**2
            entry["cpu"] += info["cpu_percent"] or 0.0
            entry["count"] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    key = "cpu" if sort_by == "cpu" else "memory_mb"
    top = sorted(rows.values(), key=lambda r: r[key], reverse=True)[: max(1, min(20, limit))]
    for row in top:
        row["memory_mb"] = round(row["memory_mb"], 1)
        row["cpu"] = round(row["cpu"], 1)

    spoken = ", ".join(
        f"{r['name']} at {r['memory_mb']:.0f} megabytes" if sort_by != "cpu" else f"{r['name']} at {r['cpu']:.0f} percent"
        for r in top[:4]
    )
    return {"ok": True, "summary": f"Heaviest processes by {sort_by}: {spoken}.", "processes": top}


@registry.register(
    "terminate_process",
    "Force-close every process matching a name, for example 'chrome'. Destructive.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Process or executable name."}},
        "required": ["name"],
    },
    confirm=True,
    group="system",
)
def terminate_process(name: str) -> dict:
    target = (name or "").strip().lower().removesuffix(".exe")
    if not target:
        return {"ok": False, "summary": "No process name was given."}

    killed = 0
    for proc in psutil.process_iter(["name"]):
        try:
            pname = (proc.info["name"] or "").lower()
            if pname.removesuffix(".exe") == target:
                proc.kill()
                killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if killed:
        return {"ok": True, "summary": f"Terminated {killed} {name} process{'es' if killed > 1 else ''}.", "killed": killed}
    return {"ok": False, "summary": f"Nothing named {name} is running."}


@registry.register(
    "network_status",
    "Report the network interface in use, the local address and round-trip latency to the internet.",
    group="system",
)
def network_status() -> dict:
    local_ip = "unavailable"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.settimeout(1.0)
            probe.connect(("1.1.1.1", 53))
            local_ip = probe.getsockname()[0]
    except OSError:
        pass

    latency_ms = None
    started = time.perf_counter()
    try:
        with socket.create_connection(("1.1.1.1", 53), timeout=2.0):
            latency_ms = round((time.perf_counter() - started) * 1000)
    except OSError:
        pass

    if latency_ms is None:
        return {"ok": False, "summary": "No route to the internet.", "local_ip": local_ip, "online": False}
    return {
        "ok": True,
        "summary": f"Online at {local_ip}, {latency_ms} milliseconds to the wider network.",
        "local_ip": local_ip,
        "latency_ms": latency_ms,
        "online": True,
    }
