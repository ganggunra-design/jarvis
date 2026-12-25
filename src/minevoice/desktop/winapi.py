"""Windows API wrappers: DPI awareness, named mutex, SendInput, and RegisterHotKey parsing."""

from __future__ import annotations

import contextlib
import ctypes
import sys
from dataclasses import dataclass

# Windows constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)


@dataclass(frozen=True, slots=True)
class DisplayGeometry:
    """Bounds and DPI scale of a display monitor in virtual screen coordinates."""

    index: int
    left: int
    top: int
    width: int
    height: int
    scale: float = 1.0


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    """Parse a shortcut string like 'Ctrl+Alt+Space' into (win_modifiers, vk_code)."""
    parts = [part.strip().lower() for part in hotkey.split("+") if part.strip()]
    if not parts:
        raise ValueError("میان‌بر صفحه‌کلید نمی‌تواند خالی باشد.")
    mods = 0
    key_name: str | None = None
    for part in parts:
        if part in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in {"win", "super", "meta"}:
            mods |= MOD_WIN
        else:
            if key_name is not None:
                raise ValueError(f"بیش از یک کلید اصلی در میان‌بر: {hotkey}")
            key_name = part
    if key_name is None or key_name not in VK_MAP:
        raise ValueError(f"کلید ناشناخته در میان‌بر: {hotkey}")
    return mods, VK_MAP[key_name]


def image_point_to_virtual_screen(
    image_x: float,
    image_y: float,
    *,
    image_width: int,
    image_height: int,
    display: DisplayGeometry,
) -> tuple[int, int]:
    """Convert pixel coordinates inside a captured display image to virtual desktop pixels."""
    if image_width <= 0 or image_height <= 0:
        raise ValueError("ابعاد تصویر باید مثبت باشد.")
    clamped_x = max(0.0, min(float(image_x), float(image_width - 1)))
    clamped_y = max(0.0, min(float(image_y), float(image_height - 1)))
    scale_x = display.width / float(image_width)
    scale_y = display.height / float(image_height)
    vx = int(round(display.left + clamped_x * scale_x))
    vy = int(round(display.top + clamped_y * scale_y))
    return vx, vy


def virtual_to_absolute_sendinput(
    vx: int,
    vy: int,
    *,
    virtual_left: int,
    virtual_top: int,
    virtual_width: int,
    virtual_height: int,
) -> tuple[int, int]:
    """Convert virtual desktop pixels to 0..65535 normalized coordinates for SendInput."""
    if virtual_width <= 0 or virtual_height <= 0:
        raise ValueError("ابعاد دسکتاپ مجازی نامعتبر است.")
    norm_x = int(round(((vx - virtual_left) * 65535) / max(1, virtual_width - 1)))
    norm_y = int(round(((vy - virtual_top) * 65535) / max(1, virtual_height - 1)))
    return max(0, min(65535, norm_x)), max(0, min(65535, norm_y))


def enable_per_monitor_dpi_awareness() -> bool:
    """Enable Windows per-monitor DPI awareness v2 if running on Windows."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if hasattr(
            user32, "SetProcessDpiAwarenessContext"
        ) and user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        return False


class SingleInstanceMutex:
    """Windows named mutex guard to ensure only one MineVoice instance runs."""

    def __init__(self, name: str = "Local\\MineVoiceSingleInstanceMutex") -> None:
        self.name = name
        self._handle: int | None = None
        self.already_running = False

    def acquire(self) -> bool:
        """Acquire named mutex on Windows; returns True if primary instance."""
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            return True
        last_error = kernel32.GetLastError()
        # ERROR_ALREADY_EXISTS = 183
        if last_error == 183:
            kernel32.CloseHandle(handle)
            self.already_running = True
            return False
        self._handle = int(handle)
        return True

    def release(self) -> None:
        """Release the Windows named mutex if held."""
        if sys.platform == "win32" and self._handle is not None:
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None


if sys.platform == "win32":
    ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("ii", _INPUT_UNION)]


def send_unicode_text(text: str) -> None:
    """Type arbitrary Unicode/Persian text via Windows SendInput KEYEVENTF_UNICODE."""
    if sys.platform != "win32" or not text:
        return
    inputs: list[_INPUT] = []
    for ch in text:
        code = ord(ch)
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=None)
            inputs.append(_INPUT(type=INPUT_KEYBOARD, ii=_INPUT_UNION(ki=ki)))
    arr = (_INPUT * len(inputs))(*inputs)
    ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def send_vk_key(vk_code: int, *, key_up: bool = False) -> None:
    """Press or release a virtual key code using Windows SendInput."""
    if sys.platform != "win32":
        return
    flags = KEYEVENTF_KEYUP if key_up else 0
    ki = _KEYBDINPUT(wVk=vk_code, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
    inp = _INPUT(type=INPUT_KEYBOARD, ii=_INPUT_UNION(ki=ki))
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def set_windows_autostart(enabled: bool, exe_command: str | None = None) -> bool:
    """Enable or disable launching MineVoice on Windows user login via HKCU Run key."""
    if sys.platform != "win32":
        return False
    import winreg

    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            cmd = exe_command or f'"{sys.executable}" -m minevoice --minimized'
            winreg.SetValueEx(key, "MineVoice", 0, winreg.REG_SZ, cmd)
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, "MineVoice")
    return True
