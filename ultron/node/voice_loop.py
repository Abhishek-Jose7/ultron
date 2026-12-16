"""Interruptible streaming audio playback and VoiceLoop with pre-roll buffer, 12s follow-up, and barge-in."""

from __future__ import annotations

import asyncio
import io
import json
import queue
import threading
import time
import wave
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Optional

import numpy as np

from ultron.config import Settings
from ultron.logging_setup import get_logger

log = get_logger("ultron.voice_loop")

_VIRTUAL_MIC_SKIP = ("droidcam", "stereo mix", "vb-audio", "cable output", "midi", "sound mapper")


def select_best_input_device(preferred: str = "") -> Optional[int]:
    """Select the best non-virtual microphone index (avoids dead virtual mics like DroidCam)."""
    import sounddevice as sd

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    if preferred.strip():
        pref = preferred.strip()
        if pref.isdigit():
            idx = int(pref)
            if 0 <= idx < len(devices) and devices[idx]["max_input_channels"] > 0:
                return idx
        low = pref.lower()
        for idx, d in enumerate(devices):
            if d["max_input_channels"] > 0 and low in d["name"].lower():
                return idx

    def _rank(idx: int, d: dict[str, Any]) -> tuple[int, int]:
        name = d["name"].lower()
        api_name = hostapis[d["hostapi"]]["name"].lower()
        if any(skip in name for skip in _VIRTUAL_MIC_SKIP):
            return (-10, 0)
        score = 0
        if "microphone array" in name:
            score += 50
        elif "microphone" in name or "headset" in name:
            score += 30
        if "mme" in api_name:
            score += 10
        elif "directsound" in api_name:
            score += 8
        elif "wasapi" in api_name:
            score += 4
        return (score, -idx)

    candidates = [(idx, d) for idx, d in enumerate(devices) if d["max_input_channels"] > 0]
    if not candidates:
        return None

    default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
    if isinstance(default_in, int) and 0 <= default_in < len(devices):
        def_name = devices[default_in]["name"].lower()
        if not any(skip in def_name for skip in _VIRTUAL_MIC_SKIP):
            return default_in

    best_idx, _ = max(candidates, key=lambda pair: _rank(pair[0], pair[1]))
    return best_idx


def play_wav_bytes_sync(wav_bytes: bytes) -> None:
    if not wav_bytes:
        return
    import sounddevice as sd

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        frames = wf.readframes(wf.getnframes())
    arr = np.frombuffer(frames, dtype=np.int16)
    if channels > 1:
        arr = arr.reshape(-1, channels)
    sd.play(arr, samplerate=rate, blocking=True)


class InterruptibleAudioPlayer:
    """Plays streamed TTS WAV clauses sequentially on a worker thread and supports instant barge-in stop."""

    def __init__(self, on_speaking_change: Optional[Callable[[bool], None]] = None):
        self._q: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._on_speaking_change = on_speaking_change
        self._stop_event = threading.Event()
        self._playing = False
        self._thread = threading.Thread(target=self._run, name="ultron-audio-player", daemon=True)
        self._thread.start()

    @property
    def is_playing(self) -> bool:
        return self._playing

    def enqueue(self, wav_bytes: bytes) -> None:
        if wav_bytes:
            self._stop_event.clear()
            self._q.put(wav_bytes)

    def interrupt(self) -> None:
        self._stop_event.set()
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass

    def close(self) -> None:
        self.interrupt()
        self._q.put(None)

    def _run(self) -> None:
        import sounddevice as sd

        while True:
            wav_bytes = self._q.get()
            if wav_bytes is None:
                break
            if self._stop_event.is_set():
                continue

            self._playing = True
            if self._on_speaking_change:
                self._on_speaking_change(True)
            try:
                with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                    rate = wf.getframerate()
                    channels = wf.getnchannels()
                    frames = wf.readframes(wf.getnframes())
                arr = np.frombuffer(frames, dtype=np.int16)
                if channels > 1:
                    arr = arr.reshape(-1, channels)

                sd.play(arr, samplerate=rate, blocking=False)
                stream = sd.get_stream()
                while stream.active:
                    if self._stop_event.is_set():
                        sd.stop()
                        break
                    time.sleep(0.03)
            except Exception as exc:
                log.warning("Streaming audio playback error: %s", exc)
            finally:
                if self._q.empty() or self._stop_event.is_set():
                    self._playing = False
                    if self._on_speaking_change:
                        self._on_speaking_change(False)


