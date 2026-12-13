"""FastAPI application: REST for control, WebSocket for the live HUD."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path

from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import conversations, discovery, documents, embeddings, security
from .audio import pipeline
from .audio.devices import list_devices
from .audio.speech import speech_service
from .audio.stt import MODEL_CHOICES, transcriber
from .bus import bus
from .llm import roster
from .llm.agent import PROVIDERS, agent, resolve_confirmation
from .settings import BASE_DIR, settings
from .tools import registry
from .tools import system_tools, time_tools
from .tools.assistant_tools import VOICE_PRESETS

UI_DIR = BASE_DIR / "ui"

app = FastAPI(title="JARVIS", docs_url=None, redoc_url=None)

# Endpoints a device may reach before it holds a token: the pairing exchange
# itself, and enough of a greeting for the phone to confirm it found the right
# machine. Everything else needs to prove who it is.
OPEN_PATHS = {"/api/pair", "/api/hello"}

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _client_is_local(request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in LOOPBACK


def _bearer(request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-jarvis-token", "").strip()


@app.middleware("http")
async def authenticate(request, call_next):
    """Loopback is trusted; the network is not.

    The desktop window talks to 127.0.0.1 and is unaffected by any of this. A
    request arriving from elsewhere carries a token issued by pairing, or it
    gets nothing — the tools behind this API type on the keyboard and can shut
    the machine down.
    """
    path = request.url.path
    if _client_is_local(request) or path in OPEN_PATHS:
        request.state.device = None
        return await call_next(request)

    # Everything else — the interface pages, the assets, /health — is for this
    # machine. The phone is a native app and never loads them, so there is no
    # reason for an unpaired device on the network to be told even whether the
    # assistant is currently listening.

    device = security.registry.resolve(_bearer(request))
    if device is None:
        return JSONResponse({"error": "not paired"}, status_code=401)

    request.state.device = device
    return await call_next(request)


# ----------------------------------------------------------------- schemas --
class TextRequest(BaseModel):
    text: str
    source: str = "text"


class SettingsPatch(BaseModel):
    patch: dict


class ConfirmRequest(BaseModel):
    id: str
    approved: bool


# ------------------------------------------------------------- turn driver --
async def handle_user_text(text: str, source: str = "voice", device=None) -> dict:
    """One complete exchange: think, speak, report."""
    text = (text or "").strip()
    if not text:
        return {"text": ""}

    bus.emit("user.message", text=text, source=source)

    if not agent.enabled:
        bus.emit("assistant.offline", text=text)
        pipeline.voice.set_state(pipeline.IDLE)
        return {"text": "", "offline": True}

    pipeline.voice.set_state(pipeline.THINKING)

    # Recorded before the model runs, so a turn that crashes still leaves a
    # trace — those are the ones worth finding later.
    await asyncio.to_thread(
        conversations.store.record,
        conversations.Turn(role="user", text=text, source=source),
    )

    spoke_anything = False
    started = time.perf_counter()
    problems: list[str] = []

    async def on_delta(fragment: str) -> None:
        bus.emit("assistant.delta", text=fragment)

    async def on_sentence(sentence: str) -> None:
        nonlocal spoke_anything
        spoke_anything = True
        pipeline.voice.set_state(pipeline.SPEAKING)
        await speech_service.say(sentence)

    async def on_tool(phase: str, data: dict) -> None:
        if phase == "started":
            pipeline.voice.set_state(pipeline.THINKING)
        elif phase == "finished" and not data.get("ok", True):
            # The failures are the point of keeping this: they say where the
            # assistant is weak, which counts of successes never do.
            problems.append(f"tool_failed:{data.get('tool', '?')}")

    async def on_abort() -> None:
        speech_service.interrupt()

    result = await agent.respond(
        text,
        on_delta=on_delta,
        on_sentence=on_sentence,
        on_tool=on_tool,
        on_abort=on_abort,
        blocked=security.blocked_tools(device.profile) if device else None,
    )
    bus.emit("assistant.message", **result)

    if result.get("degenerate"):
        problems.append("output_discarded")
    if result.get("error"):
        problems.append("model_error")

    from .llm.prompts import active_role

    await asyncio.to_thread(
        conversations.store.record,
        conversations.Turn(
            role="assistant",
            text=result.get("text", ""),
            source=source,
            model=result.get("model", ""),
            model_role=active_role(),
            provider=result.get("provider", ""),
            latency=round(time.perf_counter() - started, 3),
            tools=[t.get("tool") for t in result.get("tools", []) if t.get("tool")],
            ok=not problems,
            problems=problems,
        ),
    )

    if spoke_anything:
        await speech_service.wait_until_quiet(timeout=90.0)
    pipeline.voice.set_state(pipeline.IDLE)
    return result


async def announce(message: str) -> None:
    """Used by timers to interject."""
    bus.emit("assistant.message", text=message, provider="system", model="", tools=[])
    await speech_service.say(message)


def state_payload() -> dict:
    return {
        "settings": settings.as_dict(),
        "status": pipeline.voice.status(),
        "llm_enabled": agent.enabled,
        "telemetry": system_tools.cached_snapshot(),
        "tools": registry.catalogue(),
        "timers": time_tools.active_timers(),
        "documents": [d.summary() for d in documents.store.all()],
        # Asking for the current conversation would open one, so it is only
        # asked for when something is actually being recorded.
        "conversation": (
            conversations.store.summary(conversations.store.current_id())
            if conversations.store.recording() else None
        ),
        "recording": conversations.store.recording(),
        "model_label": roster.label_for(
            settings.get(f"llm.{settings.get('llm.provider', 'ollama')}.model", "")
        ),
        "choices": {
            "stt_models": MODEL_CHOICES,
            "voices": VOICE_PRESETS,
            "providers": list(PROVIDERS),
        },
    }


# --------------------------------------------------------------------- api --
# ------------------------------------------------------------- pairing ----
class PairRequest(BaseModel):
    code: str
    name: str = "Phone"


@app.get("/api/hello")
async def get_hello() -> dict:
    """Enough for a phone to confirm it found the right machine, and nothing more."""
    import socket

    return {
        "service": "jarvis",
        "version": 1,
        "host": socket.gethostname().split(".")[0],
        "assistant": settings.get("assistant.name", "JARVIS"),
        "pairing_open": security.registry.pending_code() is not None,
    }


@app.post("/api/pair")
async def post_pair(request: PairRequest) -> JSONResponse:
    """Trade the code shown on the desktop for a lasting token."""
    result = security.registry.redeem(request.code, request.name)
    if result is None:
        # One message for every failure: a wrong code, an expired one and an
        # already-used one look identical from outside on purpose.
        return JSONResponse({"error": "that code is not valid"}, status_code=403)

    token, device = result
    bus.emit("device.paired", device=device.summary())
    return JSONResponse({"ok": True, "token": token, "device": device.summary()})


@app.post("/api/pairing/start")
async def post_pairing_start() -> dict:
    """Show a fresh code. Only the desktop can ask for one."""
    code = security.registry.start_pairing()
    address = discovery.lan_address()
    port = settings.get("server.port", 8765)
    payload = json.dumps(
        {"v": 1, "host": address, "port": port, "code": code.code},
        separators=(",", ":"),
    )
    return {
        "ok": True,
        "code": code.code,
        "address": address,
        "port": port,
        "expires_in": int(code.expires_at - time.time()),
        "qr": _qr_data_uri(payload),
    }


@app.post("/api/pairing/cancel")
async def post_pairing_cancel() -> dict:
    security.registry.cancel_pairing()
    return {"ok": True}


@app.get("/api/pairing/devices")
async def get_paired_devices() -> dict:
    return {
        "devices": [d.summary() for d in security.registry.devices()],
        "lan_enabled": bool(settings.get("server.lan_access", False)),
        "address": discovery.lan_address(),
    }


@app.delete("/api/pairing/devices/{device_id}")
async def delete_paired_device(device_id: str) -> dict:
    removed = (
        security.registry.revoke_all() if device_id == "all"
        else security.registry.revoke(device_id)
    )
    bus.emit("devices.changed", devices=[d.summary() for d in security.registry.devices()])
    return {"ok": bool(removed)}


def _qr_data_uri(payload: str) -> str:
    """A QR as a data URI, so the settings page needs no extra route."""
    import base64
    import io

    import qrcode

    image = qrcode.make(payload, box_size=6, border=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


# ------------------------------------------------------- conversations ----
@app.get("/api/conversations")
async def get_conversations(limit: int = 200) -> dict:
    rows = await asyncio.to_thread(conversations.store.by_day, limit)
    return {"conversations": rows, "current": conversations.store.current_id()}


@app.get("/api/conversations/{conversation_id}")
async def get_conversation(conversation_id: int) -> dict:
    summary = await asyncio.to_thread(conversations.store.summary, conversation_id)
    if summary is None:
        return JSONResponse({"error": "no such conversation"}, status_code=404)
    turns = await asyncio.to_thread(conversations.store.transcript, conversation_id)
    return {"conversation": summary, "turns": turns}


@app.post("/api/conversations/open")
async def post_open_conversation(payload: dict | None = None) -> dict:
    from .tools.conversation_tools import _restore_history

    target = int((payload or {}).get("id", 0))
    if not await asyncio.to_thread(conversations.store.open, target):
        return {"ok": False, "reason": "no such conversation"}

    restored = await asyncio.to_thread(_restore_history, target)
    summary = await asyncio.to_thread(conversations.store.summary, target)
    bus.emit("conversation.changed", conversation=summary)
    return {"ok": True, "conversation": summary, "restored": restored}


@app.post("/api/conversations/new")
async def post_new_conversation(payload: dict | None = None) -> dict:
    new_id = await asyncio.to_thread(
        conversations.store.start_new, ((payload or {}).get("title") or "").strip()[:80]
    )
    agent.clear()
    summary = await asyncio.to_thread(conversations.store.summary, new_id)
    bus.emit("conversation.changed", conversation=summary)
    bus.emit("history.cleared")
    return {"ok": True, "conversation": summary}


@app.post("/api/conversations/{conversation_id}/rename")
async def post_rename_conversation(conversation_id: int, payload: dict | None = None) -> dict:
    title = ((payload or {}).get("title") or "").strip()
    ok = await asyncio.to_thread(conversations.store.rename, conversation_id, title)
    return {"ok": ok}


@app.delete("/api/conversations/{conversation_id}")
async def delete_conversation(conversation_id: int) -> dict:
    if conversation_id == 0:
        removed = await asyncio.to_thread(conversations.store.wipe)
        agent.clear()
        return {"ok": True, "removed": removed}
    ok = await asyncio.to_thread(conversations.store.delete, conversation_id)
    return {"ok": ok}


@app.get("/api/insight")
async def get_insight(days: int = 30) -> dict:
    """What the assistant is being used for, and where it is falling short."""
    usage = await asyncio.to_thread(conversations.store.usage, days)
    return {
        "usage": usage,
        "themes": await embeddings.themes(),
        "embedding_model": embeddings.MODEL,
        "enabled": bool(settings.get("insight.enabled", True)),
    }


@app.get("/api/state")
async def get_state() -> dict:
    return state_payload()


@app.get("/api/devices")
async def get_devices() -> dict:
    return await asyncio.to_thread(list_devices)


@app.get("/api/telemetry")
async def get_telemetry() -> dict:
    return await asyncio.to_thread(system_tools.snapshot)


@app.get("/api/models/{provider}")
async def get_models(provider: str) -> dict:
    backend = PROVIDERS.get(provider)
    if backend is None or not hasattr(backend, "list_models"):
        from .llm.anthropic_provider import KNOWN_MODELS

        return {"models": KNOWN_MODELS if provider == "anthropic" else []}
    payload = {"models": await backend.list_models()}
    if hasattr(backend, "vision_capable"):
        # The vision picker offers only models that can actually see.
        payload["vision"] = await backend.vision_capable()
    return payload


@app.get("/api/providers")
async def get_providers() -> dict:
    out = {}
    for name, provider in PROVIDERS.items():
        usable, reason = await asyncio.to_thread(provider.available)
        out[name] = {"available": usable, "reason": reason, "model": provider.model}
    return out


@app.post("/api/settings")
async def post_settings(request: SettingsPatch) -> dict:
    patch = dict(request.patch)

    # An empty key means "leave the stored secret alone".
    for path in ("llm.groq.api_key", "llm.anthropic.api_key"):
        if path in patch and not str(patch[path]).strip():
            patch.pop(path)

    reload_tts = any(key.startswith("tts.") for key in patch)
    remode = any(key.startswith("audio.") for key in patch)
    reload_stt = any(key.startswith("stt.") for key in patch)

    settings.update(patch)

    if reload_stt:
        # Both steps touch a lock the audio threads hold, so keep them off the
        # event loop or the whole interface stalls behind a model load.
        asyncio.create_task(asyncio.to_thread(_reload_recogniser))
    if reload_tts:
        from .audio import speech as speech_module

        speech_module.reset_engine()
    if remode:
        await asyncio.to_thread(pipeline.voice.apply_mode)

    payload = state_payload()
    bus.emit("config.changed", config=payload["settings"], status=payload["status"])
    return payload


@app.post("/api/chat")
async def post_chat(request: TextRequest, http: Request) -> dict:
    return await handle_user_text(request.text, request.source, getattr(http.state, "device", None))


@app.post("/api/documents")
async def post_document(file: UploadFile = File(...)) -> JSONResponse:
    """Take a file dropped on the window and make it readable to the model."""
    name = Path(file.filename or "document").name
    data = await file.read()
    suffix = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""

    try:
        if suffix in documents.IMAGE_TYPES:
            doc = await _read_image(name, data)
        else:
            doc = await asyncio.to_thread(documents.store.add, name, data)
    except ValueError as exc:
        bus.emit("documents.rejected", name=name, message=str(exc))
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # a corrupt or password-protected PDF
        message = f"I could not open {name}: {exc}"
        bus.emit("documents.rejected", name=name, message=message)
        return JSONResponse({"ok": False, "error": message}, status_code=400)

    inventory = [d.summary() for d in documents.store.all()]
    bus.emit("documents.added", document=doc.summary(), documents=inventory)
    bus.emit("documents.changed", documents=inventory)

    if doc.kind == "image":
        summary = f"{doc.name} is open — I have looked at it."
    else:
        plural = "" if doc.page_count == 1 else "s"
        note = f", {len(doc.image_pages)} of them scanned" if doc.image_pages else ""
        summary = f"{doc.name} is open: {doc.page_count} page{plural}{note}."

    return JSONResponse({"ok": True, "document": doc.summary(), "summary": summary})


async def _read_image(name: str, data: bytes) -> documents.Document:
    """Hand a dropped picture to the vision model and keep what it says.

    None of the three text models can see, so this is where an image becomes
    something they can reason about.
    """
    import base64

    from .llm import vision

    prompt = (
        "Describe this image completely and literally. If it is a schematic, a circuit "
        "diagram, a plan or a datasheet page, transcribe every label, component "
        "designator, value, pin name and connection you can read, and describe how the "
        "parts are wired together. Do not speculate about anything you cannot see."
    )
    result = await vision.describe_image(base64.b64encode(data).decode("ascii"), prompt)
    if not result.get("ok"):
        raise ValueError(result.get("summary", f"I could not look at {name}."))

    return documents.store.add_image(name, data, result["text"])


@app.get("/api/documents")
async def get_documents() -> dict:
    return {"documents": [d.summary() for d in documents.store.all()]}


@app.get("/api/documents/{doc_id}/file")
async def get_document_file(doc_id: str):
    """The original bytes, so the inspector can show an image at full size."""
    doc = documents.store.get(doc_id)
    if doc is None or not doc.path:
        return JSONResponse({"error": "no such document"}, status_code=404)
    return FileResponse(doc.path, filename=doc.name)


@app.get("/api/documents/{doc_id}/page/{number}")
async def get_document_page(doc_id: str, number: int):
    """One PDF page rendered to PNG — how a schematic sheet gets looked at."""
    doc = documents.store.get(doc_id)
    if doc is None:
        return JSONResponse({"error": "no such document"}, status_code=404)
    try:
        png = await asyncio.to_thread(documents.render_page, doc, number, 200)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    return Response(content=png, media_type="image/png")


@app.delete("/api/documents/{ref}")
async def delete_document(ref: str) -> dict:
    if ref == "all":
        documents.store.clear()
    else:
        documents.store.remove(ref)
    inventory = [d.summary() for d in documents.store.all()]
    bus.emit("documents.changed", documents=inventory)
    return {"ok": True, "documents": inventory}


@app.post("/api/speak")
async def post_speak(request: TextRequest) -> dict:
    await speech_service.say(request.text)
    return {"ok": True}


@app.post("/api/listen/start")
async def post_listen_start() -> dict:
    pipeline.voice.trigger()
    return {"ok": True, "state": pipeline.voice.state}


@app.post("/api/listen/cancel")
async def post_listen_cancel() -> dict:
    pipeline.voice.cancel()
    return {"ok": True, "state": pipeline.voice.state}


@app.post("/api/confirm")
async def post_confirm(request: ConfirmRequest) -> dict:
    return {"ok": resolve_confirmation(request.id, request.approved)}


def _reload_recogniser() -> None:
    transcriber.unload()
    transcriber.ensure_loaded()


@app.get("/api/llm/roster")
async def get_roster() -> dict:
    """Every model in the ring, with what it is for and whether it is ready."""
    return {"models": await roster.catalogue()}


@app.post("/api/llm/cycle_model")
async def post_cycle_model() -> dict:
    """Step to the next model — what the MODEL button in the title bar does."""
    result = await roster.step(1)
    if not result.get("ok"):
        return result

    payload = state_payload()
    bus.emit("model.changed", **{k: result[k] for k in ("provider", "model", "label")})
    bus.emit("config.changed", config=payload["settings"], status=payload["status"])
    return {**result, **payload}


@app.post("/api/llm/select_model")
async def post_select_model(payload: dict | None = None) -> dict:
    """Jump straight to one model, by id or by label."""
    result = await roster.select((payload or {}).get("model", ""))
    if not result.get("ok"):
        return result

    state = state_payload()
    bus.emit("model.changed", **{k: result[k] for k in ("provider", "model", "label")})
    bus.emit("config.changed", config=state["settings"], status=state["status"])
    return {**result, **state}


@app.post("/api/llm/power")
async def post_llm_power(payload: dict | None = None) -> dict:
    """Switch the reasoning core on or off for this session."""
    agent.enabled = bool((payload or {}).get("enabled", True))

    if not agent.enabled:
        # Hand the video memory straight back — useful before a game.
        asyncio.create_task(PROVIDERS["ollama"].release_vram())

    bus.emit("llm.power", enabled=agent.enabled)
    return {"enabled": agent.enabled, "status": pipeline.voice.status()}


@app.post("/api/history/clear")
async def post_clear_history() -> dict:
    agent.clear()
    bus.emit("history.cleared")
    return {"ok": True}


@app.post("/api/tools/{name}")
async def post_tool(name: str, payload: dict | None = None) -> dict:
    return await registry.execute(name, payload or {})


# --------------------------------------------------------------- websocket --
def _encode(value):
    """Last-resort coercion for values json cannot handle on its own.

    Telemetry and audio levels originate in numpy, and a single unserialisable
    field used to kill the send pump — and with it the whole HUD connection.
    """
    if hasattr(value, "item"):  # numpy scalar
        return value.item()
    if hasattr(value, "tolist"):  # numpy array
        return value.tolist()
    return str(value)


def dumps(message: dict) -> str:
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False, default=_encode)


@app.websocket("/ws")
async def websocket_endpoint(socket: WebSocket) -> None:
    # HTTP middleware does not run for websockets, so the same rule is applied
    # here: loopback is trusted, anything else presents a token. The event
    # stream carries transcripts and telemetry, so it is not public either.
    host = (socket.client.host if socket.client else "") or ""
    if host not in LOOPBACK:
        token = socket.query_params.get("token", "")
        if security.registry.resolve(token) is None:
            await socket.close(code=4401)
            return

    await socket.accept()
    queue = bus.subscribe()

    await socket.send_text(dumps({"type": "hello", **state_payload()}))

    async def pump() -> None:
        while True:
            message = await queue.get()
            try:
                await socket.send_text(dumps(message))
            except (WebSocketDisconnect, RuntimeError):
                return
            except Exception as exc:  # never let one bad event close the HUD
                print(f"[ws] dropped {message.get('type')}: {exc}")

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            message = await socket.receive_json()
            kind = message.get("type")

            if kind == "text":
                asyncio.create_task(handle_user_text(message.get("text", ""), "text"))
            elif kind == "trigger":
                pipeline.voice.trigger()
            elif kind == "cancel":
                pipeline.voice.cancel()
            elif kind == "confirm":
                resolve_confirmation(message.get("id", ""), bool(message.get("approved")))
            elif kind == "settings":
                await post_settings(SettingsPatch(patch=message.get("patch", {})))
            elif kind == "clear":
                agent.clear()
                bus.emit("history.cleared")
            elif kind == "ping":
                await socket.send_text(dumps({"type": "pong"}))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        pump_task.cancel()
        bus.unsubscribe(queue)
        with contextlib.suppress(asyncio.CancelledError):
            await pump_task


# ----------------------------------------------------------------- startup --
async def _telemetry_loop() -> None:
    while True:
        try:
            if bus.client_count:
                stats = await asyncio.to_thread(system_tools.snapshot)
                bus.emit("telemetry", stats=stats)
        except Exception as exc:
            print(f"[telemetry] {exc}")
        await asyncio.sleep(2.0)


@app.on_event("startup")
async def on_startup() -> None:
    loop = asyncio.get_running_loop()
    bus.bind_loop(loop)
    speech_service.start()
    embeddings.start()
    time_tools.set_announcer(announce)

    pipeline.voice.on_utterance = lambda text: handle_user_text(text, "voice")
    pipeline.voice.start(loop)

    # Warm the recogniser so the first utterance is not delayed by a model load.
    asyncio.create_task(asyncio.to_thread(transcriber.ensure_loaded))
    asyncio.create_task(speech_service.warm_up())
    asyncio.create_task(_telemetry_loop())
    orphans = documents.purge_orphans()
    if orphans:
        print(f"[documents] cleared {orphans} file(s) from the previous session")
    print("[jarvis] core online")


@app.on_event("shutdown")
async def on_shutdown() -> None:
    pipeline.voice.stop()


# ---------------------------------------------------------------- frontend --
class FreshStatic(StaticFiles):
    """Serve the interface without letting WebView2 hold on to an old copy.

    These files ship with the application and change only when it is updated,
    at which point a cached stylesheet means the new window is laid out by the
    old rules. They are read from local disk, so revalidating costs nothing.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


if (UI_DIR / "assets").exists():
    app.mount("/assets", FreshStatic(directory=str(UI_DIR / "assets")), name="assets")


SKIN_PAGES = {"sphere": "sphere.html", "arc": "index.html", "mesh": "mesh.html"}


@app.get("/")
async def index() -> FileResponse:
    """Serve whichever front end is selected in settings."""
    page = SKIN_PAGES.get(settings.get("ui.skin", "arc"), "index.html")
    return FileResponse(UI_DIR / page)


@app.get("/arc")
async def arc_skin() -> FileResponse:
    return FileResponse(UI_DIR / "index.html")


@app.get("/mesh")
async def mesh_skin() -> FileResponse:
    return FileResponse(UI_DIR / "mesh.html")


@app.get("/sphere")
async def sphere_skin() -> FileResponse:
    return FileResponse(UI_DIR / "sphere.html")


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"ok": True, "state": pipeline.voice.state})
