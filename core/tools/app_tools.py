"""Launching, closing and focusing applications.

Rather than shipping a hand-written table of app names, JARVIS indexes the real
Start Menu shortcuts on the machine, so anything the user can launch from the
Start button is launchable by voice. The index is rebuilt when the shortcut
folders change on disk.
"""

from __future__ import annotations

import ctypes
import difflib
import os
import re
import subprocess
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path

import psutil

from .registry import registry

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Shell targets that have no Start Menu shortcut, plus a few site shortcuts.
BUILTIN_TARGETS: dict[str, str] = {
    "calculator": "calc.exe",
    "notepad": "notepad.exe",
    "paint": "mspaint.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "control panel": "control.exe",
    "settings": "ms-settings:",
    "registry editor": "regedit.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "windows terminal": "wt.exe",
    "device manager": "devmgmt.msc",
    "snipping tool": "ms-screenclip:",
    "character map": "charmap.exe",
    "disk cleanup": "cleanmgr.exe",
}

WEB_TARGETS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "chatgpt": "https://chat.openai.com",
    "claude": "https://claude.ai",
    "wikipedia": "https://www.wikipedia.org",
    "stack overflow": "https://stackoverflow.com",
    "reddit": "https://www.reddit.com",
    "x": "https://x.com",
    "twitch": "https://www.twitch.tv",
    "netflix": "https://www.netflix.com",
    "linkedin": "https://www.linkedin.com",
}

_START_MENU_ROOTS = [
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
    Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
]

_index: dict[str, Path] = {}
_store_index: dict[str, str] = {}
_index_built_at = 0.0
_INDEX_TTL_SECONDS = 900


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()


def _build_store_index() -> dict[str, str]:
    """Microsoft Store apps, which have no Start Menu shortcut to find.

    They live in the shell's AppsFolder and are launched by AUMID — Spotify,
    Calculator and Terminal all arrive this way on a current Windows install.
    """
    try:
        import comtypes.client

        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        shell = comtypes.client.CreateObject("Shell.Application")
        items = shell.NameSpace("shell:AppsFolder").Items()
        found: dict[str, str] = {}
        for item in items:
            key = _normalise(item.Name)
            if key and "!" in item.Path:  # an AUMID, not a plain executable
                found.setdefault(key, item.Path)
        return found
    except Exception as exc:
        print(f"[apps] could not read the Store app list: {exc}")
        return {}


def _build_index() -> dict[str, Path]:
    global _index, _store_index, _index_built_at
    found: dict[str, Path] = {}
    for root in _START_MENU_ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.suffix.lower() in (".lnk", ".url") and path.is_file():
                key = _normalise(path.stem)
                # Prefer the shallowest shortcut when names collide.
                if key and (key not in found or len(path.parts) < len(found[key].parts)):
                    found[key] = path
    _index = found
    _store_index = _build_store_index()
    _index_built_at = time.time()
    return found


def _get_index() -> dict[str, Path]:
    if not _index or time.time() - _index_built_at > _INDEX_TTL_SECONDS:
        return _build_index()
    return _index


def _resolve(name: str) -> tuple[str, str | Path] | None:
    """Map a spoken app name to ('shell'|'web'|'shortcut', target)."""
    query = _normalise(name)
    if not query:
        return None

    if query in BUILTIN_TARGETS:
        return "shell", BUILTIN_TARGETS[query]
    if query in WEB_TARGETS:
        return "web", WEB_TARGETS[query]

    index = _get_index()
    if query in index:
        return "shortcut", index[query]
    if query in _store_index:
        return "store", _store_index[query]

    # Prefix, then containment, then fuzzy — in that order of confidence.
    for source, kind in ((index, "shortcut"), (_store_index, "store")):
        for key in sorted(source, key=len):
            if key.startswith(query):
                return kind, source[key]
    for source, kind in ((index, "shortcut"), (_store_index, "store")):
        for key in sorted(source, key=len):
            if query in key:
                return kind, source[key]

    for table, kind in ((BUILTIN_TARGETS, "shell"), (WEB_TARGETS, "web")):
        if query in table:
            return kind, table[query]
        for key in table:
            if query in key or key in query:
                return kind, table[key]

    close = difflib.get_close_matches(query, list(index), n=1, cutoff=0.72)
    if close:
        return "shortcut", index[close[0]]
    close = difflib.get_close_matches(query, list(_store_index), n=1, cutoff=0.72)
    if close:
        return "store", _store_index[close[0]]
    return None