class VoiceLoop:
    """Captures 16kHz audio with 1.2s pre-roll, wake word + 12s conversation follow-up, and barge-in."""

    SAMPLE_RATE = 16000
    FRAME_SAMPLES = 1280  # 80ms frames
    FOLLOWUP_WINDOW_SEC = 12.0

    def __init__(
        self,
        settings: Settings,
        on_utterance: Callable[[bytes], Awaitable[None]],
        *,
        on_dictation: Optional[Callable[[bytes, str, bool], Awaitable[None]]] = None,
        on_barge_in: Optional[Callable[[], Awaitable[None]]] = None,
        on_hud_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
        call_mode: bool = False,
    ):
        self.settings = settings
        self.on_utterance = on_utterance
        self.on_dictation = on_dictation
        self.on_barge_in = on_barge_in
        self.on_hud_event = on_hud_event
        self.call_mode = call_mode
        self._running = False
        self._is_speaking = False
        self._last_speak_end = 0.0
        self._followup_until = 0.0
        self._manual_trigger = threading.Event()
        self._dictation_lock = threading.Lock()
        self._dictation_pending: Optional[dict[str, Any]] = None
        self._dictation_armed_at = 0.0
        self._dictation_saw_tts = False
        self._active_dictation: Optional[dict[str, Any]] = None
        self._frame_q: "queue.Queue[bytes]" = queue.Queue(maxsize=150)
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._input_device: Optional[int] = None
        self._oww_model = None
        self._vosk_wake_rec = None
        self.player = InterruptibleAudioPlayer(on_speaking_change=self._speaking_cb)

    def _speaking_cb(self, speaking: bool) -> None:
        self.set_speaking(speaking)
        if speaking:
            self._emit_hud({"type": "hud_state", "state": "speaking"})
        else:
            # Stay in active 12s follow-up window right after finishing a reply
            self._followup_until = time.monotonic() + self.FOLLOWUP_WINDOW_SEC
            self._emit_hud({"type": "hud_state", "state": "listening"})

    def _emit_hud(self, payload: dict[str, Any]) -> None:
        if self.on_hud_event and self._loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self.on_hud_event(payload), self._loop)
            except Exception:
                pass

    def trigger_manual_listen(self) -> None:
        """Manually trigger command capture (e.g. clicking the Arc Reactor HUD orb)."""
        self._followup_until = time.monotonic() + self.FOLLOWUP_WINDOW_SEC
        self._manual_trigger.set()

    def start_dictation(self, target_window: str = "", auto_enter: bool = True) -> None:
        """Arm dedicated prompt dictation capture (extended pauses, routes verbatim to target window)."""
        with self._dictation_lock:
            self._dictation_pending = {"target_window": target_window.strip(), "auto_enter": bool(auto_enter)}
            self._dictation_armed_at = time.monotonic()
            self._dictation_saw_tts = self._is_speaking or self.player.is_playing
        self._followup_until = time.monotonic() + max(self.FOLLOWUP_WINDOW_SEC, 25.0)
        self._emit_hud({"type": "hud_state", "state": "listening"})

    def end_followup(self) -> None:
        """Return immediately from conversation follow-up to wake-word standby."""
        self._followup_until = 0.0
        self._emit_hud({"type": "hud_state", "state": "idle"})

    def set_call_mode(self, enabled: bool) -> None:
        self.call_mode = enabled
        self._emit_hud({"type": "hud_state", "state": "listening" if enabled else "idle"})

    def set_speaking(self, speaking: bool) -> None:
        self._is_speaking = speaking
        if not speaking:
            self._last_speak_end = time.monotonic()

    def enqueue_audio(self, wav_bytes: bytes) -> None:
        self.player.enqueue(wav_bytes)

    def interrupt_playback(self) -> None:
        self.player.interrupt()

    async def play_audio(self, wav_bytes: bytes) -> None:
        self.player.enqueue(wav_bytes)

    def _init_wake_detector(self) -> str:
        oww_dir = self.settings.models_dir / "openwakeword"
        onnx_files = list(oww_dir.glob("*.onnx")) if oww_dir.exists() else []
        if onnx_files:
            try:
                from openwakeword.model import Model as OWWModel

                self._oww_model = OWWModel(
                    wakeword_models=[str(p) for p in onnx_files],
                    inference_framework="onnx",
                )
                return f"openwakeword ({len(onnx_files)} models)"
            except Exception as exc:
                log.warning("openWakeWord init failed, trying Vosk wake grammar: %s", exc)

        vosk_dir = self.settings.resolved_vosk_path
        if vosk_dir.exists():
            try:
                from vosk import KaldiRecognizer, Model, SetLogLevel

                SetLogLevel(-1)
                model = Model(str(vosk_dir))
                wake = self.settings.wake_word.lower().strip()
                aliases = [wake, f"hey {wake}", f"ok {wake}", f"{wake} open", f"{wake} check", f"{wake} search"]
                if wake == "ultron":
                    aliases.extend(["ultra", "hey ultra", "tron", "alton", "oltron", "alt run"])
                aliases.append("[unk]")
                grammar = json.dumps(aliases)
                self._vosk_wake_rec = KaldiRecognizer(model, self.SAMPLE_RATE, grammar)
                return f"vosk-grammar ('{wake}' + 12s follow-up)"
            except Exception as exc:
                log.warning("Vosk wake detector init failed: %s", exc)

        return "energy-vad-only"

    def start(self, loop: asyncio.AbstractEventLoop) -> bool:
        try:
            import sounddevice as sd

            self._input_device = select_best_input_device(self.settings.audio_input_device)
            sd.check_input_settings(
                device=self._input_device,
                samplerate=self.SAMPLE_RATE,
                channels=1,
                dtype="int16",
            )
            if self._input_device is not None:
                dev_name = sd.query_devices(self._input_device)["name"]
                log.info("Selected microphone [%d]: %s", self._input_device, dev_name)
        except Exception as exc:
            log.warning("No usable microphone detected (%s); voice capture disabled on this node.", exc)
            return False

        self._loop = loop
        self._running = True
        self._thread = threading.Thread(target=self._run_capture, name="ultron-voice-capture", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        self.player.close()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _run_capture(self) -> None:
        import sounddevice as sd

        mode = "call-duplex" if self.call_mode else self._init_wake_detector()
        log.info("Voice capture online | mode: %s", mode)

        def callback(indata, frames, time_info, status):
            if not self._running:
                return
            try:
                self._frame_q.put_nowait(bytes(indata))
            except queue.Full:
                try:
                    self._frame_q.get_nowait()
                    self._frame_q.put_nowait(bytes(indata))
                except queue.Empty:
                    pass

        noise_rms = 70.0
        state = "IDLE"
        pre_roll: Deque[bytes] = deque(maxlen=15)  # 1.2s rolling pre-roll so opening words are never clipped
        speech_buf: list[bytes] = []
        heard_speech = False
        silence_frames = 0
        record_frames = 0
        max_record_frames = int(15.0 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
        silence_limit_frames = int(1.15 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
        wait_start_frames = int(3.5 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
        cur_max_frames = max_record_frames
        cur_silence_frames = silence_limit_frames
        cur_wait_frames = wait_start_frames
        zero_peak_frames = 0
        warned_muted = False
        was_followup = False
        last_hud_rms = 0.0

        with sd.RawInputStream(
            device=self._input_device,
            samplerate=self.SAMPLE_RATE,
            blocksize=self.FRAME_SAMPLES,
            dtype="int16",
            channels=1,
            callback=callback,
        ):
            while self._running:
                try:
                    frame = self._frame_q.get(timeout=0.2)
                except queue.Empty:
                    continue

                raw_i16 = np.frombuffer(frame, dtype=np.int16)
                peak = int(np.max(np.abs(raw_i16)))
                rms = float(np.sqrt(np.mean(raw_i16.astype(np.float32) ** 2)))

                if peak <= 2:
                    zero_peak_frames += 1
                    if not warned_muted and zero_peak_frames > 60:
                        warned_muted = True
                        log.warning(
                            "Microphone signal is silent (peak<=2). Check Windows Microphone Privacy or hardware mute key, or set AUDIO_INPUT_DEVICE in .env."
                        )
                        self._emit_hud({"type": "hud_warning", "message": "Mic signal is silent (muted or privacy blocked)"})
                else:
                    zero_peak_frames = 0

                now_mono = time.monotonic()
                if now_mono - last_hud_rms > 0.16:
                    last_hud_rms = now_mono
                    self._emit_hud({"type": "hud_rms", "rms": round(rms, 1), "state": state.lower()})

                # Barge-in detection while speaking
                if self._is_speaking:
                    with self._dictation_lock:
                        if self._dictation_pending is not None:
                            self._dictation_saw_tts = True
                    pre_roll.clear()
                    if rms > max(1200.0, noise_rms * 5.0):
                        log.info("Barge-in detected (rms=%.0f) -> interrupting playback", rms)
                        self.interrupt_playback()
                        if self.on_barge_in and self._loop is not None:
                            asyncio.run_coroutine_threadsafe(self.on_barge_in(), self._loop)
                        state = "RECORDING"
                        speech_buf = [frame]
                        heard_speech = True
                        silence_frames = 0
                        record_frames = 1
                        cur_max_frames = max_record_frames
                        cur_silence_frames = silence_limit_frames
                        cur_wait_frames = wait_start_frames
                    continue

                if (now_mono - self._last_speak_end) < 0.55:
                    pre_roll.clear()
                    continue

                in_followup = self.call_mode or (now_mono < self._followup_until)
                if was_followup and not in_followup and state == "IDLE":
                    self._emit_hud({"type": "hud_state", "state": "idle"})
                was_followup = in_followup

                if state == "IDLE":
                    pre_roll.append(frame)
                    # Clamp ambient noise floor cleanly so loud bursts never lock out future speech
                    noise_rms = max(35.0, min(260.0, 0.95 * noise_rms + 0.05 * min(rms, 300.0)))
                    triggered = False
                    include_preroll = False
                    manual_now = False

                    pending_dict = None
                    with self._dictation_lock:
                        if self._dictation_pending is not None:
                            if self._dictation_saw_tts or (now_mono - self._dictation_armed_at) >= 0.75:
                                pending_dict = self._dictation_pending
                                self._dictation_pending = None
                                self._dictation_saw_tts = False

                    if pending_dict is not None:
                        self._active_dictation = pending_dict
                        cur_silence_frames = int(2.3 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
                        cur_wait_frames = int(8.5 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
                        cur_max_frames = int(45.0 * self.SAMPLE_RATE / self.FRAME_SAMPLES)
                        triggered = True
                        include_preroll = True
                        manual_now = True
                        log.info(
                            "Dictation capture started (target=%s, auto_enter=%s)",
                            pending_dict.get("target_window") or "active",
                            pending_dict.get("auto_enter"),
                        )
                    elif self._manual_trigger.is_set():
                        self._manual_trigger.clear()
                        self._active_dictation = None
                        cur_silence_frames = silence_limit_frames
                        cur_wait_frames = wait_start_frames
                        cur_max_frames = max_record_frames
                        triggered = True
                        include_preroll = False
                        manual_now = True
                    elif in_followup:
                        if rms > max(155.0, noise_rms * 2.4):
                            self._active_dictation = None
                            cur_silence_frames = silence_limit_frames
                            cur_wait_frames = wait_start_frames
                            cur_max_frames = max_record_frames
                            triggered = True
                            include_preroll = True
                    elif self._oww_model is not None:
                        scores = self._oww_model.predict(raw_i16)
                        if any(v >= 0.45 for v in scores.values()):
                            self._active_dictation = None
                            cur_silence_frames = silence_limit_frames
                            cur_wait_frames = wait_start_frames
                            cur_max_frames = max_record_frames
                            triggered = True
                            include_preroll = True
                            self._oww_model.reset()
                    elif self._vosk_wake_rec is not None:
                        wake = self.settings.wake_word.lower()
                        wake_hits = (wake, "ultra", "tron", "alton", "oltron", "alt run") if wake == "ultron" else (wake,)
                        if self._vosk_wake_rec.AcceptWaveform(frame):
                            res = json.loads(self._vosk_wake_rec.Result())
                            txt = (res.get("text") or "").lower()
                            if any(w in txt for w in wake_hits):
                                self._active_dictation = None
                                cur_silence_frames = silence_limit_frames
                                cur_wait_frames = wait_start_frames
                                cur_max_frames = max_record_frames
                                triggered = True
                                include_preroll = True
                        else:
                            part = json.loads(self._vosk_wake_rec.PartialResult()).get("partial", "").lower()
                            if any(w in part for w in wake_hits):
                                self._active_dictation = None
                                cur_silence_frames = silence_limit_frames
                                cur_wait_frames = wait_start_frames
                                cur_max_frames = max_record_frames
                                triggered = True
                                include_preroll = True
                                self._vosk_wake_rec.Reset()
                    else:
                        if rms > max(175.0, noise_rms * 2.5):
                            self._active_dictation = None
                            cur_silence_frames = silence_limit_frames
                            cur_wait_frames = wait_start_frames
                            cur_max_frames = max_record_frames
                            triggered = True
                            include_preroll = True

                    if triggered:
                        log.info("Voice triggered (followup=%s) -> capturing utterance...", in_followup)
                        self._emit_hud({"type": "hud_state", "state": "hearing"})
                        state = "RECORDING"
                        speech_buf = list(pre_roll) if include_preroll else [frame]
                        pre_roll.clear()
                        active_speech_frames = 1 if (not manual_now and rms > max(155.0, noise_rms * 2.1)) else 0
                        max_speech_rms = rms if not manual_now else 0.0
                        heard_speech = False
                        silence_frames = 0
                        record_frames = 1 if manual_now else len(speech_buf)

                elif state == "RECORDING":
                    speech_buf.append(frame)
                    record_frames += 1
                    speech_thresh = max(135.0, noise_rms * 2.1)

                    if rms >= speech_thresh:
                        active_speech_frames += 1
                        if rms > max_speech_rms:
                            max_speech_rms = rms
                        if active_speech_frames >= 3 or (active_speech_frames >= 2 and max_speech_rms >= 260.0):
                            heard_speech = True
                        silence_frames = 0
                    else:
                        silence_frames += 1

                    done_by_silence = heard_speech and silence_frames >= cur_silence_frames
                    done_by_timeout = (not heard_speech and record_frames >= cur_wait_frames) or (
                        record_frames >= cur_max_frames
                    )

                    if done_by_silence or done_by_timeout:
                        pcm = b"".join(speech_buf)
                        state = "IDLE"
                        speech_buf = []
                        dict_meta = self._active_dictation
                        self._active_dictation = None
                        if self._vosk_wake_rec is not None:
                            self._vosk_wake_rec.Reset()
                        pcm_samples = np.frombuffer(pcm, dtype=np.int16)
                        pcm_peak = int(np.max(np.abs(pcm_samples))) if pcm_samples.size else 0
                        has_real_voice = heard_speech and active_speech_frames >= 2 and pcm_peak >= 380 and max_speech_rms >= 150.0
                        if has_real_voice and len(pcm) >= 6400 and self._loop is not None:
                            self._emit_hud({"type": "hud_state", "state": "thinking"})
                            if dict_meta is not None and self.on_dictation is not None:
                                asyncio.run_coroutine_threadsafe(
                                    self.on_dictation(
                                        pcm,
                                        str(dict_meta.get("target_window", "")),
                                        bool(dict_meta.get("auto_enter", True)),
                                    ),
                                    self._loop,
                                )
                            else:
                                asyncio.run_coroutine_threadsafe(self.on_utterance(pcm), self._loop)
                        else:
                            if dict_meta is not None:
                                self._emit_hud({"type": "hud_warning", "message": "No dictation heard."})
                            log.debug(
                                "Dropped silent/ambient trigger (frames=%d, peak=%d, max_rms=%.0f)",
                                active_speech_frames,
                                pcm_peak,
                                max_speech_rms,
                            )
                            self._emit_hud({"type": "hud_state", "state": "listening" if in_followup else "idle"})
