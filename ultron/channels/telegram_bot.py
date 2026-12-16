"""Async Telegram channel supporting text, voice notes, confirmation buttons, and reminder pushes."""

from __future__ import annotations

import io
from typing import Optional

from ultron.config import Settings
from ultron.hub.brain import BrainResponse, HybridBrain
from ultron.hub.stt import HybridSTT
from ultron.hub.tts import HybridTTS
from ultron.logging_setup import get_logger

log = get_logger("ultron.telegram")


class TelegramChannel:
    """Runs python-telegram-bot cleanly inside the FastAPI asyncio event loop."""

    def __init__(self, settings: Settings, brain: HybridBrain, stt: HybridSTT, tts: HybridTTS):
        self.settings = settings
        self.brain = brain
        self.stt = stt
        self.tts = tts
        self._app = None

    def _is_allowed(self, user_id: Optional[int]) -> bool:
        if user_id is None:
            return False
        allow = self.settings.telegram_allowlist
        return bool(allow) and user_id in allow

    async def start(self) -> None:
        token = self.settings.telegram_bot_token.strip()
        if not token:
            return

        from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
        from telegram.ext import (
            Application,
            CallbackQueryHandler,
            CommandHandler,
            ContextTypes,
            MessageHandler,
            filters,
        )

        app = Application.builder().token(token).build()

        async def _guard(update: Update) -> bool:
            uid = update.effective_user.id if update.effective_user else None
            if not self._is_allowed(uid):
                if update.effective_message:
                    await update.effective_message.reply_text(
                        f"Unauthorized Telegram user ({uid}). Add {uid} to TELEGRAM_ALLOWED_USER_IDS in .env."
                    )
                return False
            return True

        async def _send_brain_reply(update: Update, resp: BrainResponse, *, send_voice: bool = False) -> None:
            markup = None
            if resp.pending_confirmation:
                cid = resp.pending_confirmation["id"]
                markup = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("Confirm", callback_data=f"confirm:{cid}:1"),
                            InlineKeyboardButton("Cancel", callback_data=f"confirm:{cid}:0"),
                        ]
                    ]
                )
            msg = update.effective_message
            if not msg:
                return
            await msg.reply_text(f"{resp.text}\n[{resp.engine}]", reply_markup=markup)
            if send_voice and resp.text:
                wav = await self.tts.synthesize_wav(resp.text)
                if wav:
                    bio = io.BytesIO(wav)
                    bio.name = "ultron.wav"
                    await msg.reply_audio(audio=bio, title="ULTRON")

        async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            await update.effective_message.reply_text(
                "ULTRON Hub connected. Send text or voice notes anytime.\n"
                "Commands: /devices, /offline, /online, /status"
            )

        async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            devices = self.brain.registry.list_devices()
            mode = "Offline" if self.settings.offline_mode else ("Groq" if self.settings.has_groq else "Fallback")
            await update.effective_message.reply_text(f"Mode: {mode} | Connected OS nodes: {len(devices)}")

        async def cmd_devices(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            resp = await self.brain.process_message("list devices", source_device_id="telegram", session_id="tg", channel="telegram")
            await _send_brain_reply(update, resp)

        async def cmd_offline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            resp = await self.brain.process_message("offline mode", source_device_id="telegram", session_id="tg", channel="telegram")
            await _send_brain_reply(update, resp)

        async def cmd_online(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            resp = await self.brain.process_message("online mode", source_device_id="telegram", session_id="tg", channel="telegram")
            await _send_brain_reply(update, resp)

        async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            uid = update.effective_user.id
            text = update.effective_message.text or ""
            resp = await self.brain.process_message(
                text,
                source_device_id=f"tg-{uid}",
                session_id=f"tg-{uid}",
                channel="telegram",
            )
            await _send_brain_reply(update, resp)

        async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not await _guard(update):
                return
            uid = update.effective_user.id
            voice_obj = update.effective_message.voice or update.effective_message.audio
            if not voice_obj:
                return
            tg_file = await context.bot.get_file(voice_obj.file_id)
            raw = bytes(await tg_file.download_as_bytearray())
            stt_res = await self.stt.transcribe(raw, filename="telegram_voice.ogg")
            transcript = stt_res["text"]
            if not transcript:
                await update.effective_message.reply_text("Couldn't understand that voice note.")
                return
            await update.effective_message.reply_text(f"Heard ({stt_res['engine']}): {transcript}")
            resp = await self.brain.process_message(
                transcript,
                source_device_id=f"tg-{uid}",
                session_id=f"tg-{uid}",
                channel="telegram",
            )
            await _send_brain_reply(update, resp, send_voice=True)

        async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            query = update.callback_query
            if not query or not self._is_allowed(query.from_user.id):
                return
            await query.answer()
            parts = (query.data or "").split(":")
            if len(parts) == 3 and parts[0] == "confirm":
                cid, dec = parts[1], parts[2] == "1"
                resp = await self.brain.process_message(
                    "",
                    source_device_id=f"tg-{query.from_user.id}",
                    session_id=f"tg-{query.from_user.id}",
                    channel="telegram",
                    confirm_id=cid,
                    confirm_decision=dec,
                )
                await query.edit_message_text(f"{resp.text} [{resp.engine}]")

        app.add_handler(CommandHandler("start", cmd_start))
        app.add_handler(CommandHandler("status", cmd_status))
        app.add_handler(CommandHandler("devices", cmd_devices))
        app.add_handler(CommandHandler("offline", cmd_offline))
        app.add_handler(CommandHandler("online", cmd_online))
        app.add_handler(CallbackQueryHandler(on_callback))
        app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

        await app.initialize()
        await app.start()
        if app.updater:
            await app.updater.start_polling(drop_pending_updates=True)
        self._app = app
        log.info("Telegram channel started (allowlist=%s)", self.settings.telegram_allowlist)

    async def broadcast_alert(self, text: str) -> None:
        if not self._app:
            return
        for uid in self.settings.telegram_allowlist:
            try:
                await self._app.bot.send_message(chat_id=uid, text=text)
            except Exception as exc:
                log.warning("Failed Telegram push to %s: %s", uid, exc)

    async def stop(self) -> None:
        if not self._app:
            return
        try:
            if self._app.updater and self._app.updater.running:
                await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
        except Exception as exc:
            log.warning("Telegram shutdown error: %s", exc)
        self._app = None
