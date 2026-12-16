"""Tests for Tier-0 fast-path safety, confirmation gates, Groq tool calling, and Ollama fallback."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ultron.config import Settings
from ultron.hub.brain import HybridBrain, _pop_clauses
from ultron.hub.memory import MemoryStore
from ultron.hub.registry import DeviceRegistry
from ultron.hub.tools import build_tool_registry
from ultron.hub.tts import sanitize_for_speech


class FakeNodeWS:
    def __init__(self, registry: DeviceRegistry):
        self.registry = registry
        self.calls = []

    async def send_json(self, payload: dict):
        if payload.get("type") == "rpc_request":
            self.calls.append((payload["action"], payload.get("params")))
            self.registry.complete_rpc(
                payload["req_id"],
                ok=True,
                result={"message": f"Executed {payload['action']}"},
            )


async def _make_brain(tmp_path: Path, *, groq_key: str = "", offline: bool = False):
    settings = Settings(
        base_dir=tmp_path,
        ultron_auth_token="test-token",
        groq_api_key=groq_key,
        offline_mode=offline,
        enable_onnx_embedder=False,
        coding_workspace=str(tmp_path),
    ).ensure_initialized()
    mem = MemoryStore(settings.db_path)
    reg = DeviceRegistry()
    ws = FakeNodeWS(reg)
    await reg.register(
        device_id="win-desk",
        name="Office PC",
        platform="win32",
        location="office",
        capabilities=["volume", "power", "apps", "sysinfo", "audio_out"],
        websocket=ws,
        kind="node",
    )
    tools = build_tool_registry(settings)
    brain = HybridBrain(settings, mem, tools, reg)
    return brain, settings, mem, ws


@pytest.mark.asyncio
async def test_fast_path_word_boundaries_and_precedence(tmp_path: Path):
    brain, settings, mem, ws = await _make_brain(tmp_path, offline=True)

    # Unmute must NOT trigger mute
    r_unmute = await brain.process_message("please unmute", source_device_id="win-desk")
    assert r_unmute.engine == "fast-path"
    assert ws.calls[-1][0] == "unmute"

    # Cancel shutdown must NOT trigger shutdown confirmation
    r_cancel = await brain.process_message("please cancel shutdown", source_device_id="win-desk")
    assert r_cancel.pending_confirmation is None
    assert ws.calls[-1][0] == "cancel_shutdown"

    # Substring traps ("this", "timer", "update") must NOT trigger hello/time/date fast-paths
    with patch("ultron.hub.brain.httpx.AsyncClient") as mock_client:
        mock_client.return_value.__aenter__.side_effect = ConnectionError("offline")
        r_trap = await brain.process_message("this timer needs an update", source_device_id="win-desk")
    assert r_trap.engine == "offline-degraded"

    # Exact time/date DO trigger fast-path
    r_time = await brain.process_message("Ultron, what's the time?", source_device_id="win-desk")
    assert r_time.engine == "fast-path"
    assert "It is " in r_time.text


@pytest.mark.asyncio
async def test_destructive_confirmation_flow(tmp_path: Path):
    brain, _, _, ws = await _make_brain(tmp_path, offline=True)

    r1 = await brain.process_message("shutdown", source_device_id="win-desk", session_id="s1")
    assert r1.pending_confirmation is not None
    assert not any(a == "shutdown_system" for a, _ in ws.calls)

    # Deny first
    r_no = await brain.process_message("no", source_device_id="win-desk", session_id="s1")
    assert "Cancelled" in r_no.text
    assert not any(a == "shutdown_system" for a, _ in ws.calls)

    # Trigger again and approve
    r2 = await brain.process_message("shutdown", source_device_id="win-desk", session_id="s1")
    assert r2.pending_confirmation is not None
    r_yes = await brain.process_message("yes", source_device_id="win-desk", session_id="s1")
    assert "Executed shutdown_system" in r_yes.text


@pytest.mark.asyncio
async def test_groq_tool_call_and_ollama_fallback(tmp_path: Path):
    brain, _, mem, _ = await _make_brain(tmp_path, groq_key="gsk_fake_key", offline=False)

    # 1. Mock Groq calling save_note then returning final text
    tc = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(
            name="save_note",
            arguments='{"title": "Groq Test", "content": "Groq tool calling works"}',
        ),
    )
    msg_step1 = SimpleNamespace(content="", tool_calls=[tc])
    msg_step2 = SimpleNamespace(content="Saved that note for you.", tool_calls=[])
    fake_groq_instance = MagicMock()
    fake_groq_instance.chat.completions.create = AsyncMock(
        side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=msg_step1)]),
            SimpleNamespace(choices=[SimpleNamespace(message=msg_step2)]),
        ]
    )

    with patch("groq.AsyncGroq", return_value=fake_groq_instance):
        resp = await brain.process_message("Remember that Groq tool calling works", session_id="g1")
    assert resp.engine.startswith("groq:")
    assert "Saved" in resp.text
    assert len(mem.search_notes("Groq Test")) == 1

    # 2. Simulate Groq network failure -> automatic fallback to Ollama
    failing_groq = MagicMock()
    failing_groq.chat.completions.create = AsyncMock(side_effect=RuntimeError("DNS failure"))

    fake_ollama_resp = MagicMock()
    fake_ollama_resp.status_code = 200
    fake_ollama_resp.raise_for_status = MagicMock()
    fake_ollama_resp.json.return_value = {"message": {"content": "Offline reply from gemma3:4b"}}

    fake_http = AsyncMock()
    fake_http.post = AsyncMock(return_value=fake_ollama_resp)

    with (
        patch("groq.AsyncGroq", return_value=failing_groq),
        patch("ultron.hub.brain.httpx.AsyncClient") as mock_http_cls,
    ):
        mock_http_cls.return_value.__aenter__.return_value = fake_http
        fb_resp = await brain.process_message("Explain gravity briefly", session_id="g1")

    assert fb_resp.engine.startswith("ollama:")
    assert "Offline reply from gemma3:4b" in fb_resp.text


@pytest.mark.asyncio
async def test_groq_model_fallback_and_think_stripping(tmp_path: Path):
    import httpx
    from groq import NotFoundError

    brain, _, _, _ = await _make_brain(tmp_path, groq_key="gsk_fake_key", offline=False)
    brain.settings.groq_model = "removed-model-xyz"

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp_404 = httpx.Response(404, request=req)
    not_found = NotFoundError("model_not_found", response=resp_404, body=None)

    ok_msg = SimpleNamespace(
        content="<think>internal reasoning here</think>Systems nominal, sir.",
        tool_calls=[],
    )
    fake_groq = MagicMock()
    fake_groq.chat.completions.create = AsyncMock(
        side_effect=[not_found, SimpleNamespace(choices=[SimpleNamespace(message=ok_msg)])]
    )

    with patch("groq.AsyncGroq", return_value=fake_groq):
        res = await brain.process_message("Run diagnostics", session_id="fb1")

    assert res.engine == "groq:openai/gpt-oss-20b"
    assert res.text == "Systems nominal, sir."


@pytest.mark.asyncio
async def test_fast_path_window_focus_tab_search_and_standby(tmp_path: Path):
    brain, _, _, ws = await _make_brain(tmp_path, groq_key="", offline=True)

    focus_res = await brain.process_message("navigate to chrome", source_device_id="win-desk", session_id="fp2")
    assert focus_res.engine == "fast-path"
    assert ws.calls[-1] == ("focus_window", {"target": "chrome"})

    tab_res = await brain.process_message(
        "search anime in the opened youtube tab", source_device_id="win-desk", session_id="fp2"
    )
    assert tab_res.engine == "fast-path"
    assert ws.calls[-1] == ("search_in_tab", {"query": "anime", "site": "youtube"})

    sleep_res = await brain.process_message("That's all. You can sleep.", source_device_id="win-desk", session_id="fp2")
    assert sleep_res.engine == "fast-path"
    assert sleep_res.tool_calls == [{"tool": "standby", "args": {}}]
    assert "standing by" in sleep_res.text.lower()

    win_res = await brain.process_message("list open windows", source_device_id="win-desk", session_id="fp2")
    assert win_res.engine == "fast-path"
    assert ws.calls[-1][0] == "desktop_action"
    assert ws.calls[-1][1]["action"] == "list_windows"

    tabs_res = await brain.process_message("list browser tabs", source_device_id="win-desk", session_id="fp2")
    assert tabs_res.engine == "fast-path"
    assert ws.calls[-1][0] == "browser_action"
    assert ws.calls[-1][1]["action"] == "list_tabs"


@pytest.mark.asyncio
async def test_browser_use_and_desktop_use_tool_dispatch(tmp_path: Path):
    brain, _, _, ws = await _make_brain(tmp_path, groq_key="", offline=True)
    ctx = brain._make_ctx(source_device_id="win-desk", session_id="bd1", channel="cli")

    r_browser = await brain.tools.invoke(
        "browser_use",
        {"action": "click", "element_id": 4},
        ctx,
        confirmed=False,
    )
    assert r_browser["ok"] is True
    assert ws.calls[-1][0] == "browser_action"
    assert ws.calls[-1][1]["action"] == "click"
    assert ws.calls[-1][1]["params"]["element_id"] == 4

    r_desktop = await brain.tools.invoke(
        "desktop_use",
        {"action": "press_keys", "keys": "ctrl+v"},
        ctx,
        confirmed=False,
    )
    assert r_desktop["ok"] is True
    assert ws.calls[-1][0] == "desktop_action"
    assert ws.calls[-1][1]["action"] == "press_keys"
    assert ws.calls[-1][1]["params"]["keys"] == "ctrl+v"

    # Instant fast-paths: greeting, close YouTube tab, switch tab, scroll, Virtual Desktop navigation
    hi_res = await brain.process_message("Hello Ultron", source_device_id="win-desk", session_id="fp3")
    assert hi_res.engine == "fast-path"
    assert "directive" in hi_res.text.lower()

    close_yt = await brain.process_message("close youtube", source_device_id="win-desk", session_id="fp3")
    assert close_yt.engine == "fast-path"
    assert ws.calls[-1] == ("browser_action", {"action": "close_tab", "params": {"query": "youtube"}})

    sw_tab = await brain.process_message("switch to github tab", source_device_id="win-desk", session_id="fp3")
    assert sw_tab.engine == "fast-path"
    assert ws.calls[-1] == ("browser_action", {"action": "switch_tab", "params": {"query": "github"}})

    scr = await brain.process_message("scroll down", source_device_id="win-desk", session_id="fp3")
    assert scr.engine == "fast-path"
    assert ws.calls[-1][0] == "desktop_action" and ws.calls[-1][1]["action"] == "scroll_ui"

    vd = await brain.process_message("go to the other desktop", source_device_id="win-desk", session_id="fp3")
    assert vd.engine == "fast-path"
    assert ws.calls[-1][0] == "desktop_action" and ws.calls[-1][1]["action"] == "switch_desktop"

    vd2 = await brain.process_message("switch to desktop 2", source_device_id="win-desk", session_id="fp3")
    assert vd2.engine == "fast-path"
    assert ws.calls[-1][1]["params"]["desktop_index"] == 2


@pytest.mark.asyncio
async def test_intent_schema_pruning_rate_limit_rotation_and_cloud_failover(tmp_path: Path):
    import json

    import httpx
    from groq import RateLimitError

    brain, settings, _, _ = await _make_brain(tmp_path, groq_key="gsk_k1,gsk_k2", offline=False)
    assert settings.groq_key_list == ["gsk_k1", "gsk_k2"]
    assert settings.primary_groq_key == "gsk_k1"

    # 1. Tool pruning reduces YouTube/browser schemas from 37 tools (~4119 tokens) down to <= 6 tools
    full_schemas = brain.tools.schemas(offline_only=False, include_coding=True)
    yt_schemas = brain._select_schemas("play the first video on youtube")
    assert len(full_schemas) >= 30
    assert len(yt_schemas) <= 6
    assert len(json.dumps(yt_schemas)) < len(json.dumps(full_schemas)) * 0.45

    # 2. 429 RateLimitError rotates across keys first (gsk_k1 -> gsk_k2), then models (qwen/qwen3.8-27b)
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    rl_err = RateLimitError("rate_limit_exceeded", response=httpx.Response(429, request=req), body=None)
    ok_msg = SimpleNamespace(content="Playing the first video.", tool_calls=[])

    created_keys: list[str] = []

    def _groq_factory(*, api_key: str, timeout: float = 25.0):
        created_keys.append(api_key)
        inst = MagicMock()
        if api_key == "gsk_k1":
            inst.chat.completions.create = AsyncMock(
                side_effect=[rl_err, SimpleNamespace(choices=[SimpleNamespace(message=ok_msg)])]
            )
        else:
            inst.chat.completions.create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=ok_msg)]))
        return inst

    with patch("groq.AsyncGroq", side_effect=_groq_factory):
        res = await brain.process_message("Explain black holes briefly", session_id="rl1")
    assert res.engine == "groq:openai/gpt-oss-20b"
    assert created_keys == ["gsk_k1", "gsk_k2"]
    assert "Playing" in res.text

    # Turn 2 rotates round-robin to start on gsk_k2 directly & skips cooled-down (gsk_k1, gpt-oss-20b), falling over to qwen
    all_20b_rl_calls: list[tuple[str, str]] = []

    def _groq_model_failover(*, api_key: str, timeout: float = 25.0):
        inst = MagicMock()

        async def _create(**kwargs):
            all_20b_rl_calls.append((api_key, kwargs["model"]))
            if kwargs["model"] == "openai/gpt-oss-20b":
                raise rl_err
            return SimpleNamespace(choices=[SimpleNamespace(message=ok_msg)])

        inst.chat.completions.create = _create
        return inst

    with patch("groq.AsyncGroq", side_effect=_groq_model_failover):
        res_m = await brain.process_message("Explain neutron stars", session_id="rl1b")
    assert res_m.engine == "groq:qwen/qwen3.8-27b"
    assert all_20b_rl_calls[0][0] == "gsk_k2"
    assert ("gsk_k1", "openai/gpt-oss-20b") not in all_20b_rl_calls

    # 3. Exhausted Groq rate limits fall over automatically to free backup cloud (Cerebras/Gemini)
    settings.cerebras_api_key = "csk_test"
    all_rl = MagicMock()
    all_rl.chat.completions.create = AsyncMock(side_effect=rl_err)
    cloud_resp = MagicMock()
    cloud_resp.raise_for_status = MagicMock()
    cloud_resp.json.return_value = {"choices": [{"message": {"content": "Answered via Cerebras backup."}}]}
    fake_http = AsyncMock()
    fake_http.post = AsyncMock(return_value=cloud_resp)

    with (
        patch("groq.AsyncGroq", return_value=all_rl),
        patch("ultron.hub.brain.httpx.AsyncClient") as mock_http_cls,
    ):
        mock_http_cls.return_value.__aenter__.return_value = fake_http
        res2 = await brain.process_message("Tell me a joke", session_id="rl2")
    assert res2.engine.startswith("cerebras:")
    assert "Cerebras" in res2.text


@pytest.mark.asyncio
async def test_youtube_autoplay_fastpath_and_natural_speech_chunking(tmp_path: Path):
    brain, _, _, ws = await _make_brain(tmp_path, groq_key="", offline=True)

    yt_play = await brain.process_message(
        "open yt and play a vid on how to make a christmas tree",
        source_device_id="win-desk",
        session_id="yt-play",
    )
    assert yt_play.engine == "fast-path"
    assert ws.calls[-1] == (
        "search_in_tab",
        {"query": "how to make a christmas tree", "site": "youtube", "autoplay": True},
    )

    yt_vid = await brain.process_message(
        "play a video about origami on youtube",
        source_device_id="win-desk",
        session_id="yt-play",
    )
    assert yt_vid.engine == "fast-path"
    assert ws.calls[-1] == ("search_in_tab", {"query": "origami", "site": "youtube", "autoplay": True})

    yt_open = await brain.process_message("open yt", source_device_id="win-desk", session_id="yt-play")
    assert yt_open.engine == "fast-path"
    assert ws.calls[-1] == ("open_url", {"url": "https://www.youtube.com"})

    clauses, rem = _pop_clauses("1. Gather pine cones carefully. 2. Decorate the tree.")
    assert clauses == ["1. Gather pine cones carefully."]
    assert rem == "2. Decorate the tree."

    spoken = sanitize_for_speech("1. Gather pine cones\n2. Assemble the tree --- neatly")
    assert spoken == "Gather pine cones Assemble the tree neatly"


@pytest.mark.asyncio
async def test_antigravity_cross_window_dictation_and_type_in_window(tmp_path: Path):
    brain, _, _, ws = await _make_brain(tmp_path, groq_key="", offline=True)

    d1 = await brain.process_message(
        "open antigravity and let me dictate a prompt",
        source_device_id="win-desk",
        session_id="dict1",
    )
    assert d1.engine == "fast-path"
    assert ws.calls[-1] == ("start_dictation", {"target_window": "antigravity", "auto_enter": True})

    d2 = await brain.process_message(
        "navigate to antigravity and type what i dictate without enter",
        source_device_id="win-desk",
        session_id="dict1",
    )
    assert d2.engine == "fast-path"
    assert ws.calls[-1] == ("start_dictation", {"target_window": "antigravity", "auto_enter": False})

    d3 = await brain.process_message(
        "dictate a prompt into notepad",
        source_device_id="win-desk",
        session_id="dict1",
    )
    assert d3.engine == "fast-path"
    assert ws.calls[-1] == ("start_dictation", {"target_window": "notepad", "auto_enter": True})

    t1 = await brain.process_message(
        "open antigravity and type Fix the login timeout bug and press enter",
        source_device_id="win-desk",
        session_id="dict1",
    )
    assert t1.engine == "fast-path"
    assert ws.calls[-1] == (
        "desktop_action",
        {
            "action": "type_in_window",
            "params": {
                "target_window": "antigravity",
                "target": "antigravity",
                "text": "Fix the login timeout bug",
                "op": "focus",
                "press_enter": True,
                "button": "left",
                "clicks": 1,
            },
        },
    )

    t2 = await brain.process_message(
        "tell antigravity to inspect the database schema",
        source_device_id="win-desk",
        session_id="dict1",
    )
    assert t2.engine == "fast-path"
    assert ws.calls[-1][0] == "desktop_action"
    assert ws.calls[-1][1]["action"] == "type_in_window"
    assert ws.calls[-1][1]["params"]["target_window"] == "antigravity"
    assert ws.calls[-1][1]["params"]["text"] == "inspect the database schema"
    assert ws.calls[-1][1]["params"]["press_enter"] is True

    o1 = await brain.process_message("open antigravity", source_device_id="win-desk", session_id="dict1")
    assert o1.engine == "fast-path"
    assert ws.calls[-1] == ("open_app", {"app_name": "antigravity"})

