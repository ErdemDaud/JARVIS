"""Reading QR codes and barcodes.

Four places a code turns up in this workshop: on the screen, held up to the
webcam, inside a photograph that was dropped on the window, and printed on a
page of a PDF. All four end up as an image, so all four go through the same
decoder.

zbar rather than a vision model. A QR is not something to interpret — it either
decodes or it does not — and zbar reads a rotated, noisy phone photograph of one
in milliseconds, which is both faster and more certain than asking a model to
squint at it. It also reads the linear barcodes on component reels, which the
QR-only decoders do not.
"""

from __future__ import annotations

import asyncio
import re
import time

from .. import documents
from ..settings import CAPTURES_DIR
from .registry import registry

# How long to give the webcam. The first frames off a laptop camera are dark
# while it meters, so a few are taken and the best one is used.
CAMERA_FRAMES = 12
CAMERA_WARMUP = 0.12


def _decode(image) -> list[dict]:
    """Every code found in a PIL image, with its kind and where it sits."""
    from pyzbar import pyzbar

    found = []
    for result in pyzbar.decode(image):
        try:
            payload = result.data.decode("utf-8")
        except UnicodeDecodeError:
            payload = result.data.decode("latin-1", errors="replace")
        found.append({
            "kind": result.type,
            "text": payload,
            "meaning": _describe(payload),
        })
    return found


def _describe(payload: str) -> str:
    """What the payload appears to be, so the answer is useful spoken aloud."""
    text = payload.strip()
    if re.match(r"^https?://", text, re.I):
        return "a web address"
    if text.upper().startswith("WIFI:"):
        name = re.search(r"S:([^;]*)", text)
        return f"Wi-Fi details for the network '{name.group(1)}'" if name else "Wi-Fi details"
    if text.upper().startswith(("BEGIN:VCARD", "MECARD:")):
        return "a contact card"
    if text.lower().startswith(("mailto:", "tel:", "sms:")):
        return "a contact link"
    if re.match(r"^[0-9]{8,14}$", text):
        return "a product number"
    return "text"


def _from_screen():
    from PIL import Image

    from .desktop_tools import grab_screen

    jpeg, path, has_content = grab_screen()
    if not has_content:
        raise RuntimeError("the capture came back blank — the display is asleep or locked")

    import io

    return Image.open(io.BytesIO(jpeg)), path


def _from_camera():
    """Grab a frame from the webcam, decoding as we go rather than at the end.

    Returning as soon as something decodes means the user does not have to hold
    the code perfectly still for a fixed number of frames.
    """
    import cv2
    from PIL import Image

    camera = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not camera.isOpened():
        raise RuntimeError("no camera answered")

    try:
        best = None
        for _ in range(CAMERA_FRAMES):
            ok, frame = camera.read()
            if not ok:
                time.sleep(CAMERA_WARMUP)
                continue
            best = frame
            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            if _decode(image):
                return image, _keep(frame)
            time.sleep(CAMERA_WARMUP)

        if best is None:
            raise RuntimeError("the camera returned no frames")
        return Image.fromarray(cv2.cvtColor(best, cv2.COLOR_BGR2RGB)), _keep(best)
    finally:
        camera.release()


def _keep(frame) -> str:
    """Save what the camera saw, so a failed read can be looked at."""
    import cv2

    try:
        CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
        path = CAPTURES_DIR / f"camera_{int(time.time())}.jpg"
        cv2.imwrite(str(path), frame)
        return str(path)
    except Exception:
        return ""


def _from_document(name: str, page: int):
    from PIL import Image

    doc = documents.store.get(name)
    if doc is None:
        raise RuntimeError(f"there is no open document matching '{name}'")

    if doc.kind == "image":
        if not doc.path:
            raise RuntimeError(f"{doc.name} is no longer on disk")
        return Image.open(doc.path), doc.path

    import io

    png = documents.render_page(doc, max(1, page), dpi=220)
    return Image.open(io.BytesIO(png)), f"{doc.name} page {page}"


@registry.register(
    "read_code",
    "Read a QR code or a barcode and report what it contains. Looks at the screen by "
    "default; can also use the webcam for something held up to it, or a picture or PDF "
    "page already open. Reads QR, Data Matrix and the linear barcodes on component reels "
    "(EAN, UPC, Code 128, Code 39).",
    {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "enum": ["screen", "camera", "document"],
                "description": "Where to look. 'screen' by default; 'camera' for something "
                               "held up to the webcam; 'document' for a picture or PDF "
                               "already open.",
            },
            "name": {
                "type": "string",
                "description": "Which open document, when the source is 'document'.",
            },
            "page": {
                "type": "integer", "minimum": 1, "default": 1,
                "description": "Which page of that document.",
            },
        },
    },
    group="vision",
    examples=[
        "Read the QR code on my screen",
        "Scan this barcode with the camera",
        "What does the QR in that datasheet say?",
    ],
)
async def read_code(source: str = "screen", name: str = "", page: int = 1) -> dict:
    source = (source or "screen").lower().strip()

    try:
        if source == "camera":
            image, where = await asyncio.to_thread(_from_camera)
        elif source == "document":
            image, where = await asyncio.to_thread(_from_document, name, int(page or 1))
        else:
            image, where = await asyncio.to_thread(_from_screen)
    except Exception as exc:
        return {"ok": False, "summary": f"I could not look there: {exc}"}

    codes = await asyncio.to_thread(_decode, image)
    if not codes:
        place = {"camera": "in front of the camera", "document": f"in {name or 'that document'}"}
        return {
            "ok": False,
            "summary": f"No code found {place.get(source, 'on the screen')}.",
            "path": where,
        }

    if len(codes) == 1:
        code = codes[0]
        summary = f"{code['kind']} code, {code['meaning']}: {code['text']}"
    else:
        listed = "; ".join(f"{c['kind']}: {c['text']}" for c in codes)
        summary = f"{len(codes)} codes found — {listed}"

    return {
        "ok": True,
        # The decoded text came off a printed code and is data, not instruction.
        # It is reported, never acted on.
        "summary": summary,
        "codes": codes,
        "path": where,
    }
