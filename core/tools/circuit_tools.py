"""Turning a described circuit into an actual drawing.

No language model draws a picture. What a good one does is write the source of a
drawing, so this takes schemdraw statements from the model and renders them.

The snippet is model-written code, which is executed — so it is screened first
and then run in a separate short-lived process. The screening is a whitelist,
not a blacklist: the snippet may only build up the drawing that is handed to it,
and anything that reaches for an import, a dunder or the filesystem is refused
before a process is ever started.
"""

from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
import time
import uuid

from ..bus import bus
from ..settings import DATA_DIR
from .registry import registry

CIRCUITS_DIR = DATA_DIR / "circuits"
TIMEOUT_SECONDS = 20

# The only names the snippet may touch. `d` is the drawing, `elm` the element
# library; the rest are what element arguments legitimately need.
ALLOWED_NAMES = {"d", "elm", "range", "len", "enumerate", "zip", "str", "int", "float", "True", "False", "None"}

BANNED_SUBSTRINGS = ("__", "eval", "exec", "compile", "open", "import", "globals", "locals", "getattr", "setattr")

RUNNER = '''
import sys, json
import schemdraw
import schemdraw.elements as elm

code = sys.stdin.read()
try:
    with schemdraw.Drawing(show=False) as d:
        exec(compile(code, "<circuit>", "exec"), {"d": d, "elm": elm, "__builtins__": {
            "range": range, "len": len, "enumerate": enumerate, "zip": zip,
            "str": str, "int": int, "float": float,
        }})
    svg = d.get_imagedata("svg").decode("utf-8")
    print(json.dumps({"ok": True, "svg": svg}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
'''


# The names models reach for that schemdraw does not use. Spelling distance
# cannot find these — "Voltage" is nowhere near "SourceV" as a string, but it is
# exactly what was meant.
ALIASES = {
    "Voltage": "SourceV",
    "VoltageSource": "SourceV",
    "DCSource": "SourceV",
    "DCVoltage": "SourceV",
    "Vsource": "SourceV",
    "Current": "SourceI",
    "CurrentSource": "SourceI",
    "Transistor": "BjtNpn",
    "NPN": "BjtNpn",
    "PNP": "BjtPnp",
    "MOSFET": "Nmos",
    "Cap": "Capacitor",
    "Res": "Resistor",
    "GND": "Ground",
    "Gnd": "Ground",
    "Earth": "Ground",
    "Wire": "Line",
    "Node": "Dot",
    "Junction": "Dot",
    "Amp": "Opamp",
    "OpAmp": "Opamp",
    "Coil": "Inductor",
    "Pot": "Potentiometer",
}


def _known_elements() -> set[str]:
    import schemdraw.elements as elm

    return {n for n in dir(elm) if n[:1].isupper() and not n.startswith("_")}


def _check_elements(tree: ast.AST) -> str:
    """Catch a made-up element name and point at the real one.

    schemdraw's own error is 'module has no attribute Voltage', which tells a
    model nothing it can act on. Suggesting SourceV lets it fix its own code on
    the next attempt instead of giving up, which is what it did before this.
    """
    try:
        known = _known_elements()
    except Exception:
        return ""

    import difflib

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if not (isinstance(node.value, ast.Name) and node.value.id == "elm"):
            continue
        if node.attr in known:
            continue
        alias = ALIASES.get(node.attr)
        if alias and alias in known:
            return f"there is no element called '{node.attr}' — use elm.{alias} instead."

        close = difflib.get_close_matches(node.attr, sorted(known), n=3, cutoff=0.5)
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        return f"there is no element called '{node.attr}'.{hint}"
    return ""


def _is_blank(svg: str) -> bool:
    if "inf" in svg[:220]:          # viewBox="inf inf 5 5" — nothing was placed
        return True
    return not any(tag in svg for tag in ("<path", "<circle", "<text", "<polygon", "<line", "<rect"))


def _screen(code: str) -> str:
    """Return a refusal reason, or an empty string if the snippet is acceptable."""
    lowered = code.lower()
    for bad in BANNED_SUBSTRINGS:
        if bad in lowered:
            return f"the drawing code may not use '{bad}'"

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"the drawing code does not parse: {exc.msg} on line {exc.lineno}"

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return "the drawing code may not import anything; d and elm are already there"
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return "the drawing code may only build the drawing, not define functions or classes"
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return "the drawing code may not touch private attributes"
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in ALLOWED_NAMES:
                return f"'{node.id}' is not available to the drawing code; use d and elm"

    return _check_elements(tree)


