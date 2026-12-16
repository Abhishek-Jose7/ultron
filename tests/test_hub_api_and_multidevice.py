"""Tests for FastAPI Hub auth, PWA static serving, WebSocket device RPC, and WhatsApp bridge."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ultron.config import Settings
from ultron.hub.app import create_app


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=tmp_path,
        ultron_auth_token="super-secret-token",
        offline_mode=True,
        whatsapp_verify_token="wa-verify-123",
        whatsapp_allowed_numbers="+15551234567",
        coding_workspace=str(tmp_path),
    ).ensure_initialized()


def test_hub_auth_and_pwa_routes(tmp_path: Path):
    app = create_app(_test_settings(tmp_path), enable_background=False)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200
        assert client.get("/api/status").status_code == 401

        res = client.get("/api/status", headers={"Authorization": "Bearer super-secret-token"})
        assert res.status_code == 200
        assert res.json()["offline_mode"] is True

        chat = client.post(
            "/api/chat",
            headers={"Authorization": "Bearer super-secret-token"},
            json={"message": "what time is it", "device_id": "phone"},
        )
        assert chat.status_code == 200
        assert chat.json()["engine"] == "fast-path"
        assert "It is " in chat.json()["text"]


def test_websocket_node_registration_and_whatsapp_bridge(tmp_path: Path):
    app = create_app(_test_settings(tmp_path), enable_background=False)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=super-secret-token") as ws:
            ws.send_json(
                {
                    "type": "register",
                    "device_id": "living-room-pi",
                    "name": "Living Room Pi",
                    "platform": "linux",
                    "location": "living-room",
                    "capabilities": ["audio_in", "audio_out", "volume"],
                    "kind": "node",
                }
            )
            reg_ack = ws.receive_json()
            assert reg_ack["type"] == "registered"

            devs = client.get(
                "/api/devices", headers={"Authorization": "Bearer super-secret-token"}
            ).json()["devices"]
            assert any(d["device_id"] == "living-room-pi" for d in devs)

        # WhatsApp webhook verification & bridge payload
        verify = client.get(
            "/webhooks/whatsapp",
            params={"hub.mode": "subscribe", "hub.verify_token": "wa-verify-123", "hub.challenge": "999"},
        )
        assert verify.status_code == 200 and verify.text == "999"

        blocked = client.post(
            "/webhooks/whatsapp",
            json={"sender": "+19990000000", "text": "what time is it"},
        )
        assert blocked.json()["status"] == "ignored"

        allowed = client.post(
            "/webhooks/whatsapp",
            json={"sender": "+15551234567", "text": "what time is it"},
        )
        assert allowed.json()["status"] == "ok"
        assert "It is " in allowed.json()["reply"]


def test_hub_scheduler_and_mcp_server_import(tmp_path: Path):
    import asyncio

    from ultron.hub.memory import MemoryStore
    from ultron.hub.scheduler import ReminderScheduler
    from ultron.mcp.server import mcp

    assert mcp.name == "ultron-hub"

    mem = MemoryStore(tmp_path / "sched.db")
    mem.add_reminder("Standup Alert", "2000-01-01T09:00:00")
    fired = []

    async def on_due(rem):
        fired.append(rem["title"])

    sched = ReminderScheduler(mem, on_due)
    count = asyncio.run(sched.check_once())
    assert count == 1
    assert fired == ["Standup Alert"]
    # Second check must not re-fire already notified reminder
    assert asyncio.run(sched.check_once()) == 0


def test_hub_url_resolution(tmp_path: Path):
    local_cfg = Settings(_env_file=None, base_dir=tmp_path, ultron_host="0.0.0.0", ultron_port=8420)
    assert local_cfg.resolved_hub_http_url == "http://127.0.0.1:8420"
    assert local_cfg.resolved_hub_ws_url == "ws://127.0.0.1:8420/ws"

    edge_https = Settings(_env_file=None, base_dir=tmp_path, ultron_hub_url="https://ultron-edge-hub.example.workers.dev/")
    assert edge_https.resolved_hub_http_url == "https://ultron-edge-hub.example.workers.dev"
    assert edge_https.resolved_hub_ws_url == "wss://ultron-edge-hub.example.workers.dev/ws"

    edge_wss = Settings(_env_file=None, base_dir=tmp_path, ultron_hub_url="wss://ultron-edge-hub.example.workers.dev/ws")
    assert edge_wss.resolved_hub_http_url == "https://ultron-edge-hub.example.workers.dev"
    assert edge_wss.resolved_hub_ws_url == "wss://ultron-edge-hub.example.workers.dev/ws"

    lan_ws = Settings(_env_file=None, base_dir=tmp_path, ultron_hub_url="ws://192.168.1.50:8420/ws/")
    assert lan_ws.resolved_hub_http_url == "http://192.168.1.50:8420"
    assert lan_ws.resolved_hub_ws_url == "ws://192.168.1.50:8420/ws"