@registry.register(
    "open_app",
    "Launch an installed application or a well-known website by name. Works with anything "
    "in the Start Menu, e.g. 'Spotify', 'Visual Studio Code', 'Steam', 'calculator', 'YouTube'.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Application or site name."}},
        "required": ["name"],
    },
    group="apps",
    examples=["Open Spotify", "Launch VS Code"],
)
def open_app(name: str) -> dict:
    target = _resolve(name)
    if target is None:
        return {
            "ok": False,
            "summary": f"I could not find anything called {name} on this machine.",
        }

    kind, value = target
    try:
        if kind == "web":
            webbrowser.open(str(value))
            return {"ok": True, "summary": f"Opening {name} in the browser.", "target": str(value)}
        if kind == "store":
            subprocess.Popen(
                ["explorer.exe", "shell:appsFolder\\" + str(value)], creationflags=_CREATE_NO_WINDOW
            )
            return {"ok": True, "summary": f"{name.title()} is up.", "target": str(value)}
        if kind == "shell":
            if str(value).endswith(":"):
                os.startfile(str(value))
            else:
                subprocess.Popen([str(value)], creationflags=_CREATE_NO_WINDOW)
            return {"ok": True, "summary": f"{name.title()} is up.", "target": str(value)}
        os.startfile(str(value))
        return {"ok": True, "summary": f"{Path(value).stem} is up.", "target": str(value)}
    except Exception as exc:
        return {"ok": False, "summary": f"{name} would not start: {exc}"}


@registry.register(
    "open_url",
    "Open a specific web address in the default browser.",
    {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "Full URL including scheme."}},
        "required": ["url"],
    },
    group="apps",
)
def open_url(url: str) -> dict:
    url = (url or "").strip()
    if not url:
        return {"ok": False, "summary": "No address was given."}
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return {"ok": True, "summary": f"Opening {url}.", "url": url}


@registry.register(
    "close_app",
    "Close a running application by name, for example 'chrome' or 'spotify'.",
    {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
    group="apps",
    examples=["Close Chrome"],
)
def close_app(name: str) -> dict:
    query = _normalise(name).replace(" ", "")
    if not query:
        return {"ok": False, "summary": "No application name was given."}

    closed = 0
    for proc in psutil.process_iter(["name"]):
        try:
            pname = _normalise(proc.info["name"] or "").replace(" ", "").removesuffix("exe")
            if pname and (pname == query or query in pname or pname in query):
                proc.terminate()
                closed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if closed:
        return {"ok": True, "summary": f"{name.title()} closed.", "closed": closed}
    return {"ok": False, "summary": f"{name} does not appear to be running."}


# ------------------------------------------------------------------ windows --

_user32 = ctypes.windll.user32
_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _visible_windows() -> list[tuple[int, str]]:
    windows: list[tuple[int, str]] = []

    def callback(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if title and title not in ("Program Manager", "Windows Input Experience"):
            windows.append((hwnd, title))
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    return windows


@registry.register(
    "list_windows",
    "List the titles of the windows currently open on the desktop.",
    group="apps",
)
def list_windows() -> dict:
    titles = [title for _, title in _visible_windows()]
    if not titles:
        return {"ok": True, "summary": "No ordinary windows are open.", "windows": []}
    preview = ", ".join(titles[:6])
    return {"ok": True, "summary": f"{len(titles)} windows open: {preview}.", "windows": titles}


@registry.register(
    "focus_window",
    "Bring an already-open window to the front by (partial) title.",
    {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
    },
    group="apps",
    examples=["Bring Spotify to the front"],
)
def focus_window(title: str) -> dict:
    query = _normalise(title)
    if not query:
        return {"ok": False, "summary": "No window title was given."}

    candidates = _visible_windows()
    match = next((w for w in candidates if query in _normalise(w[1])), None)
    if match is None:
        names = [_normalise(t) for _, t in candidates]
        close = difflib.get_close_matches(query, names, n=1, cutoff=0.6)
        if close:
            match = candidates[names.index(close[0])]
    if match is None:
        return {"ok": False, "summary": f"No open window matches {title}."}

    hwnd, window_title = match
    _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _user32.SetForegroundWindow(hwnd)
    return {"ok": True, "summary": f"{window_title} is in front.", "window": window_title}


@registry.register(
    "list_installed_apps",
    "Search the machine's Start Menu index for installed applications matching a term.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Leave empty to sample what is installed."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 40, "default": 12},
        },
    },
    group="apps",
)
def list_installed_apps(query: str = "", limit: int = 12) -> dict:
    index = _get_index()
    needle = _normalise(query)
    names = sorted(set(index) | set(_store_index))
    if needle:
        names = [n for n in names if needle in n]
    picked = [n.title() for n in names[: max(1, min(40, limit))]]
    if not picked:
        return {"ok": False, "summary": f"Nothing installed matches '{query}'.", "apps": []}
    return {
        "ok": True,
        "summary": f"{len(names)} matches, including {', '.join(picked[:6])}.",
        "apps": picked,
    }
