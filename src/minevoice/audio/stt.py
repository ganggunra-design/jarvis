"""Persian Speech-to-Text engine backed by faster-whisper with streaming partial output."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import threading
import time
import wave
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from minevoice.agent.normalize import normalize_transcript
from minevoice.audio.capture import SAMPLE_RATE
from minevoice.paths import AppPaths, get_paths

if TYPE_CHECKING:
    from minevoice.config import KeyringStore, Settings

logger = logging.getLogger("minevoice.audio.stt")

PERSIAN_INITIAL_PROMPT = (
    "فرمان صوتی فارسی برای کنترل کامپیوتر ویندوز ۱۰ و ۱۱. "
    "واژه‌ها و برنامه‌ها: باز کن، ببند، نصب کن، بنویس، جستجو کن، تب، پوشه، دسکتاپ، "
    "اکسل، ورد، وی‌اس‌کد، کروم، ادج، گیت‌هاب، پایتون، گیت، کامیت، فایل، تنظیمات، "
    "حالت تاریک، اسکرین‌شات، تایپ کن، ذخیره کن، بله، لغو."
)

MODEL_REPOS: dict[str, str] = {
    "large-v3-turbo": "Systran/faster-whisper-large-v3-turbo",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "base": "Systran/faster-whisper-base",
}


def normalize_speech_gain(audio: np.ndarray, *, target_peak: float = 0.72) -> np.ndarray:
    """Normalize quiet microphone float32 audio up toward target_peak while ignoring silence."""
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(np.square(audio))))
    # Skip gain boost for near-silence background floor so Whisper does not amplify hiss
    if peak < 0.006 or rms < 0.0015:
        return audio
    if peak < 0.45:
        gain = min(14.0, target_peak / max(peak, 1e-5))
        return np.clip(audio * gain, -1.0, 1.0).astype(np.float32)
    return audio


def pcm16_to_wav_bytes(pcm16_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap mono 16-bit PCM bytes into an in-memory WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16_bytes)
    return buf.getvalue()


_STT_CLIENT_LOCK = threading.Lock()
_GEMINI_STT_CLIENTS: dict[str, Any] = {}
_OPENAI_STT_CLIENTS: dict[tuple[str, str], Any] = {}


def _get_cached_gemini_stt_client(api_key: str) -> Any:
    from google import genai

    cleaned = api_key.strip()
    with _STT_CLIENT_LOCK:
        client = _GEMINI_STT_CLIENTS.get(cleaned)
        if client is None:
            client = genai.Client(api_key=cleaned)
            _GEMINI_STT_CLIENTS[cleaned] = client
        return client


def _get_cached_openai_stt_client(api_key: str, base_url: str) -> Any:
    from openai import OpenAI

    key_tuple = (api_key.strip(), base_url)
    with _STT_CLIENT_LOCK:
        client = _OPENAI_STT_CLIENTS.get(key_tuple)
        if client is None:
            client = OpenAI(api_key=api_key.strip(), base_url=base_url, timeout=12.0)
            _OPENAI_STT_CLIENTS[key_tuple] = client
        return client


def _transcribe_via_gemini(audio_wav: bytes, api_key: str) -> str:
    from google.genai import types

    client = _get_cached_gemini_stt_client(api_key)
    prompt = (
        "فقط متن دقیق گفتار موجود در این فایل صوتی را به فارسی استاندارد بنویس "
        "(اسامی برنامه‌ها و واژه‌های فنی انگلیسی مثل VS Code، Chrome، Git، Excel را درست بنویس). "
        "هیچ توضیح یا پیش‌وند اضافه ننویس. اگر گفتاری نبود رشته‌ی خالی برگردان."
    )
    parts = [types.Part.from_bytes(data=audio_wav, mime_type="audio/wav"), prompt]
    try:
        cfg = types.GenerateContentConfig(
            temperature=0.0,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=parts,
            config=cfg,
        )
    except Exception:
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=parts,
            config=types.GenerateContentConfig(temperature=0.0),
        )
    return (getattr(resp, "text", None) or "").strip()


def _transcribe_via_openai(audio_wav: bytes, api_key: str, base_url: str) -> str:
    client = _get_cached_openai_stt_client(api_key, base_url)
    resp = client.audio.transcriptions.create(
        model="whisper-1",
        file=("speech.wav", audio_wav, "audio/wav"),
        language="fa",
        prompt=PERSIAN_INITIAL_PROMPT,
    )
    return (getattr(resp, "text", None) or "").strip()


def try_cloud_stt(
    pcm16_bytes: bytes,
    *,
    sample_rate: int,
    settings: Settings,
    keyring_store: KeyringStore,
) -> str | None:
    """Attempt fast high-accuracy cloud STT when Gemini or OpenAI credentials are configured."""
    if settings.stt_mode == "local" or not pcm16_bytes:
        return None
    if settings.provider in ("ollama", "custom") and settings.stt_mode == "auto":
        # Respect local-only provider workflows unless user explicitly picked cloud STT
        return None

    # Normalize audio gain on PCM before uploading so quiet laptop mics transcribe clearly
    arr = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    arr = normalize_speech_gain(arr)
    boosted_pcm = np.clip(np.rint(arr * 32767.0), -32768, 32767).astype(np.int16).tobytes()
    wav_bytes = pcm16_to_wav_bytes(boosted_pcm, sample_rate=sample_rate)

    # Prefer active provider credentials first, then cross-check Gemini/OpenAI keys
    gemini_key = keyring_store.get_api_key("gemini") or keyring_store.get_api_key("gemini_live")
    openai_key = keyring_store.get_api_key("openai")

    attempts: list[tuple[str, str]] = []
    if settings.provider in ("gemini", "gemini_live") and gemini_key:
        attempts.append(("gemini", gemini_key))
    if settings.provider == "openai" and openai_key:
        attempts.append(("openai", openai_key))
    if gemini_key and ("gemini", gemini_key) not in attempts:
        attempts.append(("gemini", gemini_key))
    if openai_key and ("openai", openai_key) not in attempts:
        attempts.append(("openai", openai_key))

    for kind, key in attempts:
        try:
            t0 = time.monotonic()
            if kind == "gemini":
                raw = _transcribe_via_gemini(wav_bytes, key)
            else:
                raw = _transcribe_via_openai(wav_bytes, key, "https://api.openai.com/v1")
            cleaned = normalize_transcript(raw)
            if cleaned:
                logger.info(
                    "Cloud STT (%s) completed in %.0fms", kind, (time.monotonic() - t0) * 1000
                )
                return cleaned
        except Exception as exc:
            logger.debug("Cloud STT (%s) failed, falling back: %s", kind, exc)
    return None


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
    """Lazy-loading faster-whisper transcriber with gain normalization & idle release."""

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
            cpu_threads = min(8, max(2, os.cpu_count() or 4)) if device == "cpu" else 0
            try:
                self._model = WhisperModel(
                    model_ref,
                    device=device,
                    compute_type=ctype,
                    cpu_threads=cpu_threads,
                    download_root=str(self.paths.models_dir),
                )
            except TypeError:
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
        settings: Settings | None = None,
        keyring_store: KeyringStore | None = None,
    ) -> Iterator[TranscriptChunk]:
        """Transcribe PCM16 audio via fast Cloud STT (when enabled) or local faster-whisper."""
        if not pcm16_bytes:
            yield TranscriptChunk(text="", is_final=True)
            return

        if settings is not None and keyring_store is not None:
            cloud_text = try_cloud_stt(
                pcm16_bytes,
                sample_rate=sample_rate,
                settings=settings,
                keyring_store=keyring_store,
            )
            if cloud_text:
                yield TranscriptChunk(text=cloud_text, is_final=True)
                return
            if settings.stt_mode == "cloud":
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
        audio = normalize_speech_gain(audio)

        t0 = time.monotonic()
        model = self.ensure_loaded()
        fast_beam = 1 if ("turbo" in self.model_size or self.model_size == "medium") else 2
        try:
            segments, info = model.transcribe(
                audio,
                language="fa",
                initial_prompt=PERSIAN_INITIAL_PROMPT,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 260, "speech_pad_ms": 160},
                beam_size=fast_beam,
                best_of=fast_beam,
                temperature=(0.0, 0.2),
                condition_on_previous_text=False,
                no_speech_threshold=0.55,
                compression_ratio_threshold=2.4,
            )
        except Exception:
            segments, info = model.transcribe(
                audio,
                language="fa",
                initial_prompt=PERSIAN_INITIAL_PROMPT,
                vad_filter=False,
                beam_size=fast_beam,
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

    def transcribe(
        self,
        pcm16_bytes: bytes,
        *,
        sample_rate: int = SAMPLE_RATE,
        settings: Settings | None = None,
        keyring_store: KeyringStore | None = None,
    ) -> str:
        """Convenience wrapper returning the final normalized transcript string."""
        last_text = ""
        for chunk in self.transcribe_stream(
            pcm16_bytes,
            sample_rate=sample_rate,
            settings=settings,
            keyring_store=keyring_store,
        ):
            last_text = chunk.text
        return last_text
