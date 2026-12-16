"""FastAPI Hub Server: REST API, WebSocket multi-device RPC, Web PWA, and messaging webhooks."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ultron.config import Settings, get_settings
from ultron.hub.auth import make_auth_dependency, verify_token
from ultron.hub.brain import HybridBrain
from ultron.hub.cognition import CognitiveBrain
from ultron.hub.memory import MemoryStore
from ultron.hub.registry import DeviceRegistry
from ultron.hub.scheduler import ReminderScheduler
from ultron.hub.stt import HybridSTT
from ultron.hub.tools import build_tool_registry
from ultron.hub.tools.skill_tools import discover_skills
from ultron.hub.tts import HybridTTS
from ultron.logging_setup import get_logger, setup_logging
from ultron.mcp.client import MCPClientManager

log = get_logger("ultron.hub")
_WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class ChatRequest(BaseModel):
    message: str
    device_id: str = "web-ui"
    session_id: str = "default"
    channel: str = "web"
    want_audio: bool = False


class ConfirmRequest(BaseModel):
    confirm_id: str
    approved: bool
    device_id: str = "web-ui"
    session_id: str = "default"


class ModeRequest(BaseModel):
    offline_mode: bool


class RPCRequest(BaseModel):
    target_device: str = ""
    action: str
    params: Dict[str, Any] = Field(default_factory=dict)
    confirm: bool = False


class CalendarCreateRequest(BaseModel):
    title: str
    date: str
    time: str = ""
    description: str = ""


class ReminderCreateRequest(BaseModel):
    title: str
    due: str
    description: str = ""
    target_device: str = ""


class HermesInboundRequest(BaseModel):
    message: str
    sender: str = "hermes"
    channel: str = "hermes-gateway"
    session_id: str = "hermes-default"
    want_audio: bool = False


class HubContainer:
    """Holds all live Hub services for clean lifecycle management and testing."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.memory = MemoryStore(settings.db_path)
        self.cognition = CognitiveBrain(settings, self.memory)
        self.registry = DeviceRegistry()
        self.tools = build_tool_registry(settings)
        self.stt = HybridSTT(settings)
        self.tts = HybridTTS(settings)
        self.brain = HybridBrain(settings, self.memory, self.tools, self.registry, cognition=self.cognition)
        self.mcp_client = MCPClientManager(settings.resolved_mcp_file)
        self.telegram_channel = None
        self.whatsapp_channel = None
        self.scheduler = ReminderScheduler(
            self.memory,
            self._on_reminder_due,
            on_sleep_cycle=self.cognition.consolidate_sleep_cycle,
            sleep_interval=float(settings.sleep_consolidation_interval_sec),
        )

    async def _on_reminder_due(self, rem: Dict[str, Any]) -> None:
        title = rem.get("title", "Reminder")
        desc = rem.get("description", "")
        text = f"Reminder: {title}" + (f" — {desc}" if desc else "")
        log.info("Reminder due #%s: %s", rem.get("id"), text)

        await self.registry.broadcast(
            {
                "type": "reminder_due",
                "id": rem.get("id"),
                "title": title,
                "description": desc,
                "due_date": rem.get("due_date"),
                "message": text,
            }
        )

        # Speak on target or primary OS node if connected
        node = self.registry.resolve_device(rem.get("target_device_id") or None)
        if node and "audio_out" in node.capabilities:
            try:
                await self.registry.call_rpc(node.device_id, "speak", {"text": text}, timeout=10.0)
            except Exception:
                pass

        if self.telegram_channel:
            await self.telegram_channel.broadcast_alert(text)


