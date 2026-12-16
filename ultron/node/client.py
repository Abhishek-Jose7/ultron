"""WebSocket Device Node client connecting OS adapters + streaming VoiceLoop to ULTRON Hub."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import uuid
from typing import Optional

import websockets

from ultron.config import Settings
from ultron.hub.stt import HybridSTT
from ultron.hub.tts import HybridTTS
from ultron.logging_setup import get_logger
from ultron.node.adapters import build_platform_adapter
from ultron.node.voice_loop import VoiceLoop, play_wav_bytes_sync

log = get_logger("ultron.node")


class DeviceNodeClient:
    """Connects a local device (Windows/Linux/macOS/Pi) to ULTRON Hub with streaming voice & auto-reconnect."""

    def __init__(
        self,
        settings: Settings,
        *,
        hub_ws_url: Optional[str] = None,
        enable_voice: bool = True,
        call_mode: bool = False,
    ):
        self.settings = settings
        self.hub_ws_url = hub_ws_url or settings.resolved_hub_ws_url
        self.enable_voice = enable_voice
        self.call_mode = call_mode
        self.adapter = build_platform_adapter(
            settings.data_dir,
            managed_browser=settings.managed_browser,
            browser_channel=settings.browser_channel,
            cdp_url=settings.chrome_cdp_url,
        )
        self.local_tts = HybridTTS(settings)
        self.local_stt = HybridSTT(settings)
        self._ws = None
        self._loop = None
        self._running = False
        self._pending_transcribe: dict[str, asyncio.Future] = {}
        self.voice_loop: Optional[VoiceLoop] = None

    def trigger_listen_now(self) -> bool:
        if self.voice_loop:
            self.voice_loop.set_call_mode(True)
            self.voice_loop.trigger_manual_listen()
            return True
        return False

    async def _speak_locally(self, text: str, audio_b64: str = "") -> None:
        wav: Optional[bytes] = base64.b64decode(audio_b64) if audio_b64 else await self.local_tts.synthesize_wav(text)
        if not wav:
            log.info("ULTRON: %s", text)
            return
        if self.voice_loop:
            self.voice_loop.enqueue_audio(wav)
        else:
            await asyncio.to_thread(play_wav_bytes_sync, wav)

    async def _on_barge_in(self) -> None:
        ws = self._ws
        if ws:
            try:
                await ws.send(json.dumps({"type": "interrupt"}))
            except Exception:
                pass

    async def _on_utterance(self, pcm_bytes: bytes) -> None:
        ws = self._ws
        if not ws:
            return
        try:
            await ws.send(
                json.dumps(
                    {
                        "type": "voice_stream",
                        "turn_id": uuid.uuid4().hex[:8],
                        "audio_b64": base64.b64encode(pcm_bytes).decode("ascii"),
                        "sample_rate": VoiceLoop.SAMPLE_RATE,
                        "is_raw_pcm": True,
                        "session_id": f"voice-{self.settings.resolved_device_id}",
                        "want_audio": True,
                    }
                )
            )
        except Exception as exc:
            log.warning("Failed sending voice stream to Hub: %s", exc)

    async def _on_dictation(self, pcm_bytes: bytes, target_window: str, auto_enter: bool) -> None:
        ws = self._ws
        loop = asyncio.get_running_loop()
        text = ""
        engine = ""

        if ws:
            req_id = uuid.uuid4().hex[:10]
            fut: asyncio.Future = loop.create_future()
            self._pending_transcribe[req_id] = fut
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "transcribe_only",
                            "req_id": req_id,
                            "audio_b64": base64.b64encode(pcm_bytes).decode("ascii"),
                            "sample_rate": VoiceLoop.SAMPLE_RATE,
                            "is_raw_pcm": True,
                            "filename": "dictation.wav",
                        }
                    )
                )
                stt_res = await asyncio.wait_for(fut, timeout=14.0)
                text = str(stt_res.get("text", "")).strip()
                engine = str(stt_res.get("stt_engine", "hub-stt"))
            except Exception as exc:
                log.debug("Hub dictation transcribe fallback to local STT: %s", exc)
            finally:
                self._pending_transcribe.pop(req_id, None)

        if not text:
            local_res = await self.local_stt.transcribe(
                pcm_bytes,
                sample_rate=VoiceLoop.SAMPLE_RATE,
                is_raw_pcm=True,
            )
            text = str(local_res.get("text", "")).strip()
            engine = str(local_res.get("engine", "local-stt"))

        low = text.lower().strip(" .!?")
        if not text or low in {"cancel", "cancel dictation", "abort", "never mind", "nevermind", "stop dictation"}:
            await self._speak_locally("Dictation cancelled.")
            return

        log.info("Dictated (%s -> %s): %s", engine or "stt", target_window or "active window", text)
        if ws:
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "hud_transcript",
                            "device_id": f"{self.settings.resolved_device_id} (dictation)",
                            "text": text,
                            "stt_engine": engine or "dictation",
                        }
                    )
                )
            except Exception:
                pass

        res = await asyncio.to_thread(
            self.adapter.desktop_action,
            "type_in_window",
            {"target_window": target_window, "text": text, "press_enter": auto_enter},
        )
        msg = str(res.get("message", "Typed prompt.")) if isinstance(res, dict) else str(res)
        log.info("Dictation action: %s", msg)
        if ws:
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "hud_reply",
                            "device_id": self.settings.resolved_device_id,
                            "text": msg,
                            "engine": "dictation",
                        }
                    )
                )
            except Exception:
                pass
        if self.voice_loop:
            self._on_hud_state_idle()

    def _on_hud_state_idle(self) -> None:
        ws = self._ws
        if ws and self.voice_loop:
            state = "listening" if (self.voice_loop.call_mode or self.voice_loop._followup_until > 0) else "idle"
            asyncio.create_task(self._on_hud_event({"type": "hud_state", "state": state}))

    async def _on_hud_event(self, payload: dict) -> None:
        ws = self._ws
        if ws:
            try:
                await ws.send(json.dumps(payload))
            except Exception:
                pass

    async def run(self) -> None:
        self._running = True
        loop = asyncio.get_running_loop()
        self._loop = loop
        if self.enable_voice:
            self.voice_loop = VoiceLoop(
                self.settings,
                self._on_utterance,
                on_dictation=self._on_dictation,
                on_barge_in=self._on_barge_in,
                on_hud_event=self._on_hud_event,
                call_mode=self.call_mode,
            )
            mic_ok = self.voice_loop.start(loop)
        else:
            mic_ok = False

        caps = list(self.adapter.capabilities) + ["audio_out", "streaming_voice"]
        if mic_ok:
            caps.append("audio_in")

        url = f"{self.hub_ws_url}?token={self.settings.ultron_auth_token}"
        backoff = 1.0

        try:
            while self._running:
                try:
                    async with websockets.connect(url, max_size=8 * 1024 * 1024) as ws:
                        self._ws = ws
                        backoff = 1.0
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "register",
                                    "device_id": self.settings.resolved_device_id,
                                    "name": self.settings.resolved_device_name,
                                    "platform": sys.platform,
                                    "location": self.settings.device_location,
                                    "capabilities": caps,
                                    "kind": "node",
                                }
                            )
                        )
                        hb_task = asyncio.create_task(self._heartbeat_loop(ws))
                        try:
                            async for raw in ws:
                                await self._handle_message(ws, json.loads(raw))
                        finally:
                            hb_task.cancel()
                            self._ws = None
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not self._running:
                        break
                    log.warning("Node connection lost (%s); reconnecting in %.1fs...", exc, backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 15.0)
        finally:
            if self.voice_loop:
                self.voice_loop.stop()

    async def _heartbeat_loop(self, ws) -> None:
        while True:
            await asyncio.sleep(15.0)
            try:
                stats = await asyncio.to_thread(self.adapter.get_system_info)
                await ws.send(json.dumps({"type": "heartbeat", "stats": stats}))
            except Exception:
                return

    async def _handle_message(self, ws, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "rpc_request":
            req_id = msg.get("req_id", "")
            action = msg.get("action", "")
            params = msg.get("params") or {}
            try:
                if action == "speak":
                    await self._speak_locally(str(params.get("text", "")), str(params.get("audio_b64", "")))
                    result = {"message": "Spoken on device."}
                elif action == "listen_now" and self.voice_loop:
                    self.voice_loop.trigger_manual_listen()
                    result = {"message": "Triggered microphone capture."}
                elif action == "set_call_mode" and self.voice_loop:
                    self.voice_loop.set_call_mode(bool(params.get("enabled", False)))
                    result = {"message": f"Call mode set to {bool(params.get('enabled', False))}"}
                elif action == "start_dictation" and self.voice_loop:
                    target_win = str(params.get("target_window", "") or params.get("target", "")).strip()
                    auto_enter = bool(params.get("auto_enter", True))
                    if target_win:
                        if hasattr(self.adapter, "ensure_window_open"):
                            await asyncio.to_thread(self.adapter.ensure_window_open, target_win)
                        else:
                            await asyncio.to_thread(self.adapter.focus_window, target_win)
                    self.voice_loop.start_dictation(target_window=target_win, auto_enter=auto_enter)
                    label = target_win or "the active window"
                    result = {"message": f"Listening. Dictate your prompt for {label}."}
                else:
                    result = await asyncio.to_thread(self.adapter.dispatch, action, params)
                await ws.send(json.dumps({"type": "rpc_response", "req_id": req_id, "ok": True, "result": result}))
            except Exception as exc:
                await ws.send(json.dumps({"type": "rpc_response", "req_id": req_id, "ok": False, "error": str(exc)}))

        elif mtype == "transcribe_result":
            req_id = str(msg.get("req_id", ""))
            fut = self._pending_transcribe.get(req_id)
            if fut and not fut.done():
                fut.set_result(msg)

        elif mtype == "transcript":
            if msg.get("text"):
                log.info("Heard (%s): %s", msg.get("stt_engine"), msg["text"])

        elif mtype == "tts_chunk":
            if msg.get("text"):
                log.info("ULTRON chunk #%s: %s", msg.get("seq"), msg["text"])
            await self._speak_locally(msg.get("text", ""), msg.get("audio_b64", ""))

        elif mtype == "turn_done":
            if msg.get("engine"):
                log.debug("Turn %s finished [%s]", msg.get("turn_id"), msg.get("engine"))
            tool_calls = msg.get("tool_calls") or []
            if any(tc.get("tool") == "standby" for tc in tool_calls) and self.voice_loop:
                self.voice_loop.set_call_mode(False)
                self.voice_loop.end_followup()

        elif mtype == "interrupted":
            if self.voice_loop:
                self.voice_loop.interrupt_playback()

        elif mtype == "voice_result":
            transcript = msg.get("transcript", "")
            reply = msg.get("text", "")
            if transcript:
                log.info("Heard (%s): %s", msg.get("stt_engine"), transcript)
            if reply:
                log.info("ULTRON (%s): %s", msg.get("engine"), reply)
                await self._speak_locally(reply, msg.get("audio_b64", ""))

        elif mtype == "reminder_due":
            log.info("REMINDER: %s", msg.get("message"))

    def stop(self) -> None:
        self._running = False
        ws = self._ws
        loop = self._loop
        if ws is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(lambda: asyncio.create_task(ws.close()))
            except Exception:
                pass
        if self.voice_loop:
            self.voice_loop.stop()
        try:
            self.adapter.shutdown()
        except Exception:
            pass
