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

_DEVICE_RATE_CACHE: dict[int | None, int] = {}
_DEVICE_CACHE_LOCK = threading.Lock()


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
        """Open and start the sounddevice RawInputStream (resampling if device rejects 16kHz)."""
        sd = _import_sounddevice()
        self._stop_event.clear()
        device_idx = resolve_input_device_index(self.device_name)

        with _DEVICE_CACHE_LOCK:
            open_rate = _DEVICE_RATE_CACHE.get(device_idx, self.sample_rate)
        open_block = max(1, int(round(open_rate * self.frame_ms / 1000)))

        def _make_callback(src_rate: int) -> Any:
            carry = bytearray()
            frame_bytes = self.frame_samples * 2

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
                raw_bytes = bytes(indata)
                if src_rate != self.sample_rate and raw_bytes:
                    arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32)
                    # Anti-aliasing decimation / box filter when downsampling from 44.1/48/96kHz
                    if src_rate > self.sample_rate:
                        decim = max(2, int(src_rate // self.sample_rate))
                        usable = (arr.size // decim) * decim
                        if usable >= decim and abs((src_rate / decim) - self.sample_rate) <= 400:
                            arr = arr[:usable].reshape(-1, decim).mean(axis=1)
                            chunk = np.clip(np.rint(arr), -32768, 32767).astype(np.int16).tobytes()
                        else:
                            # Mild 3-tap low-pass prior to interpolation (44.1kHz -> 16kHz)
                            if arr.size >= 3:
                                padded = np.pad(arr, 1, mode="edge")
                                arr = 0.25 * padded[:-2] + 0.5 * padded[1:-1] + 0.25 * padded[2:]
                            target_len = max(
                                1, int(round(arr.size * (self.sample_rate / float(src_rate))))
                            )
                            resampled = np.interp(
                                np.linspace(0, max(0, arr.size - 1), target_len),
                                np.arange(arr.size),
                                arr,
                            )
                            chunk = (
                                np.clip(np.rint(resampled), -32768, 32767)
                                .astype(np.int16)
                                .tobytes()
                            )
                    else:
                        target_len = max(
                            1, int(round(arr.size * (self.sample_rate / float(src_rate))))
                        )
                        resampled = np.interp(
                            np.linspace(0, max(0, arr.size - 1), target_len),
                            np.arange(arr.size),
                            arr,
                        )
                        chunk = (
                            np.clip(np.rint(resampled), -32768, 32767).astype(np.int16).tobytes()
                        )
                else:
                    chunk = raw_bytes

                if self.on_level is not None and chunk:
                    self.on_level(compute_rms_level(chunk))

                # Carry over leftover bytes instead of dropping trailing audio between callbacks
                carry.extend(chunk)
                while len(carry) >= frame_bytes:
                    piece = bytes(carry[:frame_bytes])
                    del carry[:frame_bytes]
                    try:
                        self._queue.put_nowait(piece)
                    except queue.Full:
                        try:
                            self._queue.get_nowait()
                            self._queue.put_nowait(piece)
                        except queue.Empty:
                            pass

            return _callback

        try:
            self._stream = sd.RawInputStream(
                samplerate=open_rate,
                blocksize=open_block,
                device=device_idx,
                channels=CHANNELS,
                dtype="int16",
                callback=_make_callback(open_rate),
            )
            with _DEVICE_CACHE_LOCK:
                _DEVICE_RATE_CACHE[device_idx] = open_rate
        except Exception as exc:
            dev_info = sd.query_devices(device_idx, "input")
            fallback_rate = int(round(float(dev_info.get("default_samplerate", 48000))))
            if fallback_rate == open_rate:
                raise
            logger.info(
                "16kHz input failed (%s); falling back to device rate %dHz",
                exc,
                fallback_rate,
            )
            fallback_block = max(1, int(round(fallback_rate * self.frame_ms / 1000)))
            self._stream = sd.RawInputStream(
                samplerate=fallback_rate,
                blocksize=fallback_block,
                device=device_idx,
                channels=CHANNELS,
                dtype="int16",
                callback=_make_callback(fallback_rate),
            )
            with _DEVICE_CACHE_LOCK:
                _DEVICE_RATE_CACHE[device_idx] = fallback_rate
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
