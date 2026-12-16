"""Tests for offline Vosk STT, thread-safe offline TTS, and Windows/POSIX OS adapter."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ultron.config import Settings
from ultron.hub.stt import HybridSTT, pcm16_to_wav_bytes
from ultron.hub.tts import HybridTTS
from ultron.node.adapters import build_platform_adapter


@pytest.mark.asyncio
async def test_offline_vosk_stt_and_tts(tmp_path: Path):
    vosk_model_dir = Path(r"c:\jarvis\models\vosk-small-en-in")
    settings = Settings(
        base_dir=tmp_path,
        ultron_auth_token="tok",
        offline_mode=True,
        vosk_model_path=str(vosk_model_dir),
    ).ensure_initialized()

    # Verify offline Vosk transcription path runs cleanly without crashing on 0.5s silence PCM
    if vosk_model_dir.exists():
        stt = HybridSTT(settings)
        silence_pcm = b"\x00\x00" * 8000
        res = await stt.transcribe(silence_pcm, is_raw_pcm=True)
        assert res["engine"] == "vosk-offline"
        assert isinstance(res["text"], str)

    # Verify single-thread SAPI5/pyttsx3 worker synthesizes WAV repeatedly without hanging
    tts = HybridTTS(settings)
    if sys.platform == "win32":
        wav1 = await tts.synthesize_wav("System online.")
        wav2 = await tts.synthesize_wav("Second test phrase.")
        assert wav1 and wav1[:4] == b"RIFF"
        assert wav2 and wav2[:4] == b"RIFF"


def test_platform_adapter_sysinfo_and_volume(tmp_path: Path):
    adapter = build_platform_adapter(tmp_path)
    info = adapter.get_system_info()
    assert "cpu_percent" in info
    assert "memory_percent" in info

    wav = pcm16_to_wav_bytes(b"\x00\x00" * 100)
    assert wav[:4] == b"RIFF"

    if sys.platform == "win32":
        # Verify pycaw volume read works cleanly (no missing get_volume bug!)
        vol = adapter.get_volume()
        assert 0 <= vol <= 100


def test_select_best_input_device_skips_virtual_droidcam():
    from unittest.mock import patch

    from ultron.node.voice_loop import select_best_input_device

    fake_devs = [
        {"name": "Microsoft Sound Mapper - Input", "max_input_channels": 2, "hostapi": 0},
        {"name": "Microphone (DroidCam Audio)", "max_input_channels": 2, "hostapi": 0},
        {"name": "Microphone Array (Senary Audio)", "max_input_channels": 2, "hostapi": 0},
    ]
    fake_apis = [{"name": "MME"}]
    with (
        patch("sounddevice.query_devices", return_value=fake_devs),
        patch("sounddevice.query_hostapis", return_value=fake_apis),
        patch("sounddevice.default", SimpleNamespace(device=[1, 3])),
    ):
        chosen = select_best_input_device("")
        assert chosen == 2


def test_widget_bridge_imports_and_modes():
    from ultron.widget.hud import WidgetBridge

    b = WidgetBridge("http://127.0.0.1:8765", "tok")
    assert b.set_mode("orb") == {"ok": False}


def test_sanitize_for_speech_strips_urls_and_markdown():
    from ultron.hub.tts import sanitize_for_speech

    raw = "Opened **YouTube** at https://www.youtube.com/results?search_query=anime for `test`.\n---\n- multi-device link | ok"
    cleaned = sanitize_for_speech(raw)
    assert "https://" not in cleaned
    assert "**" not in cleaned
    assert "---" not in cleaned
    assert "|" not in cleaned
    assert "multi-device" in cleaned
    assert "`" not in cleaned
    assert "youtube.com" in cleaned.lower()


def test_windows_adapter_open_url_friendly_name(tmp_path):
    from unittest.mock import patch

    from ultron.node.adapters.windows import WindowsAdapter

    adapter = WindowsAdapter(tmp_path)
    with patch("webbrowser.open_new_tab", return_value=True) as mocked_open:
        res = adapter.open_url("https://www.youtube.com")

    mocked_open.assert_called_once_with("https://www.youtube.com")
    assert res == "Opened YouTube."
    assert "https://" not in res


def test_piper_offline_voice_synthesis_if_present(tmp_path):
    repo_root = Path(__file__).resolve().parent.parent
    onnx = repo_root / "models" / "piper" / "en_GB-alan-medium.onnx"
    if not onnx.exists():
        return

    settings = Settings(
        base_dir=repo_root,
        ultron_auth_token="tok",
        offline_mode=True,
        tts_engine="piper",
        piper_voice="en_GB-alan-medium",
    )
    tts = HybridTTS(settings)
    voice = tts._get_piper()
    assert voice is not None
    wav = tts._piper_synthesize(voice, "Systems nominal.")
    assert wav[:4] == b"RIFF"
    assert len(wav) > 1000


def test_win32_window_shape_safe_without_hwnd():
    from ultron.widget.hud import _apply_win32_window_shape

    # Safe no-op when no pywebview window handle exists
    _apply_win32_window_shape("orb")
    _apply_win32_window_shape("hud")


def test_browser_controller_real_chrome_headless_interaction(tmp_path):
    import http.server
    import threading

    from ultron.node.browser import BrowserController

    html = """<!doctype html><html><head><title>Ultron Test App</title></head>
    <body>
      <h1>Welcome Home</h1>
      <input id="q" placeholder="Search items" type="text" />
      <button id="go" onclick="document.getElementById('out').innerText='Submitted: ' + document.getElementById('q').value">Go</button>
      <a href="/second">Second Page</a>
      <div id="out">Idle</div>
    </body></html>"""
    html2 = "<!doctype html><html><head><title>Second Tab</title></head><body><p>Page Two Body</p></body></html>"

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = html2 if self.path.startswith("/second") else html
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, fmt, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    ctrl = BrowserController(tmp_path / "chrome_prof", headless=True)
    try:
        res1 = ctrl.dispatch("open", {"url": f"http://127.0.0.1:{port}/"})
        assert res1["title"] == "Ultron Test App"
        elems = res1["elements"]
        input_el = next(e for e in elems if "input" in e["kind"])
        btn_el = next(e for e in elems if e["label"] == "Go")

        res2 = ctrl.dispatch("type", {"element_id": input_el["id"], "text": "anime"})
        btn_el2 = next(e for e in res2["elements"] if e["label"] == "Go")
        res3 = ctrl.dispatch("click", {"element_id": btn_el2["id"]})
        assert "Submitted: anime" in res3["text"]

        res4 = ctrl.dispatch("new_tab", {"url": f"http://127.0.0.1:{port}/second"})
        assert res4["title"] == "Second Tab"
        assert len(res4["tabs"]) == 2

        res5 = ctrl.dispatch("switch_tab", {"query": "Ultron Test App"})
        assert res5["title"] == "Ultron Test App"

        res6 = ctrl.dispatch("close_tab", {})
        assert len(res6["tabs"]) == 1
        assert btn_el["id"] >= 1
    finally:
        ctrl.close()
        srv.shutdown()


def test_desktop_controller_safety_and_mocked_actions():
    from unittest.mock import patch

    from ultron.node.desktop import DesktopController

    dc = DesktopController()
    dc._elements = {1: {"id": 1, "type": "Button", "name": "Play", "x": 420, "y": 310}}

    try:
        dc.dispatch("press_keys", {"keys": "ctrl+alt+del"})
        assert False, "Expected ctrl+alt+del to be blocked"
    except PermissionError:
        pass

    with (
        patch("pyautogui.click") as m_click,
        patch("pyautogui.press") as m_press,
        patch("pyautogui.scroll") as m_scroll,
        patch("pyautogui.hotkey") as m_hotkey,
        patch("pyperclip.copy") as m_copy,
    ):
        c_res = dc.dispatch("click_ui", {"element_id": 1})
        assert "Play" in c_res["message"]
        m_click.assert_called_once()

        t_res = dc.dispatch("type_text", {"text": "hello world", "press_enter": True})
        assert "Typed 11 character" in t_res["message"]
        m_copy.assert_called_with("hello world")
        m_press.assert_called_with("enter")

        dc.dispatch("press_keys", {"keys": "ctrl+c"})
        m_hotkey.assert_any_call("ctrl", "c")

        dc.dispatch("scroll_ui", {"direction": "down", "notches": 4, "x": 200, "y": 200})
        m_scroll.assert_called_once_with(-480, x=200, y=200)

    # Safe inspect_screen even when headless / no foreground window
    snap = dc.inspect_screen()
    assert "Active Window:" in snap["message"]


@pytest.mark.asyncio
async def test_stt_silence_gate_and_whisper_phantom_filter(tmp_path: Path):
    from ultron.hub.stt import is_likely_whisper_phantom

    settings = Settings(
        base_dir=tmp_path,
        ultron_auth_token="tok",
        groq_api_key="gsk_fake",
        offline_mode=False,
    ).ensure_initialized()
    stt = HybridSTT(settings)

    # Pure silence skips Groq STT completely without hallucinating "Thank you."
    silence_res = await stt.transcribe(b"\x00\x00" * 16000, is_raw_pcm=True)
    assert silence_res["engine"] == "silence-gate"
    assert silence_res["text"] == ""

    assert is_likely_whisper_phantom("Thank you.", rms=95.0, peak=420, max_seg_dur=29.9, wav_dur=1.0) is True
    assert is_likely_whisper_phantom("Thank you.", rms=340.0, peak=2800, max_seg_dur=1.1, wav_dur=1.4) is False


def test_desktop_virtual_desktop_and_existing_chrome_close_tab():
    from unittest.mock import patch

    from ultron.node.desktop import DesktopController

    dc = DesktopController()
    with (
        patch("ultron.node.desktop.get_virtual_desktop_info", return_value=(2, 1)),
        patch("pyautogui.hotkey") as m_hotkey,
    ):
        res_other = dc.dispatch("switch_desktop", {"direction": "other"})
        assert "Desktop 2" in res_other["message"]
        m_hotkey.assert_called_with("win", "ctrl", "right")

        res_prev = dc.dispatch("switch_desktop", {"direction": "prev"})
        assert "previous desktop" in res_prev["message"].lower()
        m_hotkey.assert_called_with("win", "ctrl", "left")

    with (
        patch("ultron.node.desktop.bring_hwnd_to_front"),
        patch.object(
            dc,
            "_enumerate_browser_tabs_uia",
            return_value=[{"index": 0, "title": "YouTube - Anime", "x": 150, "y": 24}],
        ),
        patch("pyautogui.click") as m_click,
        patch("pyautogui.hotkey") as m_hotkey,
    ):
        c_res = dc.native_browser_action(12345, "close_tab", {"query": "youtube"})
        assert "Closed" in c_res["message"]
        m_click.assert_called_once_with(150, 24)
        m_hotkey.assert_called_with("ctrl", "w")


def test_win32_window_shape_clips_centered_circle_for_non_square_hwnd():
    from unittest.mock import patch

    from ultron.widget.hud import _apply_win32_window_shape

    if sys.platform != "win32":
        return

    with (
        patch("ultron.widget.hud._find_widget_hwnd", return_value=99999),
        patch("win32gui.GetWindowRect", return_value=(100, 100, 393, 359)),
        patch("win32gui.EnumChildWindows"),
        patch("ctypes.windll.gdi32.CreateEllipticRgn", return_value=1) as m_ellipse,
        patch("ctypes.windll.user32.SetWindowRgn", return_value=1),
    ):
        _apply_win32_window_shape("orb")
        # Window size (293, 259) -> centered circle d=251 inside box (21, 4, 272, 255)
        m_ellipse.assert_called_once_with(21, 4, 272, 255)


def test_widget_single_instance_control_and_local_listen(tmp_path: Path):
    import time
    from unittest.mock import MagicMock

    from ultron.widget.hud import WidgetBridge, _start_control_server, try_activate_existing_instance

    listened = []
    bridge = WidgetBridge("https://example.workers.dev", "tok", on_listen=lambda: listened.append(True) or True)
    assert bridge.trigger_node_listen() == {"ok": True, "local": True}
    assert listened == [True]

    fake_win = MagicMock()
    fake_win.native = None
    bridge.attach(fake_win)
    port_file = tmp_path / "widget_ctrl.port"
    srv, stop_ev = _start_control_server(bridge, port_file)
    try:
        assert try_activate_existing_instance(port_file, command="ACTIVATE") is True
        time.sleep(0.05)
        fake_win.show.assert_called()
        assert len(listened) >= 2
    finally:
        stop_ev.set()
        if srv is not None:
            srv.close()


@pytest.mark.asyncio
async def test_desktop_type_in_window_and_node_dictation(tmp_path: Path):
    from unittest.mock import AsyncMock, MagicMock, patch

    from ultron.node.client import DeviceNodeClient
    from ultron.node.desktop import DesktopController
    from ultron.node.voice_loop import VoiceLoop

    dc = DesktopController()
    with (
        patch("ultron.node.desktop.find_window", return_value=(777, "jarvis - Antigravity IDE")),
        patch("ultron.node.desktop.bring_hwnd_to_front") as m_front,
        patch.object(dc, "_ensure_editable_focus") as m_focus,
        patch("pyperclip.paste", return_value="previous clip"),
        patch("pyperclip.copy") as m_copy,
        patch("pyautogui.hotkey") as m_hotkey,
        patch("pyautogui.press") as m_press,
    ):
        res = dc.dispatch(
            "type_in_window",
            {"target_window": "antigravity", "text": "Fix the login timeout bug", "press_enter": True},
        )
        assert res["entered"] is True
        assert "Antigravity" in res["message"]
        m_front.assert_called_once_with(777)
        m_focus.assert_called_once_with(777)
        assert m_copy.call_args_list[0].args == ("Fix the login timeout bug",)
        assert m_copy.call_args_list[-1].args == ("previous clip",)
        m_hotkey.assert_any_call("ctrl", "v")
        m_press.assert_called_with("enter")

    settings = Settings(
        base_dir=tmp_path,
        ultron_auth_token="tok",
        groq_api_key="",
        offline_mode=True,
    ).ensure_initialized()
    node = DeviceNodeClient(settings, enable_voice=False)
    vl = VoiceLoop(settings, AsyncMock(), on_dictation=node._on_dictation)
    vl.start_dictation(target_window="antigravity", auto_enter=True)
    assert vl._dictation_pending == {"target_window": "antigravity", "auto_enter": True}

    node.local_stt = MagicMock()
    node.local_stt.transcribe = AsyncMock(return_value={"text": "Refactor the auth middleware", "engine": "mock-stt"})
    node.adapter = MagicMock()
    node.adapter.desktop_action = MagicMock(return_value={"message": "Typed prompt into Antigravity IDE and pressed Enter."})

    await node._on_dictation(b"\x10\x00" * 8000, "antigravity", True)
    node.adapter.desktop_action.assert_called_once_with(
        "type_in_window",
        {"target_window": "antigravity", "text": "Refactor the auth middleware", "press_enter": True},
    )

