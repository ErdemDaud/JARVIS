"""Screen capture, clipboard, keyboard and media transport control."""

from __future__ import annotations

import base64
import ctypes
import datetime as dt
from io import BytesIO

from ..settings import CAPTURES_DIR
from .registry import registry

_KEYEVENTF_KEYUP = 0x0002
_MEDIA_KEYS = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
}


def _tap(vk_code: int) -> None:
    ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
    ctypes.windll.user32.keybd_event(vk_code, 0, _KEYEVENTF_KEYUP, 0)


def grab_screen(quality: int = 70, max_width: int = 1600) -> tuple[bytes, str, bool]:
    """Capture every monitor and return (jpeg_bytes, saved_path, has_content).

    ``has_content`` is False when the frame comes back completely black, which is
    what Windows returns while the display is asleep or the session is locked —
    worth reporting rather than handing a black rectangle to a vision model.
    """
    import numpy as np
    from PIL import ImageGrab

    image = ImageGrab.grab(all_screens=True).convert("RGB")
    has_content = float(np.asarray(image).mean()) > 1.0
    if image.width > max_width:
        ratio = max_width / image.width
        image = image.resize((max_width, int(image.height * ratio)))

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = CAPTURES_DIR / f"screen-{stamp}.jpg"
    image.save(path, format="JPEG", quality=quality)

    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue(), str(path), has_content


@registry.register(
    "capture_screen",
    "Take a screenshot. Set analyse=true (with an optional question) to actually look at "
    "the screen and describe what is on it.",
    {
        "type": "object",
        "properties": {
            "analyse": {
                "type": "boolean",
                "default": False,
                "description": "Send the capture to a vision model and describe it.",
            },
            "question": {
                "type": "string",
                "description": "What to look for, e.g. 'what error is showing?'",
            },
        },
    },
    group="desktop",
    examples=["Take a screenshot", "Look at my screen and tell me what's wrong"],
)
async def capture_screen(analyse: bool = False, question: str = "") -> dict:
    try:
        jpeg, path, has_content = grab_screen()
    except Exception as exc:
        return {"ok": False, "summary": f"The screen capture failed: {exc}"}

    if not has_content:
        return {
            "ok": False,
            "summary": "The capture came back blank — the display is asleep or the session is locked.",
            "path": path,
        }

    encoded = base64.b64encode(jpeg).decode("ascii")
    result = {
        "ok": True,
        "summary": "Screen captured.",
        "path": path,
        "image_base64": encoded,
    }

    if analyse:
        from ..llm.vision import describe_image

        prompt = question.strip() or "Describe what is on this screen, concisely."
        vision = await describe_image(encoded, prompt)
        result["summary"] = vision["summary"]
        result["ok"] = vision["ok"]
        result["analysis"] = vision.get("text", "")
    return result


@registry.register(
    "clipboard",
    "Read the Windows clipboard, or replace its contents.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "write"], "default": "read"},
            "text": {"type": "string", "description": "Required when action is 'write'."},
        },
    },
    group="desktop",
    examples=["What's on my clipboard?"],
)
def clipboard(action: str = "read", text: str = "") -> dict:
    import pyperclip

    try:
        if action == "write":
            if not text:
                return {"ok": False, "summary": "Nothing was supplied to copy."}
            pyperclip.copy(text)
            return {"ok": True, "summary": "Copied to the clipboard.", "text": text}
        content = pyperclip.paste() or ""
    except Exception as exc:
        return {"ok": False, "summary": f"The clipboard is unavailable: {exc}"}

    if not content.strip():
        return {"ok": True, "summary": "The clipboard is empty.", "text": ""}
    preview = content if len(content) <= 1200 else content[:1200] + "…"
    return {"ok": True, "summary": f"The clipboard holds: {preview}", "text": content}


@registry.register(
    "type_text",
    "Type text into whatever window currently has focus, as if from the keyboard.",
    {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "press_enter": {"type": "boolean", "default": False},
        },
        "required": ["text"],
    },
    group="desktop",
)
def type_text(text: str, press_enter: bool = False) -> dict:
    if not text:
        return {"ok": False, "summary": "There was nothing to type."}
    try:
        import pyautogui

        pyautogui.write(text, interval=0.01)
        if press_enter:
            pyautogui.press("enter")
    except Exception as exc:
        return {"ok": False, "summary": f"The keystrokes did not go through: {exc}"}
    return {"ok": True, "summary": f"Typed {len(text)} characters."}


@registry.register(
    "press_keys",
    "Send a keyboard shortcut to the focused window, e.g. ['ctrl','s'] or ['alt','tab'].",
    {
        "type": "object",
        "properties": {
            "keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Keys pressed together, in order.",
            }
        },
        "required": ["keys"],
    },
    group="desktop",
)
def press_keys(keys: list[str]) -> dict:
    if not keys:
        return {"ok": False, "summary": "No keys were given."}
    try:
        import pyautogui

        pyautogui.hotkey(*[str(k).lower() for k in keys])
    except Exception as exc:
        return {"ok": False, "summary": f"The shortcut failed: {exc}"}
    return {"ok": True, "summary": f"Sent {' + '.join(keys)}."}


@registry.register(
    "media_control",
    "Control whatever is playing audio or video: play/pause, next or previous track.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop"]}
        },
        "required": ["action"],
    },
    group="desktop",
    examples=["Skip this track", "Pause the music"],
)
def media_control(action: str) -> dict:
    key = _MEDIA_KEYS.get((action or "").lower())
    if key is None:
        return {"ok": False, "summary": f"'{action}' is not a transport control."}
    _tap(key)
    spoken = {
        "play_pause": "Toggled playback.",
        "next": "Skipping ahead.",
        "previous": "Going back a track.",
        "stop": "Playback stopped.",
    }[action]
    return {"ok": True, "summary": spoken}
