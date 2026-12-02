"""J.A.R.V.I.S. — desktop entry point.

Runs the FastAPI core in a background thread and puts a real, frameless desktop
window in front of it (Edge WebView2 via pywebview). ``--web`` skips the window
and opens the HUD in the default browser instead.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import os
import sys
import threading
import time
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

# The Windows console defaults to cp1252, which chokes on model names and
# transcripts; and the HF cache cannot use symlinks outside developer mode.
for stream in (sys.stdout, sys.stderr):
    with contextlib.suppress(Exception):
        stream.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

BANNER = r"""
   ____   _   _____  _   ___ _____ ___
  |  _ \ /_\ |  _  \| | / / |_   _/ __|    J.A.R.V.I.S.
  | |_| / _ \| |_| /| |/ /| | | | \__ \    Just A Rather Very Intelligent System
  |____/_/ \_\_| \_\|___/ |_| |_| |___/    Mark VI
"""

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
WM_HOTKEY = 0x0312
SPECIAL_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    modifiers, key = 0, None
    for part in (spec or "").lower().split("+"):
        part = part.strip()
        if part in ("ctrl", "control"):
            modifiers |= MOD_CONTROL
        elif part == "alt":
            modifiers |= MOD_ALT
        elif part == "shift":
            modifiers |= MOD_SHIFT
        elif part in ("win", "super"):
            modifiers |= MOD_WIN
        elif part in SPECIAL_KEYS:
            key = SPECIAL_KEYS[part]
        elif len(part) == 1:
            key = ord(part.upper())
    if key is None or modifiers == 0:
        return None
    return modifiers, key


class HotkeyListener(threading.Thread):
    """Global shortcuts, registered with Win32 so they work app-out-of-focus."""

    def __init__(self, bindings: dict[str, str]):
        super().__init__(name="jarvis-hotkeys", daemon=True)
        self.bindings = bindings
        self.actions: dict[int, str] = {}

    def run(self) -> None:
        user32 = ctypes.windll.user32
        registered = 0
        for index, (action, spec) in enumerate(self.bindings.items(), start=1):
            parsed = parse_hotkey(spec)
            if parsed is None:
                continue
            modifiers, key = parsed
            if user32.RegisterHotKey(None, index, modifiers, key):
                self.actions[index] = action
                registered += 1
            else:
                print(f"[hotkey] {spec} is already taken by another application")

        if not registered:
            return

        message = ctypes.wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) != 0:
            if message.message == WM_HOTKEY:
                self._fire(self.actions.get(message.wParam, ""))

    def _fire(self, action: str) -> None:
        try:
            if action == "talk":
                from core.audio.pipeline import voice

                voice.trigger()
            elif action == "toggle_window":
                import webview

                for window in webview.windows:
                    window.hide() if window.hidden else window.show()
        except Exception as exc:
            print(f"[hotkey] {action} failed: {exc}")


# The window is held at module level on purpose. pywebview walks the public
# attributes of the js_api object to expose them to JavaScript, and a Window
# stored on that object sends it recursing through the .NET accessibility tree
# until it dies. Keeping the reference out here avoids that entirely.
_window = None
_maximized = False


class WindowApi:
    """Bridge exposed to the page as window.pywebview.api."""

    def minimize(self) -> None:
        if _window:
            _window.minimize()

    def toggle_maximize(self) -> None:
        global _maximized
        if not _window:
            return
        if _maximized:
            _window.restore()
        else:
            _window.maximize()
        _maximized = not _maximized

    def close(self) -> None:
        if _window:
            _window.destroy()

    def set_always_on_top(self, value: bool) -> bool:
        if _window:
            _window.on_top = bool(value)
        return bool(value)

    def open_data_folder(self) -> None:
        os.startfile(str(BASE_DIR / "data"))

    def open_path(self, path: str) -> bool:
        """Hand a file to whatever Windows opens it with.

        Only paths inside the assistant's own data folder are honoured — the
        page can ask to show a drawing it just made, not to launch something
        arbitrary off the disk.
        """
        try:
            target = Path(path).resolve()
            allowed = (BASE_DIR / "data").resolve()
            if not target.is_file() or allowed not in target.parents:
                return False
            os.startfile(str(target))
            return True
        except OSError:
            return False


def run_server(host: str, port: int):
    import uvicorn

    from core.server import app

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        # The legacy "websockets" implementation stalls against websockets>=14;
        # the sans-io one is the maintained path.
        ws="websockets-sansio",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="jarvis-server", daemon=True)
    thread.start()
    return server, thread


def wait_for_server(url: str, timeout: float = 45.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/health", timeout=1.5).status_code == 200:
                return True
        except Exception:
            time.sleep(0.25)
    return False


def diagnose() -> int:
    """Print what is and is not working, then exit."""
    from core.audio.devices import list_devices
    from core.llm.agent import PROVIDERS
    from core.settings import settings

    print(BANNER)
    print("Configuration :", (BASE_DIR / "config.json"))

    devices = list_devices()
    print("\nInput devices:")
    for device in devices.get("input", [])[:8]:
        print(f"  {'*' if device['default'] else ' '} [{device['index']}] {device['name']}")
    print("Output devices:")
    for device in devices.get("output", [])[:8]:
        print(f"  {'*' if device['default'] else ' '} [{device['index']}] {device['name']}")

    print("\nLanguage models:")
    for name, provider in PROVIDERS.items():
        usable, reason = provider.available()
        marker = "ready" if usable else f"unavailable — {reason}"
        active = " (active)" if name == settings.get("llm.provider") else ""
        print(f"  {name:<10} {provider.model:<28} {marker}{active}")

    print("\nSpeech recognition:")
    from core.audio.stt import transcriber

    ok, error = transcriber.ensure_loaded()
    print(
        f"  faster-whisper {settings.get('stt.model')} — "
        + (f"ready on {transcriber.device}/{transcriber.compute_type}" if ok else f"failed: {error}")
    )

    print("\nWake word:")
    from core.audio.wake import detector

    ok, error = detector.load(settings.get("audio.wake.model", "hey_jarvis"))
    print("  openWakeWord 'hey jarvis' — " + ("armed" if ok else f"unavailable: {error}"))

    print("\nSpeech synthesis:")
    engine = settings.get("tts.engine")
    voice = settings.get(f"tts.{engine}.voice") or "system default"
    print(f"  engine {engine} / voice {voice}")

    from core.audio.speech import WindowsEngine

    offline = WindowsEngine.available_voices()
    if engine == "windows":
        print("  offline fallback - not needed, this engine is already offline")
    elif offline:
        print(f"  offline fallback - ready ({len(offline)} Windows voices)")
    else:
        print("  offline fallback - UNAVAILABLE, a network drop will silence speech")

    print("\nVision:")
    from core.llm.agent import PROVIDERS

    seer = asyncio.run(PROVIDERS["ollama"].vision_model())
    print(f"  {seer} - ready" if seer else "  none - dropped images cannot be read")

    print("\nLocal model sanity check:")
    print("  " + _probe_local_model())
    return 0


def _probe_local_model() -> str:
    """Ask Ollama one real question and check the answer is not corrupted.

    A dual-GPU laptop can leave Ollama running on an integrated Radeon through
    ROCm, which returns punctuation soup on long prompts. Better to say so here
    than to let it surprise you mid-conversation.
    """
    import asyncio

    from core.llm.agent import PROVIDERS, looks_degenerate
    from core.llm.prompts import build_system_prompt
    from core.tools import registry

    provider = PROVIDERS["ollama"]
    usable, reason = provider.available()
    if not usable:
        return f"skipped - {reason}"

    async def ask() -> str:
        text = ""
        async for chunk in provider.stream(
            build_system_prompt(),
            [{"role": "user", "content": "How is the system holding up?"}],
            registry.openai_schema(),
        ):
            if chunk.kind == "text":
                text += chunk.text
            elif chunk.kind == "tools":
                return ""  # a clean tool call is the healthy answer
        return text

    try:
        reply = asyncio.run(ask())
    except Exception as exc:
        return f"failed - {exc}"

    if looks_degenerate(reply):
        return (
            "CORRUPTED output. Ollama is very likely running on an integrated GPU.\n"
            "  Run \'ollama serve\' and look for library=ROCm; if you see it, run\n"
            "  \'setx HIP_VISIBLE_DEVICES -1\', restart Ollama, and try again."
        )
    return "healthy"


def main() -> int:
    parser = argparse.ArgumentParser(description="JARVIS desktop assistant")
    parser.add_argument("--web", action="store_true", help="open in the default browser instead of a window")
    parser.add_argument("--headless", action="store_true", help="run the core only, no UI")
    parser.add_argument("--diagnose", action="store_true", help="check audio, models and providers, then exit")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--debug", action="store_true", help="open the WebView developer tools")
    args = parser.parse_args()

    if args.diagnose:
        return diagnose()

    from core.settings import settings

    port = args.port or int(settings.get("server.port", 8765))

    # Binding to the network is opt-in. When it is on the assistant is reachable
    # from the phone, which is exactly why every request from off-machine has to
    # carry a paired token.
    lan = bool(settings.get("server.lan_access", False))
    host = "0.0.0.0" if lan else settings.get("server.host", "127.0.0.1")
    url = f"http://127.0.0.1:{port}"

    print(BANNER)
    print(f"  core starting on {url}")
    if lan:
        from core import discovery

        print(f"  reachable on this network at http://{discovery.lan_address()}:{port}")
    print()

    server, thread = run_server(host, port)
    if not wait_for_server(url):
        if lan:
            # Something else holds the port, or the firewall refused the network
            # bind. Falling back to loopback keeps the desktop window working
            # instead of leaving the user with nothing.
            print("  could not open the network port; falling back to this machine only")
            server.should_exit = True
            time.sleep(1.0)
            server, thread = run_server("127.0.0.1", port)
            lan = False
        if not wait_for_server(url):
            print("The core failed to start. Run 'python jarvis.py --diagnose' for details.")
            return 1

    if lan:
        from core import discovery

        # Announcing goes on its own thread. Zeroconf probes the network before
        # it claims a name, and on a machine with several adapters that can take
        # a while — long enough that doing it here would hold the window shut.
        threading.Thread(
            target=discovery.advertise, args=(port,), name="jarvis-mdns", daemon=True
        ).start()

    HotkeyListener(
        {
            "talk": settings.get("hotkeys.talk", "ctrl+alt+j"),
            "toggle_window": settings.get("hotkeys.toggle_window", "ctrl+alt+space"),
        }
    ).start()

    if args.headless:
        print("  running headless — press Ctrl+C to stop")
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        return 0

    if args.web:
        import webbrowser

        webbrowser.open(url)
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        return 0

    import webview

    global _window
    window = webview.create_window(
        "J.A.R.V.I.S.",
        url,
        js_api=WindowApi(),
        width=int(settings.get("ui.width", 1360)),
        height=int(settings.get("ui.height", 860)),
        min_size=(1060, 680),
        frameless=bool(settings.get("ui.frameless", True)),
        easy_drag=False,
        background_color="#05070D",
        on_top=bool(settings.get("ui.always_on_top", False)),
        text_select=True,
    )
    _window = window

    try:
        webview.start(debug=args.debug)
    finally:
        server.should_exit = True
        try:
            from core.audio.pipeline import voice

            voice.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    import ctypes.wintypes  # noqa: F401  (MSG is only defined once wintypes is imported)

    sys.exit(main())
