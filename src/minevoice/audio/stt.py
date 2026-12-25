"""Persian Speech-to-Text engine backed by faster-whisper with streaming partial output."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from minevoice.agent.normalize import normalize_transcript
from minevoice.audio.capture import SAMPLE_RATE
from minevoice.paths import AppPaths, get_paths

logger = logging.getLogger("minevoice.audio.stt")

PERSIAN_INITIAL_PROMPT = (
    "این یک فرمان صوتی فارسی برای کنترل ویندوز است. "
    "نام برنامه‌ها و واژه‌ها: وی‌اس‌کد، کروم، ادج، مایکروسافت ادج، تلگرام، جیمیل، "
    "گوگل، یوتیوب، ویندوز، تنظیمات، حالت تاریک، پوشه، دانلود، اسکرین‌شات، "
    "دفترچه یادداشت، فایل اکسپلورر، گیت‌هاب، پایتون، اکسل، ورد."
)

MODEL_REPOS: dict[str, str] = {
    "large-v3-turbo": "Systran/faster-whisper-large-v3-turbo",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "base": "Systran/faster-whisper-base",
}


@dataclass(frozen=True, slots=True)
class TranscriptChunk:
    """Incremental or final STT result chunk."""

    text: str
    is_final: bool
    language: str = "fa"
    language_probability: float = 1.0


def detect_compute_backend(preferred: str = "auto") -> tuple[str, str]:
    """Select (device, compute_type) automatically for CPU int8 or CUDA float16."""
    if preferred != "auto":
        device = "cuda" if preferred == "float16" and _has_cuda() else "cpu"
        return device, preferred
    if _has_cuda():
        return "cuda", "float16"
    return "cpu", "int8"


def _has_cuda() -> bool:
    """Return True if ctranslate2 detects at least one CUDA-capable GPU."""
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def download_stt_model(
    model_size: str,
    *,
    paths: AppPaths | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> Path:
    """Download a faster-whisper CTranslate2 model snapshot from Hugging Face."""
    from huggingface_hub import snapshot_download

    active_paths = paths or get_paths()
    active_paths.ensure_dirs()
    repo_id = MODEL_REPOS.get(model_size, model_size)
    target_dir = active_paths.models_dir / f"faster-whisper-{model_size}"
    if on_progress:
        on_progress(f"در حال دانلود مدل گفتار {model_size}…")
    local_path = snapshot_download(
        repo_id=repo_id,
        local_dir=str(target_dir),
    )
    if on_progress:
        on_progress(f"مدل گفتار {model_size} آماده شد.")
    return Path(local_path)


class FasterWhisperSTT:
    """Lazy-loading faster-whisper transcriber with idle memory release."""

    def __init__(
        self,
        *,
        model_size: str = "large-v3-turbo",
        compute_type: str = "auto",
        paths: AppPaths | None = None,
        idle_unload_seconds: int = 600,
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.paths = paths or get_paths()
        self.idle_unload_seconds = idle_unload_seconds

        self._lock = threading.RLock()
        self._model: Any = None
        self._last_used: float = 0.0
        self.last_latency_ms: float = 0.0

    def is_loaded(self) -> bool:
        """Return True if the Whisper model is currently loaded in RAM/VRAM."""
        return self._model is not None

    def ensure_loaded(self) -> Any:
        """Load the faster-whisper model if not already loaded."""
        with self._lock:
            if self._model is not None:
                self._last_used = time.monotonic()
                return self._model

            from faster_whisper import WhisperModel

            device, ctype = detect_compute_backend(self.compute_type)
            local_dir = self.paths.models_dir / f"faster-whisper-{self.model_size}"
            model_ref = str(local_dir) if (local_dir / "model.bin").exists() else self.model_size
            logger.info(
                "Loading faster-whisper model=%s device=%s compute=%s", model_ref, device, ctype
            )
            self._model = WhisperModel(
                model_ref,
                device=device,
                compute_type=ctype,
                download_root=str(self.paths.models_dir),
            )
            self._last_used = time.monotonic()
            return self._model

    def unload(self) -> None:
        """Release the Whisper model from memory."""
        with self._lock:
            if self._model is not None:
                self._model = None
                logger.info("Unloaded STT model from memory.")

    def unload_if_idle(self) -> bool:
        """Unload model when idle longer than configured threshold; return True if unloaded."""
        if self.idle_unload_seconds <= 0 or self._model is None:
            return False
        if (time.monotonic() - self._last_used) >= self.idle_unload_seconds:
            self.unload()
            return True
        return False

    def transcribe_stream(
        self,
        pcm16_bytes: bytes,
        *,
        sample_rate: int = SAMPLE_RATE,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[TranscriptChunk]:
        """Transcribe PCM16 audio and yield partial chunks followed by normalized final text."""
        if not pcm16_bytes:
            yield TranscriptChunk(text="", is_final=True)
            return

        audio = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if sample_rate != SAMPLE_RATE and audio.size > 0:
            ratio = SAMPLE_RATE / float(sample_rate)
            new_len = max(1, int(round(audio.size * ratio)))
            audio = np.interp(
                np.linspace(0, audio.size - 1, new_len),
                np.arange(audio.size),
                audio,
            ).astype(np.float32)

        t0 = time.monotonic()
        model = self.ensure_loaded()
        segments, info = model.transcribe(
            audio,
            language="fa",
            initial_prompt=PERSIAN_INITIAL_PROMPT,
            vad_filter=False,
            beam_size=1,
        )

        collected: list[str] = []
        for seg in segments:
            if cancel_event is not None and cancel_event.is_set():
                return
            piece = (seg.text or "").strip()
            if piece:
                collected.append(piece)
                yield TranscriptChunk(
                    text=normalize_transcript(" ".join(collected)),
                    is_final=False,
                    language=getattr(info, "language", "fa"),
                    language_probability=float(getattr(info, "language_probability", 1.0)),
                )

        self._last_used = time.monotonic()
        self.last_latency_ms = (time.monotonic() - t0) * 1000.0
        final_text = normalize_transcript(" ".join(collected))
        with contextlib.suppress(Exception):
            logger.info("STT completed in %.0fms", self.last_latency_ms)
        yield TranscriptChunk(
            text=final_text,
            is_final=True,
            language=getattr(info, "language", "fa"),
            language_probability=float(getattr(info, "language_probability", 1.0)),
        )

    def transcribe(self, pcm16_bytes: bytes, *, sample_rate: int = SAMPLE_RATE) -> str:
        """Convenience wrapper returning the final normalized transcript string."""
        last_text = ""
        for chunk in self.transcribe_stream(pcm16_bytes, sample_rate=sample_rate):
            last_text = chunk.text
        return last_text
