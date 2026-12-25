"""Streaming Persian TTS (Piper local + optional Edge TTS online) with instant barge-in."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from minevoice.paths import AppPaths, get_paths

logger = logging.getLogger("minevoice.audio.tts")

PIPER_VOICES: dict[str, tuple[str, str]] = {
    "fa_IR-amir-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/amir/medium/fa_IR-amir-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/amir/medium/fa_IR-amir-medium.onnx.json",
    ),
    "fa_IR-ganji-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/ganji/medium/fa_IR-ganji-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/ganji/medium/fa_IR-ganji-medium.onnx.json",
    ),
    "fa_IR-gyro-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/gyro/medium/fa_IR-gyro-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fa/fa_IR/gyro/medium/fa_IR-gyro-medium.onnx.json",
    ),
}

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!؟?\n؛])\s+")


def split_sentences(text: str) -> list[str]:
    """Split text into natural sentences for low-latency streaming playback."""
    cleaned = text.strip()
    if not cleaned:
        return []
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(cleaned) if part.strip()]
    return parts or [cleaned]


def fetch_piper_voice(
    voice_id: str,
    target_dir: Path,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> Path:
    """Download a Piper fa_IR voice ONNX + config JSON into target_dir."""
    if voice_id not in PIPER_VOICES:
        raise ValueError(f"صدای Piper ناشناخته: {voice_id}")
    onnx_url, json_url = PIPER_VOICES[voice_id]
    target_dir.mkdir(parents=True, exist_ok=True)
    onnx_path = target_dir / f"{voice_id}.onnx"
    json_path = target_dir / f"{voice_id}.onnx.json"

    for url, dest in ((json_url, json_path), (onnx_url, onnx_path)):
        if dest.exists() and dest.stat().st_size > 0:
            continue
        if on_progress:
            on_progress(f"در حال دریافت {dest.name}…")
        with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as resp:
            resp.raise_for_status()
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            with tmp.open("wb") as handle:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    handle.write(chunk)
            tmp.replace(dest)
    return onnx_path


def _load_piper_voice_class() -> Any:
    """Import PiperVoice supporting both piper_tts and legacy piper module names."""
    try:
        from piper_tts.voice import PiperVoice  # type: ignore[import-not-found]

        return PiperVoice
    except ImportError:
        from piper.voice import PiperVoice  # type: ignore[import-not-found]

        return PiperVoice


class SpeechSynthesizer:
    """Sentence-streaming Persian TTS with barge-in stop support."""

    def __init__(
        self,
        *,
        engine: str = "piper",
        piper_voice: str = "fa_IR-amir-medium",
        edge_voice: str = "fa-IR-DilaraNeural",
        speed: float = 1.0,
        paths: AppPaths | None = None,
    ) -> None:
        self.engine = engine
        self.piper_voice = piper_voice
        self.edge_voice = edge_voice
        self.speed = speed
        self.paths = paths or get_paths()

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._is_speaking = False
        self._loaded_voice_id: str | None = None
        self._piper_instance: Any = None

    @property
    def is_speaking(self) -> bool:
        """Return True while TTS audio playback is active."""
        return self._is_speaking

    def stop(self) -> None:
        """Immediately halt active speech playback (barge-in)."""
        self._stop_event.set()
        with contextlib.suppress(Exception):
            import sounddevice as sd

            sd.stop()

    def _get_piper(self) -> Any:
        with self._lock:
            if self._piper_instance is not None and self._loaded_voice_id == self.piper_voice:
                return self._piper_instance
            voice_path = self.paths.voices_dir / f"{self.piper_voice}.onnx"
            if not voice_path.exists():
                voice_path = fetch_piper_voice(self.piper_voice, self.paths.voices_dir)
            PiperVoice = _load_piper_voice_class()
            self._piper_instance = PiperVoice.load(str(voice_path))
            self._loaded_voice_id = self.piper_voice
            return self._piper_instance

    def synthesize_sentence_pcm(self, sentence: str) -> tuple[int, bytes]:
        """Synthesize one sentence to (sample_rate, mono_pcm16_bytes) using Piper."""
        voice = self._get_piper()
        length_scale = 1.0 / max(0.5, min(2.0, self.speed))
        # Piper >=1.3 uses synthesize(text, syn_config); older uses synthesize(text, wav_file)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            try:
                from piper.config import SynthesisConfig  # type: ignore[import-not-found]

                syn_cfg = SynthesisConfig(length_scale=length_scale)
                voice.synthesize_wav(sentence, wf, syn_config=syn_cfg)
            except Exception:
                voice.synthesize(sentence, wf, length_scale=length_scale)
        buf.seek(0)
        with wave.open(buf, "rb") as wf:
            return wf.getframerate(), wf.readframes(wf.getnframes())

    def _play_pcm(self, sample_rate: int, pcm16_bytes: bytes) -> None:
        if self._stop_event.is_set() or not pcm16_bytes:
            return
        import sounddevice as sd

        samples = np.frombuffer(pcm16_bytes, dtype=np.int16)
        chunk_size = max(1, sample_rate // 10)  # 100ms chunks for fast barge-in
        with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="int16") as stream:
            for offset in range(0, len(samples), chunk_size):
                if self._stop_event.is_set():
                    break
                stream.write(samples[offset : offset + chunk_size])

    async def _synthesize_edge_mp3(self, sentence: str) -> bytes:
        import edge_tts

        rate_pct = int(round((self.speed - 1.0) * 100))
        rate_str = f"{rate_pct:+d}%"
        comm = edge_tts.Communicate(sentence, voice=self.edge_voice, rate=rate_str)
        chunks = bytearray()
        async for msg in comm.stream():
            if self._stop_event.is_set():
                break
            if msg["type"] == "audio":
                chunks.extend(msg["data"])
        return bytes(chunks)

    def _speak_edge_sentence(self, sentence: str) -> None:
        import av

        mp3_bytes = asyncio.run(self._synthesize_edge_mp3(sentence))
        if self._stop_event.is_set() or not mp3_bytes:
            return
        container = av.open(io.BytesIO(mp3_bytes))
        resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        pcm = bytearray()
        for frame in container.decode(audio=0):
            if self._stop_event.is_set():
                return
            for out_frame in resampler.resample(frame):
                pcm.extend(out_frame.to_ndarray().tobytes())
        self._play_pcm(24000, bytes(pcm))

    def speak(self, text: str) -> None:
        """Speak text sentence-by-sentence, honoring stop()/barge-in immediately."""
        sentences = split_sentences(text)
        if not sentences:
            return
        self._stop_event.clear()
        self._is_speaking = True
        try:
            for sentence in sentences:
                if self._stop_event.is_set():
                    break
                if self.engine == "edge":
                    self._speak_edge_sentence(sentence)
                else:
                    rate, pcm = self.synthesize_sentence_pcm(sentence)
                    self._play_pcm(rate, pcm)
        finally:
            self._is_speaking = False
