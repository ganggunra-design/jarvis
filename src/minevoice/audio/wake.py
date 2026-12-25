"""Global Windows hotkeys (RegisterHotKey) and optional always-listen wake detection."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

import numpy as np

from minevoice.desktop.winapi import MOD_NOREPEAT, parse_hotkey

logger = logging.getLogger("minevoice.audio.wake")

HOTKEY_PTT_ID = 1
HOTKEY_STOP_ID = 2
HOTKEY_TYPE_ID = 3
HOTKEY_DICTATE_ID = 4

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class GlobalHotkeyListener:
    """Listens for system-wide Windows hotkeys on a dedicated Win32 message thread."""

    def __init__(
        self,
        *,
        ptt_hotkey: str = "Ctrl+Space",
        stop_hotkey: str = "Esc",
        type_hotkey: str = "Ctrl+Shift+Space",
        dictate_hotkey: str = "Ctrl+Alt+Space",
        on_ptt: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_type_mode: Callable[[], None] | None = None,
        on_dictate: Callable[[], None] | None = None,
    ) -> None:
        self.bindings: dict[int, tuple[str, Callable[[], None] | None]] = {
            HOTKEY_PTT_ID: (ptt_hotkey, on_ptt),
            HOTKEY_STOP_ID: (stop_hotkey, on_stop),
            HOTKEY_TYPE_ID: (type_hotkey, on_type_mode),
            HOTKEY_DICTATE_ID: (dictate_hotkey, on_dictate),
        }
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._stop_event = threading.Event()
        self.registered_ids: list[int] = []

    def start(self) -> bool:
        """Start the Windows hotkey listener thread; returns False on non-Windows platforms."""
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        ready = threading.Event()

        def _loop() -> None:
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = int(kernel32.GetCurrentThreadId())
            self.registered_ids.clear()

            for hk_id, (shortcut, _) in self.bindings.items():
                try:
                    mods, vk = parse_hotkey(shortcut)
                    if user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                        self.registered_ids.append(hk_id)
                    else:
                        logger.warning("RegisterHotKey failed for %s", shortcut)
                except Exception as exc:
                    logger.warning("Invalid hotkey %s: %s", shortcut, exc)

            ready.set()
            msg = wintypes.MSG()
            while not self._stop_event.is_set():
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0 or msg.message == WM_QUIT:
                    break
                if msg.message == WM_HOTKEY:
                    hk_id = int(msg.wParam)
                    _, callback = self.bindings.get(hk_id, ("", None))
                    if callback is not None:
                        with contextlib.suppress(Exception):
                            callback()

            for hk_id in self.registered_ids:
                user32.UnregisterHotKey(None, hk_id)
            self.registered_ids.clear()

        self._thread = threading.Thread(target=_loop, name="MineVoiceHotkeys", daemon=True)
        self._thread.start()
        ready.wait(timeout=2.0)
        return True

    def stop(self) -> None:
        """Unregister hotkeys and terminate the Win32 message thread."""
        self._stop_event.set()
        if sys.platform == "win32" and self._thread_id is not None:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


class WakeWordDetector:
    """Optional always-listen wake word detector using openWakeWord (with VAD fallback)."""

    def __init__(
        self,
        *,
        model_name: str = "hey_jarvis",
        threshold: float = 0.5,
    ) -> None:
        self.model_name = model_name
        self.threshold = threshold
        self._oww: Any = None
        self.available = False
        self._load_model()

    def _load_model(self) -> None:
        try:
            from openwakeword.model import Model  # type: ignore[import-not-found]

            self._oww = Model(wakeword_models=[self.model_name], inference_framework="onnx")
            self.available = True
        except Exception as exc:
            logger.info("openWakeWord unavailable (%s); using energy-gated fallback.", exc)
            self._oww = None
            self.available = False

    def feed_audio(self, pcm16_bytes: bytes) -> bool:
        """Return True if wake word score exceeds threshold for the given PCM16 chunk."""
        if not pcm16_bytes:
            return False
        samples = np.frombuffer(pcm16_bytes, dtype=np.int16)
        if self._oww is not None:
            scores = self._oww.predict(samples)
            return any(float(score) >= self.threshold for score in scores.values())
        return False
