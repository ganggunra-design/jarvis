"""16kHz mono microphone capture and RMS audio level metering via sounddevice."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

logger = logging.getLogger("minevoice.audio.capture")

SAMPLE_RATE = 16_000
CHANNELS = 1
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 320 samples per 20ms frame


@dataclass(frozen=True, slots=True)
class AudioInputDevice:
    """Metadata describing an available microphone input device."""

    index: int
    name: str
    max_input_channels: int
    default_samplerate: float


def _import_sounddevice() -> Any:
    """Import sounddevice lazily so headless environments without PortAudio do not crash."""
    import sounddevice as sd

    return sd


def list_input_devices() -> list[AudioInputDevice]:
    """Enumerate available microphone input devices."""
    try:
        sd = _import_sounddevice()
        devices = sd.query_devices()
    except Exception as exc:
        logger.warning("Failed to list audio input devices: %s", exc)
        return []

    result: list[AudioInputDevice] = []
    for idx, dev in enumerate(devices):
        max_in = int(dev.get("max_input_channels", 0))
        if max_in > 0:
            result.append(
                AudioInputDevice(
                    index=idx,
                    name=str(dev.get("name", f"Device {idx}")),
                    max_input_channels=max_in,
                    default_samplerate=float(dev.get("default_samplerate", SAMPLE_RATE)),
                )
            )
    return result


def resolve_input_device_index(device_name: str | None) -> int | None:
    """Resolve a configured device name substring to a PortAudio device index."""
    if not device_name:
        return None
    needle = device_name.strip().lower()
    for dev in list_input_devices():
        if needle in dev.name.lower():
            return dev.index
    return None


def compute_rms_level(pcm16_bytes: bytes) -> float:
    """Return normalized RMS audio level in [0.0, 1.0] from 16-bit PCM bytes."""
    if not pcm16_bytes:
        return 0.0
    samples = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(samples)))) / 32768.0
    return max(0.0, min(1.0, rms * 4.0))


class AudioCapturer:
    """Streams 16kHz mono PCM16 frames from the selected microphone."""

    def __init__(
        self,
        *,
        device_name: str | None = None,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        self.device_name = device_name
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_samples = sample_rate * frame_ms // 1000
        self.on_level = on_level

        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=250)
        self._stop_event = threading.Event()
        self._stream: Any = None

    def start(self) -> None:
        """Open and start the sounddevice RawInputStream."""
        sd = _import_sounddevice()
        self._stop_event.clear()
        device_idx = resolve_input_device_index(self.device_name)

        def _callback(
            indata: bytes,
            _frames: int,
            _time_info: object,
            status: object,
        ) -> None:
            if status:
                logger.debug("Audio input status: %s", status)
            if self._stop_event.is_set():
                return
            chunk = bytes(indata)
            if self.on_level is not None:
                self.on_level(compute_rms_level(chunk))
            try:
                self._queue.put_nowait(chunk)
            except queue.Full:
                # Drop oldest frame if consumer lags slightly
                try:
                    self._queue.get_nowait()
                    self._queue.put_nowait(chunk)
                except queue.Empty:
                    pass

        self._stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=self.frame_samples,
            device=device_idx,
            channels=CHANNELS,
            dtype="int16",
            callback=_callback,
        )
        self._stream.start()

    def read_frame(self, timeout: float = 0.1) -> bytes | None:
        """Read the next 20ms PCM16 frame or return None on timeout/stop."""
        if self._stop_event.is_set():
            return None
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def stop(self) -> None:
        """Stop and close the microphone stream."""
        self._stop_event.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:
                logger.debug("Error closing input stream: %s", exc)
            finally:
                self._stream = None
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break


def measure_microphone_level(
    *,
    device_name: str | None = None,
    duration_sec: float = 0.5,
) -> float:
    """Capture a short sample and return peak RMS level in [0.0, 1.0]."""
    sd = _import_sounddevice()
    device_idx = resolve_input_device_index(device_name)
    frames = max(1, int(SAMPLE_RATE * duration_sec))
    data = sd.rec(
        frames, samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16", device=device_idx
    )
    sd.wait()
    return compute_rms_level(np.asarray(data, dtype=np.int16).tobytes())
