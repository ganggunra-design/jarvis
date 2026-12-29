"""Voice Activity Detection (VAD) and speech-end segmentation without torch."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from minevoice.audio.capture import FRAME_MS, SAMPLE_RATE


@dataclass(slots=True)
class VadResult:
    """Result from feeding a single PCM16 frame into the VAD segmenter."""

    is_speech: bool
    speech_started: bool = False
    speech_ended: bool = False
    segment_pcm: bytes | None = None


class VoiceActivityDetector:
    """Detects speech frames and end-of-utterance silence using webrtcvad (no torch)."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        aggressiveness: int = 1,
        silence_ms: int = 480,
        min_speech_ms: int = 160,
        max_utterance_ms: int = 30_000,
        energy_threshold: float = 0.003,
    ) -> None:
        if frame_ms not in (10, 20, 30):
            raise ValueError("frame_ms برای VAD باید ۱۰، ۲۰ یا ۳۰ میلی‌ثانیه باشد.")
        if sample_rate not in (8000, 16000, 32000, 48000):
            raise ValueError("نرخ نمونه‌برداری VAD پشتیبانی نمی‌شود.")

        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_bytes = sample_rate * frame_ms // 1000 * 2
        self.silence_frames_needed = max(1, silence_ms // frame_ms)
        self.min_speech_frames = max(1, min_speech_ms // frame_ms)
        self.max_frames = max(10, max_utterance_ms // frame_ms)
        self.energy_threshold = energy_threshold

        self._vad: Any = None
        try:
            import webrtcvad

            self._vad = webrtcvad.Vad(max(0, min(3, aggressiveness)))
        except Exception:
            self._vad = None

        self._in_speech = False
        self._speech_frames = 0
        self._silence_frames = 0
        self._pre_roll: list[bytes] = []
        self._buffer: list[bytes] = []

    def reset(self) -> None:
        """Reset segmenter state between utterances."""
        self._in_speech = False
        self._speech_frames = 0
        self._silence_frames = 0
        self._pre_roll.clear()
        self._buffer.clear()

    def is_speech_frame(self, frame_pcm: bytes) -> bool:
        """Return True if a single PCM16 frame contains speech."""
        if len(frame_pcm) != self.frame_bytes:
            return False
        samples = np.frombuffer(frame_pcm, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(np.square(samples))))
        if rms < self.energy_threshold * 0.35:
            return False
        if self._vad is not None:
            try:
                return bool(self._vad.is_speech(frame_pcm, self.sample_rate))
            except Exception:
                pass
        return rms >= self.energy_threshold

    def feed_frame(self, frame_pcm: bytes) -> VadResult:
        """Process one PCM16 frame and emit speech_started / speech_ended transitions."""
        speech = self.is_speech_frame(frame_pcm)
        started = False
        ended = False
        segment: bytes | None = None

        if not self._in_speech:
            self._pre_roll.append(frame_pcm)
            if len(self._pre_roll) > 12:
                self._pre_roll.pop(0)
            if speech:
                self._in_speech = True
                self._speech_frames = 1
                self._silence_frames = 0
                self._buffer = list(self._pre_roll)
                self._pre_roll.clear()
                started = True
        else:
            self._buffer.append(frame_pcm)
            if speech:
                self._speech_frames += 1
                self._silence_frames = 0
            else:
                self._silence_frames += 1

            reached_silence = self._silence_frames >= self.silence_frames_needed
            reached_limit = len(self._buffer) >= self.max_frames
            if reached_silence or reached_limit:
                if self._speech_frames >= self.min_speech_frames:
                    segment = b"".join(self._buffer)
                    ended = True
                self.reset()

        return VadResult(
            is_speech=speech,
            speech_started=started,
            speech_ended=ended,
            segment_pcm=segment,
        )

    def flush(self) -> bytes | None:
        """Force-finalize any active speech buffer (e.g. when PTT key is released)."""
        if self._in_speech and self._speech_frames >= self.min_speech_frames:
            segment = b"".join(self._buffer)
            self.reset()
            return segment
        self.reset()
        return None


def read_wav_pcm16(wav_path: Path) -> tuple[int, bytes]:
    """Read a mono 16-bit PCM WAV file and return (sample_rate, pcm_bytes)."""
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError("فایل WAV باید مونو و ۱۶ بیتی باشد.")
        return wf.getframerate(), wf.readframes(wf.getnframes())


def write_wav_pcm16(wav_path: Path, pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    """Write mono 16-bit PCM bytes to a WAV file."""
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
