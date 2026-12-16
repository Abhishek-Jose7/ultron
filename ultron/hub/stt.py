"""Hybrid Speech-to-Text: Groq Whisper primary with offline Vosk fallback."""

from __future__ import annotations

import asyncio
import io
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

from ultron.config import Settings
from ultron.logging_setup import get_logger

log = get_logger("ultron.stt")

_WHISPER_PHANTOMS = {
    "thank you",
    "thank you very much",
    "thanks",
    "thanks for watching",
    "thank you for watching",
    "youre welcome",
    "you are welcome",
    "bye",
    "bye bye",
    "goodbye",
    "you",
    "subtitles by",
    "amara org",
}


def pcm16_wav_stats(wav_bytes: bytes) -> tuple[float, int, float]:
    """Return (rms, peak, duration_sec) for a PCM16 WAV buffer."""
    if wav_bytes[:4] != b"RIFF":
        return (999.0, 9999, 2.0)
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = max(1, wf.getframerate())
            frames = wf.readframes(wf.getnframes())
        arr = np.frombuffer(frames, dtype=np.int16)
        if not arr.size:
            return (0.0, 0, 0.0)
        peak = int(np.max(np.abs(arr)))
        rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
        return (rms, peak, float(arr.size) / float(rate))
    except Exception:
        return (999.0, 9999, 2.0)


