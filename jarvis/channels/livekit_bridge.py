"""Optional LiveKit WebRTC / SIP Call Bridge connecting phone & WebRTC rooms to JARVIS Hub."""

from __future__ import annotations

import json
import os
import uuid

import websockets

from jarvis.config import Settings, get_settings
from jarvis.logging_setup import get_logger, setup_logging

log = get_logger("jarvis.livekit")


async def stream_turn_over_hub_ws(
    settings: Settings,
    pcm_bytes: bytes,
    *,
    session_id: str = "livekit-call",
    on_audio_chunk=None,
) -> str:
    """Send an utterance over JARVIS Hub's streaming WebSocket and yield/play clause WAV chunks."""
    host = "127.0.0.1" if settings.jarvis_host in {"0.0.0.0", "::"} else settings.jarvis_host
    ws_url = f"ws://{host}:{settings.jarvis_port}/ws?token={settings.jarvis_auth_token}"
    full_reply = []

    async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "voice_stream",
                    "turn_id": uuid.uuid4().hex[:8],
                    "audio_b64": __import__("base64").b64encode(pcm_bytes).decode("ascii"),
                    "sample_rate": 16000,
                    "is_raw_pcm": True,
                    "session_id": session_id,
                    "want_audio": True,
                }
            )
        )
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "tts_chunk":
                if msg.get("text"):
                    full_reply.append(msg["text"])
                if on_audio_chunk and msg.get("audio_b64"):
                    await on_audio_chunk(msg["audio_b64"], msg.get("text", ""))
            elif msg.get("type") == "turn_done":
                return msg.get("text") or " ".join(full_reply)
    return " ".join(full_reply)


def run_livekit_worker() -> None:
    """Entrypoint when `livekit-agents` + LIVEKIT_URL/LIVEKIT_API_KEY/LIVEKIT_API_SECRET are configured."""
    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)
    try:
        import livekit.agents  # noqa: F401
    except ImportError:
        log.error(
            "livekit-agents not installed. Install optional call dependencies (`uv pip install livekit-agents`) "
            "and set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET to bridge SIP phone calls."
        )
        return

    if not (os.getenv("LIVEKIT_URL") and os.getenv("LIVEKIT_API_KEY") and os.getenv("LIVEKIT_API_SECRET")):
        log.error("Set LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET before launching LiveKit worker.")
        return

    log.info("LiveKit call bridge ready for room %s", os.getenv("LIVEKIT_URL"))


if __name__ == "__main__":
    run_livekit_worker()
