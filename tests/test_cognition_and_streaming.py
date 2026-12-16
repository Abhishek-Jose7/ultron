"""Tests for Milestone A (clause streaming & duplex WS) and Milestone B (vector, graph, & sleep cognition)."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from jarvis.config import Settings
from jarvis.hub.app import create_app
from jarvis.hub.brain import HybridBrain, _pop_clauses
from jarvis.hub.cognition import CognitiveBrain
from jarvis.hub.memory import MemoryStore
from jarvis.hub.registry import DeviceRegistry
from jarvis.hub.stt import pcm16_to_wav_bytes
from jarvis.hub.tools import build_tool_registry


def _cog_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        base_dir=tmp_path,
        jarvis_auth_token="cog-secret",
        offline_mode=True,
        enable_onnx_embedder=False,  # deterministic offline hash vectors in unit tests
        coding_workspace=str(tmp_path),
    )
    defaults.update(overrides)
    return Settings(**defaults).ensure_initialized()


def test_cognitive_decay_belief_overwrite_and_graph_hops(tmp_path: Path):
    s = _cog_settings(tmp_path)
    mem = MemoryStore(s.db_path)
    cog = CognitiveBrain(s, mem)

    # Record a low-importance vs high-importance episode about the same topic
    low_id = cog.record_episode("User mentioned testing python audio briefly", importance=2.0)
    high_id = cog.record_episode("User wants sub-second streaming voice python audio system", importance=9.0)

    # Age the low-importance episode back 10 days directly to verify recency decay + salience ranking
    with mem._connect() as conn:
        conn.execute(
            "UPDATE episodic_memories SET last_accessed_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
            (low_id,),
        )

    # Belief overwrite: updating a subject+key overwrites stale contradicted knowledge
    cog.learn_belief("desktop", "ram", "2GB")
    cog.learn_belief("desktop", "ram", "4GB")
    beliefs = mem.list_semantic_beliefs()
    assert len([b for b in beliefs if b["subject"] == "desktop" and b["key"] == "ram"]) == 1
    assert beliefs[0]["value"] == "4GB"

    # 2-hop associative graph
    cog.link_entities("user", "builds", "jarvis")
    cog.link_entities("jarvis", "uses", "cloudflare")

    recalled = cog.recall("streaming voice python audio jarvis", top_k=2)
    assert recalled["episodes"][0]["id"] == high_id
    # Access count incremented via spacing-effect reinforcement
    ep_after = [e for e in mem.list_episodic_memories() if e["id"] == high_id][0]
    assert ep_after["access_count"] == 1
    assert any(e["dst_entity"] == "cloudflare" for e in recalled["graph"])


@pytest.mark.asyncio
async def test_sleep_consolidation_distills_interactions_and_archives_stale(tmp_path: Path):
    s = _cog_settings(tmp_path)
    mem = MemoryStore(s.db_path)
    cog = CognitiveBrain(s, mem)

    # Insert raw unconsolidated interactions + one stale low-salience episode
    mem.store_interaction("My server location is Mumbai and remember I use Debian.", "Got it, noted.")
    stale_id = cog.record_episode("Throwaway chat test", importance=1.0)
    with mem._connect() as conn:
        conn.execute(
            "UPDATE episodic_memories SET created_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
            (stale_id,),
        )

    stats = await cog.consolidate_sleep_cycle()
    assert stats["processed"] == 1
    assert stats["episodes"] >= 1
    assert stats["beliefs"] >= 1
    assert stats["archived"] == 1

    # Cursor advances so re-running doesn't reprocess the same interaction
    stats2 = await cog.consolidate_sleep_cycle()
    assert stats2["processed"] == 0


def test_clause_chunker_splits_naturally():
    clauses, rem = _pop_clauses("First clause is ready now. Second clause starts")
    assert clauses == ["First clause is ready now."]
    assert rem == "Second clause starts"


@pytest.mark.asyncio
async def test_streaming_groq_clauses_yield_incrementally(tmp_path: Path):
    s = _cog_settings(tmp_path, groq_api_key="gsk_fake", offline_mode=False)
    mem = MemoryStore(s.db_path)
    cog = CognitiveBrain(s, mem)
    reg = DeviceRegistry()
    tools = build_tool_registry(s)
    brain = HybridBrain(s, mem, tools, reg, cognition=cog)

    async def _fake_stream():
        tokens = [
            "Checking ",
            "systems ",
            "right now. ",
            "Everything ",
            "is running ",
            "smoothly today.",
        ]
        for tok in tokens:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=tok, tool_calls=None))]
            )

    fake_groq = MagicMock()
    fake_groq.chat.completions.create = AsyncMock(return_value=_fake_stream())

    chunks = []
    with patch("groq.AsyncGroq", return_value=fake_groq):
        async for ch in brain.stream_clauses("Give me a quick status check", session_id="s-stream"):
            chunks.append(ch)

    clause_texts = [c.text for c in chunks if c.kind == "clause"]
    assert clause_texts == ["Checking systems right now.", "Everything is running smoothly today."]
    assert chunks[-1].kind == "done"


def test_ws_streaming_voice_interrupt_and_cognition_endpoints(tmp_path: Path):
    s = _cog_settings(tmp_path, vosk_model_path=r"c:\jarvis\models\vosk-small-en-in")
    app = create_app(s, enable_background=False)

    with TestClient(app) as client:
        # Test cognitive endpoints
        res_con = client.post("/api/cognition/consolidate", headers={"Authorization": "Bearer cog-secret"})
        assert res_con.status_code == 200 and res_con.json()["status"] == "ok"

        res_cog = client.get("/api/cognition", headers={"Authorization": "Bearer cog-secret"})
        assert res_cog.status_code == 200
        assert "beliefs" in res_cog.json() and "graph" in res_cog.json()

        # Test WebSocket chat_stream (fast-path clause + real WAV audio chunk) & interrupt
        with client.websocket_connect("/ws?token=cog-secret") as ws:
            ws.send_json(
                {
                    "type": "chat_stream",
                    "turn_id": "turn-1",
                    "message": "what time is it",
                    "session_id": "web",
                    "want_audio": True,
                }
            )
            events = []
            while True:
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "turn_done":
                    break

            tts_chunks = [e for e in events if e["type"] == "tts_chunk"]
            assert len(tts_chunks) == 1
            assert "It is " in tts_chunks[0]["text"]
            wav_bytes = base64.b64decode(tts_chunks[0]["audio_b64"])
            assert wav_bytes[:4] == b"RIFF"

            # Also verify voice_stream handles binary WAV audio cleanly offline via Vosk
            wav_in = pcm16_to_wav_bytes(b"\x00\x00" * 4000)
            ws.send_json(
                {
                    "type": "voice_stream",
                    "turn_id": "turn-2",
                    "audio_b64": base64.b64encode(wav_in).decode("ascii"),
                    "is_raw_pcm": False,
                    "want_audio": False,
                }
            )
            evs2 = []
            while True:
                ev = ws.receive_json()
                evs2.append(ev)
                if ev["type"] in {"turn_done", "interrupted"}:
                    break
            assert any(e["type"] == "transcript" for e in evs2)


def test_ws_streaming_error_recovery_never_hangs(tmp_path: Path):
    s = _cog_settings(tmp_path, vosk_model_path=str(tmp_path / "missing-vosk"))
    app = create_app(s, enable_background=False)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=cog-secret") as ws:
            wav_in = pcm16_to_wav_bytes(b"\x00\x00" * 1000)
            ws.send_json(
                {
                    "type": "voice_stream",
                    "turn_id": "turn-err",
                    "audio_b64": base64.b64encode(wav_in).decode("ascii"),
                    "is_raw_pcm": False,
                }
            )
            ev = ws.receive_json()
            assert ev["type"] == "turn_done"
            assert ev["engine"] == "error"