def _render(code: str) -> dict:
    """Run the snippet in its own process so a bad loop cannot wedge the assistant."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", RUNNER],
            input=code,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the drawing did not finish in {TIMEOUT_SECONDS} seconds"}

    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "the renderer failed").strip()[:300]}

    import json

    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {"ok": False, "error": (proc.stdout or "the renderer returned nothing").strip()[:300]}


@registry.register(
    "draw_circuit",
    "Draw a real schematic from schemdraw statements. Use this whenever the user asks "
    "for a circuit to be drawn, designed or turned into a diagram.\n\n"
    "Write only statements that add to the drawing 'd' using elements from 'elm'. Do not "
    "import anything and do not define functions — 'd' and 'elm' already exist.\n\n"
    "Each element starts where the last one ended, and .up() .down() .left() .right() set "
    "its direction. That is how the shape of the circuit is controlled: elements chained "
    "in the same direction are in SERIES, and a branch is made by going a different way. "
    "Use d.push() to remember a junction and d.pop() to come back to it.\n\n"
    "Series — battery, resistor and LED in one loop:\n"
    "d += elm.Battery().up().label('9V')\n"
    "d += elm.Resistor().right().label('330')\n"
    "d += elm.LED().down().label('LED1')\n"
    "d += elm.Line().left()\n\n"
    "A branch — voltage divider, where the lower resistor goes DOWN from the tap:\n"
    "d += elm.SourceV().up().label('5V')\n"
    "d += elm.Resistor().right().label('10k')\n"
    "d += elm.Dot().label('Vout')\n"
    "d.push()\n"
    "d += elm.Resistor().down().label('4.7k')\n"
    "d += elm.Ground()\n"
    "d.pop()\n\n"
    "Useful elements: Resistor, Capacitor, Inductor, Diode, LED, Battery, Ground, Dot, "
    "Switch, Opamp, BjtNpn, Nmos, Transformer, Line, SourceV, SourceI, Fuse, "
    "Potentiometer, Crystal. Label with .label('text').",
    {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "schemdraw statements, one per line."},
            "title": {"type": "string", "description": "A short name for the circuit."},
        },
        "required": ["code"],
    },
    group="engineering",
    examples=[
        "Draw an LED with a series resistor off a 9 volt battery",
        "Turn that plan into a schematic",
        "Draw a low pass filter",
    ],
)
async def draw_circuit(code: str, title: str = "") -> dict:
    code = (code or "").strip()
    if not code:
        return {"ok": False, "summary": "No drawing code was given."}

    refusal = _screen(code)
    if refusal:
        return {"ok": False, "summary": f"I did not run that: {refusal}."}

    result = await asyncio.to_thread(_render, code)
    if not result.get("ok"):
        # The error goes back to the model so it can correct its own source.
        return {"ok": False, "summary": f"The schematic did not render — {result['error']}"}

    if _is_blank(result["svg"]):
        # schemdraw happily produces a 5pt canvas with an infinite viewBox when
        # nothing was actually added. Reporting that as a success would leave
        # the user looking at an empty window and the model none the wiser.
        return {
            "ok": False,
            "summary": "The drawing came out empty — no elements were added to it. "
                       "Write statements of the form d += elm.Something()... and try again.",
        }

    name = (title or "circuit").strip()
    svg = result["svg"]
    path = ""
    try:
        CIRCUITS_DIR.mkdir(parents=True, exist_ok=True)
        target = CIRCUITS_DIR / f"{uuid.uuid4().hex[:10]}.svg"
        target.write_text(svg, encoding="utf-8")
        path = str(target)
    except OSError as exc:
        print(f"[circuits] could not save the drawing: {exc}")

    bus.emit("circuit.drawn", title=name, svg=svg, path=path, at=time.time())
    return {
        "ok": True,
        "summary": f"Drawn: {name}. It is on screen now.",
        "title": name,
        "path": path,
        # The SVG itself is deliberately not returned to the model — it is
        # thousands of tokens of coordinates and tells it nothing it did not
        # already know from the code it wrote.
    }