def is_likely_whisper_phantom(text: str, rms: float, peak: int, max_seg_dur: float = 0.0, wav_dur: float = 2.0, avg_logprob: float = 0.0) -> bool:
    """Filter common Whisper silence/noise hallucinations while preserving loud intentional speech."""
    norm = re.sub(r"[^\w\s]", "", (text or "").lower()).strip()
    if not norm:
        return True
    if norm in _WHISPER_PHANTOMS:
        if rms < 190.0 or peak < 950 or avg_logprob < -0.55 or (wav_dur > 0 and max_seg_dur > max(6.0, wav_dur * 3.0)):
            return True
    return False


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class HybridSTT:
    """Transcribes audio via Groq whisper-large-v3-turbo when online, else local Vosk."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._vosk_model = None
        self._vosk_lock = threading.Lock()
        self._groq_cursor = 0
        self._groq_cooldown: dict[str, float] = {}

    def _get_vosk_model(self):
        if self._vosk_model is not None:
            return self._vosk_model
        with self._vosk_lock:
            if self._vosk_model is not None:
                return self._vosk_model
            model_dir = self.settings.resolved_vosk_path
            if not model_dir.exists():
                raise FileNotFoundError(f"Vosk model not found at {model_dir}")
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)
            self._vosk_model = Model(str(model_dir))
            log.info("Loaded offline Vosk model from %s", model_dir)
            return self._vosk_model

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.wav",
        sample_rate: int = 16000,
        is_raw_pcm: bool = False,
    ) -> DictResult:
        """Transcribe audio bytes. Returns dict(text, engine)."""
        wav_bytes = pcm16_to_wav_bytes(audio_bytes, sample_rate=sample_rate) if is_raw_pcm else audio_bytes
        upload_name = "audio.wav" if is_raw_pcm else filename

        if self.settings.has_groq:
            rms, peak, wav_dur = pcm16_wav_stats(wav_bytes)
            if rms < 35.0 or peak < 250:
                log.debug("Silence gate skipped Groq STT (rms=%.1f, peak=%d)", rms, peak)
                return {"text": "", "engine": "silence-gate"}
            try:
                text = await self._transcribe_groq(wav_bytes, upload_name, rms=rms, peak=peak, wav_dur=wav_dur)
                return {"text": text.strip(), "engine": "groq-whisper"}
            except Exception as exc:
                log.warning("Groq STT failed, falling back to offline Vosk: %s", exc)

        text = await asyncio.to_thread(self._transcribe_vosk_sync, wav_bytes, upload_name)
        return {"text": text.strip(), "engine": "vosk-offline"}

    def _rotated_groq_keys(self) -> list[str]:
        keys = self.settings.groq_key_list or ([self.settings.groq_api_key] if self.settings.groq_api_key else [])
        if not keys:
            return []
        off = self._groq_cursor % len(keys)
        self._groq_cursor = (self._groq_cursor + 1) % len(keys)
        rotated = keys[off:] + keys[:off]
        now = time.monotonic()
        warm = [k for k in rotated if self._groq_cooldown.get(k, 0.0) <= now]
        return warm or rotated

    async def _transcribe_groq(
        self,
        audio_bytes: bytes,
        filename: str,
        *,
        rms: float = 999.0,
        peak: int = 9999,
        wav_dur: float = 2.0,
    ) -> str:
        from groq import APIStatusError, AsyncGroq

        last_exc: Exception | None = None
        keys = self._rotated_groq_keys()
        for key in keys:
            try:
                client = AsyncGroq(api_key=key, timeout=8.0)
                file_obj = io.BytesIO(audio_bytes)
                file_obj.name = filename
                resp = await client.audio.transcriptions.create(
                    file=file_obj,
                    model=self.settings.groq_stt_model,
                    response_format="verbose_json",
                    language="en",
                    prompt="ULTRON voice commands: open YouTube, play the first video, scroll down, switch tab, close YouTube, desktop 2.",
                )
                data = (
                    resp.model_dump()
                    if hasattr(resp, "model_dump")
                    else (dict(resp) if isinstance(resp, dict) else {"text": str(resp)})
                )
                text = str(data.get("text") or "").strip()
                segs = data.get("segments") or []
                max_seg_dur = max((float(s.get("end", 0)) - float(s.get("start", 0)) for s in segs), default=0.0)
                avg_logprob = min((float(s.get("avg_logprob", 0.0)) for s in segs), default=0.0)
                if is_likely_whisper_phantom(
                    text, rms, peak, max_seg_dur=max_seg_dur, wav_dur=wav_dur, avg_logprob=avg_logprob
                ):
                    log.info("Filtered Whisper phantom %r (rms=%.0f, peak=%d, seg=%.1fs)", text, rms, peak, max_seg_dur)
                    return ""
                return text
            except APIStatusError as exc:
                status = getattr(exc, "status_code", 0)
                if status in {401, 403, 404, 429} or status >= 500:
                    ttl = 300.0 if status in {401, 403, 404} else 60.0
                    self._groq_cooldown[key] = time.monotonic() + ttl
                    log.warning("Groq STT key rotated on HTTP %s: %s", status, exc)
                    last_exc = exc
                    continue
                raise
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No Groq API key configured for STT")

    def _transcribe_vosk_sync(self, audio_bytes: bytes, filename: str) -> str:
        from vosk import KaldiRecognizer

        pcm, rate = self._extract_pcm16_mono(audio_bytes, filename)
        if not pcm:
            return ""
        model = self._get_vosk_model()
        rec = KaldiRecognizer(model, rate)
        chunk_size = 8000
        parts = []
        for idx in range(0, len(pcm), chunk_size):
            if rec.AcceptWaveform(pcm[idx : idx + chunk_size]):
                res = json.loads(rec.Result())
                if res.get("text"):
                    parts.append(res["text"])
        final = json.loads(rec.FinalResult())
        if final.get("text"):
            parts.append(final["text"])
        return " ".join(parts).strip()

    def _extract_pcm16_mono(self, audio_bytes: bytes, filename: str) -> tuple[bytes, int]:
        # Fast path: standard WAV
        if audio_bytes[:4] == b"RIFF":
            try:
                with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                    rate = wf.getframerate()
                    channels = wf.getnchannels()
                    width = wf.getsampwidth()
                    frames = wf.readframes(wf.getnframes())
                if width == 2 and channels == 1:
                    return frames, rate
            except Exception:
                pass

        # Fallback: transcode OGG/WebM/MP3 via ffmpeg if available
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            log.warning("Non-WAV audio (%s) received offline without ffmpeg installed.", filename)
            return b"", 16000

        suffix = Path(filename).suffix or ".bin"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = Path(tmp.name)
        try:
            proc = subprocess.run(
                [ffmpeg, "-y", "-i", str(tmp_path), "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
                capture_output=True,
                timeout=15,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return proc.stdout, 16000
        finally:
            tmp_path.unlink(missing_ok=True)


DictResult = dict[str, str]
