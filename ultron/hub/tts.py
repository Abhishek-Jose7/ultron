"""Natural Neural TTS: Edge-TTS (en-US-AndrewNeural online) -> Piper (en_GB-alan-medium offline) -> SAPI5 backup."""

from __future__ import annotations

import asyncio
import hashlib
import io
import queue
import re
import sys
import tempfile
import threading
import urllib.parse
import wave
from pathlib import Path
from typing import Optional

from ultron.config import Settings
from ultron.logging_setup import get_logger

log = get_logger("ultron.tts")


def sanitize_for_speech(text: str) -> str:
    """Strip markdown formatting, dashes/dividers, and raw URLs so TTS sounds natural."""
    out = text or ""
    # Replace markdown links [label](https://...) -> label
    out = re.sub(r"\[([^\]]+)\]\(https?://[^\)]+\)", r"\1", out)

    def _clean_url(match: re.Match) -> str:
        url = match.group(0)
        host = urllib.parse.urlparse(url).netloc.removeprefix("www.")
        return host or "the website"

    out = re.sub(r"https?://\S+", _clean_url, out)
    out = re.sub(r"(?:^|\n|(?<=[.!?]\s))\s*\d{1,2}[.)]\s+(?=[A-Za-z])", " ", out)
    out = re.sub(r"[-=~_*`#>|•]{2,}", " ", out)
    out = re.sub(r"(?:^|\s)[-*•#>~|]+(?:\s|$)", " ", out)
    out = re.sub(r"[*_`#>~|]+", " ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


class _WindowsSAPIWorker:
    """Dedicated single-thread COM worker using native SAPI.SpVoice + SpFileStream (zero-download backup)."""

    def __init__(self, rate: int = 150, volume: float = 1.0):
        self._sapi_rate = max(-10, min(10, round((rate - 150) / 15)))
        self._sapi_volume = max(0, min(100, int(round(volume * 100))))
        self._q: "queue.Queue[tuple[str, str, Optional[Path], Optional[asyncio.Future]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="ultron-sapi5-tts", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        voice = None
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            try:
                for v in voice.GetVoices():
                    desc = (v.GetDescription() or "").lower()
                    if any(k in desc for k in ("david", "mark", "george", "ryan", "male")):
                        voice.Voice = v
                        break
            except Exception:
                pass
            voice.Rate = self._sapi_rate
            voice.Volume = self._sapi_volume
        except Exception as exc:
            log.warning("Windows SAPI5 init failed: %s", exc)

        while True:
            kind, text, out_path, fut = self._q.get()
            if kind == "stop":
                break
            try:
                if voice is None:
                    raise RuntimeError("SAPI5 voice unavailable")
                if kind == "wav" and out_path is not None:
                    stream = win32com.client.Dispatch("SAPI.SpFileStream")
                    stream.Open(str(out_path), 3, False)
                    try:
                        voice.AudioOutputStream = stream
                        voice.Speak(text)
                    finally:
                        stream.Close()
                        voice.AudioOutputStream = None
                    data = out_path.read_bytes() if out_path.exists() else b""
                    if fut and not fut.done():
                        fut.get_loop().call_soon_threadsafe(fut.set_result, data)
            except Exception as exc:
                if fut and not fut.done():
                    fut.get_loop().call_soon_threadsafe(fut.set_exception, exc)

        pythoncom.CoUninitialize()

    async def synthesize_wav(self, text: str) -> bytes:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            self._q.put(("wav", text, tmp_path, fut))
            return await asyncio.wait_for(fut, timeout=20.0)
        finally:
            tmp_path.unlink(missing_ok=True)


class _DedicatedPyttsx3Worker:
    """Fallback single-thread pyttsx3 worker for non-Windows platforms without Piper."""

    def __init__(self, rate: int = 150, volume: float = 1.0):
        self._rate = rate
        self._volume = volume
        self._q: "queue.Queue[tuple[str, str, Optional[Path], Optional[asyncio.Future]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="ultron-pyttsx3-tts", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            kind, text, out_path, fut = self._q.get()
            if kind == "stop":
                break
            try:
                import pyttsx3

                engine = pyttsx3.init()
                engine.setProperty("rate", self._rate)
                engine.setProperty("volume", self._volume)
                if kind == "wav" and out_path is not None:
                    engine.save_to_file(text, str(out_path))
                    engine.runAndWait()
                    engine.stop()
                    result = out_path.read_bytes() if out_path.exists() else b""
                    if fut and not fut.done():
                        fut.get_loop().call_soon_threadsafe(fut.set_result, result)
            except Exception as exc:
                if fut and not fut.done():
                    fut.get_loop().call_soon_threadsafe(fut.set_exception, exc)

    async def synthesize_wav(self, text: str) -> bytes:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            self._q.put(("wav", text, tmp_path, fut))
            return await asyncio.wait_for(fut, timeout=20.0)
        finally:
            tmp_path.unlink(missing_ok=True)


class HybridTTS:
    """Synthesizes natural WAV bytes via Edge Neural TTS (online), Piper (offline), or native OS TTS."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._piper_voice = None
        self._piper_lock = threading.Lock()
        self._local_worker: Optional[object] = None

    def _find_piper_onnx(self) -> Optional[Path]:
        piper_dir = self.settings.models_dir / "piper"
        if not piper_dir.exists():
            return None
        preferred = piper_dir / f"{self.settings.piper_voice}.onnx"
        if preferred.exists():
            return preferred
        any_onnx = list(piper_dir.glob("*.onnx"))
        return any_onnx[0] if any_onnx else None

    def _get_piper(self):
        if self._piper_voice is not None:
            return self._piper_voice
        onnx_path = self._find_piper_onnx()
        if not onnx_path:
            return None
        with self._piper_lock:
            if self._piper_voice is not None:
                return self._piper_voice
            from piper import PiperVoice

            self._piper_voice = PiperVoice.load(str(onnx_path))
            log.info("Loaded Piper TTS voice: %s", onnx_path.name)
            return self._piper_voice

    def _get_local_worker(self):
        if self._local_worker is None:
            if sys.platform == "win32":
                self._local_worker = _WindowsSAPIWorker(
                    rate=self.settings.voice_rate,
                    volume=self.settings.voice_volume,
                )
            else:
                self._local_worker = _DedicatedPyttsx3Worker(
                    rate=self.settings.voice_rate,
                    volume=self.settings.voice_volume,
                )
        return self._local_worker

    async def _edge_synthesize(self, text: str) -> Optional[bytes]:
        if self.settings.offline_mode:
            return None
        try:
            import edge_tts
            import miniaudio

            comm = edge_tts.Communicate(
                text,
                voice=self.settings.edge_tts_voice,
                rate="+0%",
                pitch="-2Hz",
            )
            mp3_buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    mp3_buf.extend(chunk["data"])
            if not mp3_buf:
                return None

            def _decode() -> bytes:
                dec = miniaudio.decode(
                    bytes(mp3_buf),
                    output_format=miniaudio.SampleFormat.SIGNED16,
                    nchannels=1,
                    sample_rate=24000,
                )
                out = io.BytesIO()
                with wave.open(out, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(24000)
                    wf.writeframes(dec.samples.tobytes())
                return out.getvalue()

            return await asyncio.to_thread(_decode)
        except Exception as exc:
            log.debug("Edge TTS unavailable, falling back to Piper/SAPI5: %s", exc)
            return None

    async def synthesize_wav(self, text: str) -> Optional[bytes]:
        """Sanitize text and generate WAV bytes via Edge Neural TTS -> Piper -> OS TTS."""
        spoken = sanitize_for_speech(text)[:900]
        if not spoken:
            return None

        engine_tag = "offline" if self.settings.offline_mode else self.settings.tts_engine
        cache_key = hashlib.sha256(
            f"{engine_tag}:{self.settings.edge_tts_voice}:{self.settings.piper_voice}:{spoken}".encode("utf-8")
        ).hexdigest()[:24]
        cache_file = self.settings.audio_cache_dir / f"{cache_key}.wav"
        if cache_file.exists():
            return cache_file.read_bytes()

        wav_bytes: Optional[bytes] = None
        if self.settings.tts_engine in {"auto", "edge"} and not self.settings.offline_mode:
            has_piper = self._find_piper_onnx() is not None
            try:
                if has_piper:
                    wav_bytes = await asyncio.wait_for(self._edge_synthesize(spoken), timeout=7.0)
                else:
                    wav_bytes = await self._edge_synthesize(spoken)
            except asyncio.TimeoutError:
                log.debug("Edge TTS timed out (>1.4s), switching to warm Piper neural voice")
                wav_bytes = None

        if not wav_bytes and self.settings.tts_engine in {"auto", "edge", "piper"}:
            voice = await asyncio.to_thread(self._get_piper)
            if voice is not None:
                wav_bytes = await asyncio.to_thread(self._piper_synthesize, voice, spoken)

        if not wav_bytes and self.settings.tts_engine in {"auto", "edge", "piper", "pyttsx3", "sapi5"}:
            try:
                wav_bytes = await self._get_local_worker().synthesize_wav(spoken)
            except Exception as exc:
                log.warning("Local TTS synthesis failed: %s", exc)

        if wav_bytes:
            try:
                cache_file.write_bytes(wav_bytes)
            except Exception:
                pass
        return wav_bytes

    @staticmethod
    def _piper_synthesize(voice, text: str) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            voice.synthesize_wav(text, wf)
        return buf.getvalue()