def create_app(settings: Optional[Settings] = None, *, enable_background: bool = True) -> FastAPI:
    cfg = (settings or get_settings()).ensure_initialized()
    setup_logging(cfg.logs_dir, level=cfg.log_level, debug=cfg.debug)
    hub = HubContainer(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if enable_background:
            await hub.mcp_client.start(hub.tools)
            hub.scheduler.start()

            # Start optional Telegram & WhatsApp channels cleanly if configured
            try:
                from ultron.channels.telegram_bot import TelegramChannel

                if cfg.telegram_bot_token.strip():
                    hub.telegram_channel = TelegramChannel(cfg, hub.brain, hub.stt, hub.tts)
                    await hub.telegram_channel.start()
            except Exception as exc:
                log.warning("Telegram channel startup skipped: %s", exc)

            try:
                from ultron.channels.whatsapp_bridge import WhatsAppChannel

                hub.whatsapp_channel = WhatsAppChannel(cfg, hub.brain, hub.stt)
            except Exception as exc:
                log.warning("WhatsApp channel init skipped: %s", exc)

            async def _prewarm_models() -> None:
                try:
                    await asyncio.to_thread(hub.cognition.embed, "warmup")
                    await asyncio.to_thread(hub.tts._get_piper)
                    await hub.tts.synthesize_wav("Ultron online. State your directive.")
                    await hub.tts.synthesize_wav("Standing by. Sensors remain vigilant.")
                except Exception:
                    pass

            asyncio.create_task(_prewarm_models())
            log.info("ULTRON Hub online at http://%s:%d", cfg.ultron_host, cfg.ultron_port)
        yield
        if enable_background:
            await hub.scheduler.stop()
            if hub.telegram_channel:
                await hub.telegram_channel.stop()
            await hub.mcp_client.close()

    app = FastAPI(title="ULTRON Hub", version="3.0.0", lifespan=lifespan)
    app.state.hub = hub
    require_auth = make_auth_dependency(cfg.ultron_auth_token)

    if _WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")

    @app.get("/health")
    async def health() -> Dict[str, str]:
        return {"status": "ok", "version": "3.0.0"}

    @app.get("/", response_class=HTMLResponse)
    async def index() -> FileResponse:
        return FileResponse(str(_WEB_DIR / "index.html"))

    @app.get("/manifest.webmanifest")
    async def manifest() -> FileResponse:
        return FileResponse(str(_WEB_DIR / "manifest.webmanifest"), media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(str(_WEB_DIR / "sw.js"), media_type="application/javascript")

    @app.get("/api/status", dependencies=[Depends(require_auth)])
    async def api_status() -> Dict[str, Any]:
        return {
            "offline_mode": cfg.offline_mode,
            "has_groq": cfg.has_groq,
            "groq_model": cfg.groq_model,
            "ollama_model": cfg.ollama_model,
            "vosk_available": cfg.resolved_vosk_path.exists(),
            "devices": hub.registry.list_devices(include_ui=True),
            "skills": discover_skills(cfg.skills_dir),
            "tools_count": len(hub.tools.list_tools()),
            "telegram_enabled": bool(hub.telegram_channel),
        }

    @app.post("/api/mode", dependencies=[Depends(require_auth)])
    async def api_set_mode(req: ModeRequest) -> Dict[str, Any]:
        cfg.offline_mode = req.offline_mode
        return {"offline_mode": cfg.offline_mode, "has_groq": cfg.has_groq}

    @app.post("/api/chat", dependencies=[Depends(require_auth)])
    async def api_chat(req: ChatRequest) -> Dict[str, Any]:
        resp = await hub.brain.process_message(
            req.message,
            source_device_id=req.device_id,
            session_id=req.session_id,
            channel=req.channel,
        )
        audio_b64 = ""
        if req.want_audio and resp.text:
            wav = await hub.tts.synthesize_wav(resp.text)
            if wav:
                audio_b64 = base64.b64encode(wav).decode("ascii")
        return {
            "text": resp.text,
            "engine": resp.engine,
            "tool_calls": resp.tool_calls,
            "pending_confirmation": resp.pending_confirmation,
            "audio_b64": audio_b64,
        }

    @app.post("/api/confirm", dependencies=[Depends(require_auth)])
    async def api_confirm(req: ConfirmRequest) -> Dict[str, Any]:
        resp = await hub.brain.process_message(
            "",
            source_device_id=req.device_id,
            session_id=req.session_id,
            channel="web",
            confirm_id=req.confirm_id,
            confirm_decision=req.approved,
        )
        return {"text": resp.text, "engine": resp.engine, "tool_calls": resp.tool_calls}

    @app.post("/api/voice", dependencies=[Depends(require_auth)])
    async def api_voice(
        audio: UploadFile = File(...),
        device_id: str = Form("web-ui"),
        session_id: str = Form("default"),
        want_audio: bool = Form(True),
    ) -> Dict[str, Any]:
        raw = await audio.read()
        stt_res = await hub.stt.transcribe(raw, filename=audio.filename or "recording.wav")
        transcript = stt_res["text"]
        if not transcript:
            return {
                "transcript": "",
                "stt_engine": stt_res["engine"],
                "text": "I couldn't hear any speech in that recording.",
                "engine": "stt",
                "audio_b64": "",
            }
        resp = await hub.brain.process_message(
            transcript,
            source_device_id=device_id,
            session_id=session_id,
            channel="voice",
        )
        audio_b64 = ""
        if want_audio and resp.text:
            wav = await hub.tts.synthesize_wav(resp.text)
            if wav:
                audio_b64 = base64.b64encode(wav).decode("ascii")
        return {
            "transcript": transcript,
            "stt_engine": stt_res["engine"],
            "text": resp.text,
            "engine": resp.engine,
            "tool_calls": resp.tool_calls,
            "pending_confirmation": resp.pending_confirmation,
            "audio_b64": audio_b64,
        }

    @app.get("/api/devices", dependencies=[Depends(require_auth)])
    async def api_devices() -> Dict[str, Any]:
        return {"devices": hub.registry.list_devices(include_ui=True)}

    @app.post("/api/devices/rpc", dependencies=[Depends(require_auth)])
    async def api_devices_rpc(req: RPCRequest) -> Dict[str, Any]:
        destructive = {"shutdown_system", "restart_system", "sleep_system", "close_app"}
        if req.action in destructive and not req.confirm:
            raise HTTPException(status_code=400, detail=f"Action '{req.action}' requires confirm=true")
        node = hub.registry.resolve_device(req.target_device or None)
        if not node:
            raise HTTPException(status_code=404, detail="No matching online device node found")
        res = await hub.registry.call_rpc(node.device_id, req.action, req.params)
        return {"device_id": node.device_id, "result": res}

    @app.get("/api/calendar", dependencies=[Depends(require_auth)])
    async def api_get_calendar() -> Dict[str, Any]:
        return {"events": hub.memory.get_calendar_events(include_past=False, limit=30)}

    @app.post("/api/calendar", dependencies=[Depends(require_auth)])
    async def api_add_calendar(req: CalendarCreateRequest) -> Dict[str, Any]:
        from ultron.hub.tools.calendar_tools import _parse_date_str, _parse_time_str

        ev = hub.memory.add_calendar_event(
            title=req.title,
            event_date=_parse_date_str(req.date),
            event_time=_parse_time_str(req.time),
            description=req.description,
        )
        return {"event": ev}

    @app.delete("/api/calendar/{event_id}", dependencies=[Depends(require_auth)])
    async def api_delete_calendar(event_id: int) -> Dict[str, Any]:
        removed = hub.memory.remove_calendar_event(event_id=event_id)
        if not removed:
            raise HTTPException(status_code=404, detail="Event not found")
        return {"removed": removed}

    @app.get("/api/reminders", dependencies=[Depends(require_auth)])
    async def api_get_reminders() -> Dict[str, Any]:
        return {"reminders": hub.memory.list_reminders(include_completed=False)}

    @app.post("/api/reminders", dependencies=[Depends(require_auth)])
    async def api_add_reminder(req: ReminderCreateRequest) -> Dict[str, Any]:
        from ultron.hub.tools.calendar_tools import _parse_due_datetime

        rid = hub.memory.add_reminder(
            title=req.title,
            due_date=_parse_due_datetime(req.due),
            description=req.description,
            target_device_id=req.target_device,
        )
        return {"id": rid}

    @app.post("/api/reminders/{reminder_id}/complete", dependencies=[Depends(require_auth)])
    async def api_complete_reminder(reminder_id: int) -> Dict[str, Any]:
        ok = hub.memory.complete_reminder(reminder_id=reminder_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Reminder not found")
        return {"completed": True}

    @app.get("/api/memory", dependencies=[Depends(require_auth)])
    async def api_memory(q: str = "") -> Dict[str, Any]:
        return {
            "notes": hub.memory.search_notes(query=q, limit=15),
            "interactions": hub.memory.search_interactions(query=q, limit=10)
            if q.strip()
            else hub.memory.get_recent_interactions(limit=15),
            "skills": discover_skills(cfg.skills_dir),
        }

    @app.get("/api/cognition", dependencies=[Depends(require_auth)])
    async def api_cognition(q: str = "") -> Dict[str, Any]:
        if q.strip():
            return hub.cognition.recall(q, top_k=8)
        beliefs = [
            {"subject": b["subject"], "key": b["key"], "value": b["value"], "confidence": b["confidence"]}
            for b in hub.memory.list_semantic_beliefs(limit=25)
        ]
        episodes = [
            {
                "id": ep["id"],
                "summary": ep["summary"],
                "importance": ep["importance"],
                "access_count": ep["access_count"],
                "created_at": ep["created_at"],
            }
            for ep in hub.memory.list_episodic_memories(limit=25)
        ]
        graph = hub.memory.get_kg_neighbors(["user", "ultron"], hops=2, limit=20)
        return {"beliefs": beliefs, "episodes": episodes, "graph": graph, "ambient": hub.cognition.working.ambient}

    @app.post("/api/cognition/consolidate", dependencies=[Depends(require_auth)])
    async def api_consolidate() -> Dict[str, Any]:
        stats = await hub.cognition.consolidate_sleep_cycle()
        return {"status": "ok", "stats": stats}

    # --- Hermes Gateway & WhatsApp Webhook Integration ---

    @app.post("/api/hermes/inbound", dependencies=[Depends(require_auth)])
    async def api_hermes_inbound(req: HermesInboundRequest) -> Dict[str, Any]:
        """Bridge endpoint allowing Hermes Gateway or external automations to invoke ULTRON."""
        resp = await hub.brain.process_message(
            req.message,
            source_device_id=req.sender,
            session_id=req.session_id,
            channel=req.channel,
        )
        out: Dict[str, Any] = {
            "text": resp.text,
            "engine": resp.engine,
            "tool_calls": resp.tool_calls,
            "pending_confirmation": resp.pending_confirmation,
        }
        if req.want_audio and resp.text:
            wav = await hub.tts.synthesize_wav(resp.text)
            if wav:
                out["audio_b64"] = base64.b64encode(wav).decode("ascii")
        return out

    @app.get("/webhooks/whatsapp")
    async def whatsapp_verify(
        hub_mode: str = Query(default="", alias="hub.mode"),
        hub_verify_token: str = Query(default="", alias="hub.verify_token"),
        hub_challenge: str = Query(default="", alias="hub.challenge"),
    ):
        if hub_mode == "subscribe" and hub_verify_token == cfg.whatsapp_verify_token:
            return PlainTextResponse(hub_challenge)
        raise HTTPException(status_code=403, detail="WhatsApp verification failed")

    @app.post("/webhooks/whatsapp")
    async def whatsapp_webhook(request: Request) -> Dict[str, Any]:
        payload = await request.json()
        if not hub.whatsapp_channel:
            from ultron.channels.whatsapp_bridge import WhatsAppChannel

            hub.whatsapp_channel = WhatsAppChannel(cfg, hub.brain, hub.stt)
        return await hub.whatsapp_channel.handle_webhook(payload)

    # --- Unified Multi-Device WebSocket ---

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        token = websocket.query_params.get("token") or ""
        if not verify_token(token, cfg.ultron_auth_token):
            await websocket.close(code=4401)
            return

        await websocket.accept()
        device_id: Optional[str] = None
        active_stream: Optional[asyncio.Task] = None

        async def _cancel_stream() -> None:
            nonlocal active_stream
            if active_stream and not active_stream.done():
                active_stream.cancel()
                try:
                    await active_stream
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            active_stream = None

        async def _run_streaming_turn(
            *,
            turn_id: str,
            raw_audio: Optional[bytes] = None,
            sample_rate: int = 16000,
            is_raw_pcm: bool = True,
            filename: str = "stream.wav",
            text_input: str = "",
            session_id: str = "voice",
            want_audio: bool = True,
            channel: str = "voice",
        ) -> None:
            try:
                user_text = text_input.strip()
                if raw_audio is not None:
                    stt_res = await hub.stt.transcribe(
                        raw_audio,
                        filename=filename,
                        sample_rate=sample_rate,
                        is_raw_pcm=is_raw_pcm,
                    )
                    user_text = stt_res["text"]
                    await websocket.send_json(
                        {
                            "type": "transcript",
                            "turn_id": turn_id,
                            "text": user_text,
                            "stt_engine": stt_res["engine"],
                        }
                    )
                    await hub.registry.broadcast(
                        {
                            "type": "hud_transcript",
                            "device_id": device_id or "voice-node",
                            "text": user_text,
                            "stt_engine": stt_res["engine"],
                        },
                        exclude_device_id=device_id or "",
                    )
                    if not user_text:
                        await websocket.send_json(
                            {"type": "turn_done", "turn_id": turn_id, "text": "", "engine": "stt"}
                        )
                        return

                seq = 0
                async for chunk in hub.brain.stream_clauses(
                    user_text,
                    source_device_id=device_id or "voice-node",
                    session_id=session_id,
                    channel=channel,
                ):
                    if chunk.kind == "clause":
                        audio_b64 = ""
                        if want_audio and chunk.text:
                            wav = await hub.tts.synthesize_wav(chunk.text)
                            if wav:
                                audio_b64 = base64.b64encode(wav).decode("ascii")
                        await websocket.send_json(
                            {
                                "type": "tts_chunk",
                                "turn_id": turn_id,
                                "seq": seq,
                                "text": chunk.text,
                                "engine": chunk.engine,
                                "audio_b64": audio_b64,
                                "audio_mime": "audio/wav" if audio_b64 else "",
                            }
                        )
                        seq += 1
                    elif chunk.kind == "done":
                        await websocket.send_json(
                            {
                                "type": "turn_done",
                                "turn_id": turn_id,
                                "text": chunk.text,
                                "engine": chunk.engine,
                                "tool_calls": chunk.tool_calls,
                                "pending_confirmation": chunk.pending_confirmation,
                            }
                        )
                        await hub.registry.broadcast(
                            {
                                "type": "hud_reply",
                                "device_id": device_id or "voice-node",
                                "text": chunk.text,
                                "engine": chunk.engine,
                            },
                            exclude_device_id=device_id or "",
                        )
            except asyncio.CancelledError:
                try:
                    await websocket.send_json({"type": "interrupted", "turn_id": turn_id})
                except Exception:
                    pass
                raise
            except Exception as exc:
                log.exception("Streaming turn %s failed", turn_id)
                try:
                    await websocket.send_json(
                        {
                            "type": "turn_done",
                            "turn_id": turn_id,
                            "text": f"Voice/stream error: {exc}",
                            "engine": "error",
                        }
                    )
                except Exception:
                    pass

        try:
            while True:
                msg = await websocket.receive_json()
                mtype = msg.get("type")

                if mtype == "register":
                    device_id = str(msg.get("device_id") or f"dev-{id(websocket)}")
                    await hub.registry.register(
                        device_id=device_id,
                        name=str(msg.get("name") or device_id),
                        platform=str(msg.get("platform") or "unknown"),
                        location=str(msg.get("location") or "default"),
                        capabilities=list(msg.get("capabilities") or []),
                        websocket=websocket,
                        kind=str(msg.get("kind") or "node"),
                    )
                    await websocket.send_json({"type": "registered", "device_id": device_id})

                elif mtype == "heartbeat" and device_id:
                    hub.registry.heartbeat(device_id, msg.get("stats"))

                elif mtype == "rpc_response":
                    hub.registry.complete_rpc(
                        str(msg.get("req_id", "")),
                        ok=bool(msg.get("ok", False)),
                        result=msg.get("result"),
                        error=str(msg.get("error", "")),
                    )

                elif mtype == "interrupt":
                    await _cancel_stream()

                elif mtype == "transcribe_only":
                    req_id = str(msg.get("req_id", ""))
                    raw = base64.b64decode(msg.get("audio_b64", ""))
                    stt_res = await hub.stt.transcribe(
                        raw,
                        sample_rate=int(msg.get("sample_rate", 16000)),
                        is_raw_pcm=bool(msg.get("is_raw_pcm", True)),
                        filename=str(msg.get("filename") or "dictation.wav"),
                    )
                    await websocket.send_json(
                        {
                            "type": "transcribe_result",
                            "req_id": req_id,
                            "text": stt_res["text"],
                            "stt_engine": stt_res["engine"],
                        }
                    )

                elif mtype in {"hud_state", "hud_rms", "hud_warning"}:
                    await hub.registry.broadcast(msg)

                elif mtype == "voice_stream":
                    await _cancel_stream()
                    raw = base64.b64decode(msg.get("audio_b64", ""))
                    turn_id = str(msg.get("turn_id") or f"t-{id(msg)}")
                    active_stream = asyncio.create_task(
                        _run_streaming_turn(
                            turn_id=turn_id,
                            raw_audio=raw,
                            sample_rate=int(msg.get("sample_rate", 16000)),
                            is_raw_pcm=bool(msg.get("is_raw_pcm", True)),
                            filename=str(msg.get("filename") or "stream.wav"),
                            session_id=str(msg.get("session_id") or "voice"),
                            want_audio=bool(msg.get("want_audio", True)),
                            channel="call",
                        )
                    )

                elif mtype == "chat_stream":
                    await _cancel_stream()
                    turn_id = str(msg.get("turn_id") or f"t-{id(msg)}")
                    active_stream = asyncio.create_task(
                        _run_streaming_turn(
                            turn_id=turn_id,
                            text_input=str(msg.get("message", "")),
                            session_id=str(msg.get("session_id") or "default"),
                            want_audio=bool(msg.get("want_audio", False)),
                            channel="ws",
                        )
                    )

                elif mtype == "voice_audio":
                    raw = base64.b64decode(msg.get("audio_b64", ""))
                    stt_res = await hub.stt.transcribe(
                        raw,
                        sample_rate=int(msg.get("sample_rate", 16000)),
                        is_raw_pcm=bool(msg.get("is_raw_pcm", True)),
                    )
                    transcript = stt_res["text"]
                    if not transcript:
                        await websocket.send_json(
                            {"type": "voice_result", "transcript": "", "text": "", "audio_b64": ""}
                        )
                        continue
                    resp = await hub.brain.process_message(
                        transcript,
                        source_device_id=device_id or "voice-node",
                        session_id=str(msg.get("session_id") or "voice"),
                        channel="voice",
                    )
                    wav = await hub.tts.synthesize_wav(resp.text) if msg.get("want_audio", True) else None
                    await websocket.send_json(
                        {
                            "type": "voice_result",
                            "transcript": transcript,
                            "stt_engine": stt_res["engine"],
                            "text": resp.text,
                            "engine": resp.engine,
                            "pending_confirmation": resp.pending_confirmation,
                            "audio_b64": base64.b64encode(wav).decode("ascii") if wav else "",
                            "audio_mime": "audio/wav" if wav else "",
                        }
                    )

                elif mtype == "chat":
                    resp = await hub.brain.process_message(
                        str(msg.get("message", "")),
                        source_device_id=device_id or "web-ui",
                        session_id=str(msg.get("session_id") or "default"),
                        channel="ws",
                    )
                    await websocket.send_json(
                        {
                            "type": "chat_result",
                            "text": resp.text,
                            "engine": resp.engine,
                            "tool_calls": resp.tool_calls,
                            "pending_confirmation": resp.pending_confirmation,
                        }
                    )
        except WebSocketDisconnect:
            pass
        finally:
            await _cancel_stream()
            if device_id:
                await hub.registry.unregister(device_id)

    return app
