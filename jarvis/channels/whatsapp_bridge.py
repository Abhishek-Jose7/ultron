"""WhatsApp Cloud API & local Baileys/Hermes WhatsApp bridge webhook handler."""

from __future__ import annotations

import base64
from typing import Any, Dict, List

import httpx

from jarvis.config import Settings
from jarvis.hub.brain import HybridBrain
from jarvis.hub.stt import HybridSTT
from jarvis.logging_setup import get_logger

log = get_logger("jarvis.whatsapp")


class WhatsAppChannel:
    """Supports both Meta WhatsApp Cloud API webhooks and local Baileys/Hermes bridge JSON events."""

    def __init__(self, settings: Settings, brain: HybridBrain, stt: HybridSTT):
        self.settings = settings
        self.brain = brain
        self.stt = stt

    def _is_allowed(self, sender: str) -> bool:
        allow = self.settings.whatsapp_allowlist
        if not allow:
            return False
        norm = sender.strip().lstrip("+")
        return any(norm == a.lstrip("+") for a in allow)

    async def handle_webhook(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Mode 1: Local Baileys / Hermes bridge payload {sender, text, audio_b64, filename}
        if "sender" in payload and ("text" in payload or "audio_b64" in payload):
            return await self._handle_bridge_payload(payload)

        # Mode 2: Meta WhatsApp Cloud API webhook payload
        replies: List[Dict[str, str]] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for msg in value.get("messages", []):
                    sender = str(msg.get("from", ""))
                    if not self._is_allowed(sender):
                        log.warning("Blocked unauthorized WhatsApp sender: %s", sender)
                        continue
                    text = ""
                    if msg.get("type") == "text":
                        text = (msg.get("text") or {}).get("body", "")
                    elif msg.get("type") == "audio":
                        media_id = (msg.get("audio") or {}).get("id")
                        if media_id:
                            text = await self._transcribe_cloud_audio(media_id)

                    if not text.strip():
                        continue
                    resp = await self.brain.process_message(
                        text,
                        source_device_id=f"wa-{sender}",
                        session_id=f"wa-{sender}",
                        channel="whatsapp",
                    )
                    await self._send_cloud_reply(sender, f"{resp.text}\n[{resp.engine}]")
                    replies.append({"to": sender, "text": resp.text})
        return {"status": "ok", "replies": replies}

    async def _handle_bridge_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        sender = str(payload.get("sender", ""))
        if not self._is_allowed(sender):
            return {"status": "ignored", "reason": f"Sender {sender} not in WHATSAPP_ALLOWED_NUMBERS"}

        text = str(payload.get("text") or "").strip()
        if not text and payload.get("audio_b64"):
            raw = base64.b64decode(payload["audio_b64"])
            stt_res = await self.stt.transcribe(raw, filename=str(payload.get("filename") or "wa_voice.ogg"))
            text = stt_res["text"]

        if not text:
            return {"status": "ignored", "reason": "empty message"}

        resp = await self.brain.process_message(
            text,
            source_device_id=f"wa-{sender}",
            session_id=f"wa-{sender}",
            channel="whatsapp",
        )
        reply_text = f"{resp.text}\n[{resp.engine}]"
        if self.settings.whatsapp_bridge_url:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    await client.post(
                        self.settings.whatsapp_bridge_url,
                        json={"to": payload.get("chat_id") or sender, "text": reply_text},
                    )
            except Exception as exc:
                log.warning("Failed sending WhatsApp bridge reply: %s", exc)
        return {"status": "ok", "reply": reply_text, "engine": resp.engine}

    async def _transcribe_cloud_audio(self, media_id: str) -> str:
        token = self.settings.whatsapp_access_token
        if not token:
            return ""
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            meta = await client.get(f"https://graph.facebook.com/v20.0/{media_id}", headers=headers)
            meta.raise_for_status()
            url = meta.json().get("url")
            if not url:
                return ""
            dl = await client.get(url, headers=headers)
            dl.raise_for_status()
            res = await self.stt.transcribe(dl.content, filename="whatsapp.ogg")
            return res["text"]

    async def _send_cloud_reply(self, to_number: str, text: str) -> None:
        token = self.settings.whatsapp_access_token
        phone_id = self.settings.whatsapp_phone_number_id
        if not (token and phone_id):
            return
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"https://graph.facebook.com/v20.0/{phone_id}/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "messaging_product": "whatsapp",
                    "to": to_number,
                    "type": "text",
                    "text": {"body": text[:4000]},
                },
            )
