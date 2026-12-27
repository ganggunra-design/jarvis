"""Hands-free desktop input & multi-monitor DPI-aware screen control tools."""

from __future__ import annotations

import base64
import contextlib
import io
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from PIL import Image

from minevoice.desktop.winapi import (
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    VK_MAP,
    DisplayGeometry,
    image_point_to_virtual_screen,
    send_unicode_text,
    send_vk_key,
    virtual_to_absolute_sendinput,
)
from minevoice.tools.registry import ToolContext, ToolResult, tool
from minevoice.tools.system import (
    _describe_hwnd,
    _focus_hwnd,
    get_clipboard_text,
    get_target_external_hwnd,
    set_clipboard_text,
)

logger = logging.getLogger("minevoice.tools.computer")

_EMERGENCY_STOP = threading.Event()
_HELD_VKS: set[int] = set()
_HELD_LOCK = threading.Lock()


def trigger_emergency_stop() -> None:
    """Cancel active computer-use actions and release any held modifier keys."""
    _EMERGENCY_STOP.set()
    release_all_held_keys()


def clear_emergency_stop() -> None:
    """Reset the emergency-stop flag before starting a new operation."""
    _EMERGENCY_STOP.clear()


def is_emergency_stopped() -> bool:
    """Return True if Esc or voice 'stop' halted computer actions."""
    return _EMERGENCY_STOP.is_set()


def release_all_held_keys() -> None:
    """Release every key previously pressed via key_down."""
    with _HELD_LOCK:
        for vk in list(_HELD_VKS):
            with contextlib.suppress(Exception):
                send_vk_key(vk, key_up=True)
        _HELD_VKS.clear()


def _init_pyautogui_failsafe() -> Any:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.02
    return pyautogui


def parse_key_sequence(combo: str) -> list[int]:
    """Map a hotkey string like 'Win+R' or 'Ctrl+Shift+Esc' into Windows VK codes."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("ترکیب کلید نمی‌تواند خالی باشد.")
    codes: list[int] = []
    for part in parts:
        if part not in VK_MAP:
            raise ValueError(f"کلید ناشناخته در نقشه کلیدها: {part}")
        codes.append(VK_MAP[part])
    return codes


def get_displays_geometry() -> list[DisplayGeometry]:
    """Return DisplayGeometry for each connected monitor using mss."""
    import mss

    with mss.MSS() as sct:
        displays: list[DisplayGeometry] = []
        # sct.monitors[0] is the combined virtual screen; 1..N are individual displays
        for idx, mon in enumerate(sct.monitors[1:], start=1):
            displays.append(
                DisplayGeometry(
                    index=idx,
                    left=int(mon["left"]),
                    top=int(mon["top"]),
                    width=int(mon["width"]),
                    height=int(mon["height"]),
                    scale=1.0,
                )
            )
        return displays


def _virtual_bounds() -> tuple[int, int, int, int]:
    import mss

    with mss.MSS() as sct:
        virt = sct.monitors[0]
        return int(virt["left"]), int(virt["top"]), int(virt["width"]), int(virt["height"])


def capture_screen_png_base64(
    *,
    display: int | None = None,
    active_window_only: bool = False,
) -> dict[str, Any]:
    """Capture a display or active window via mss and encode as base64 PNG."""
    import mss

    with mss.MSS() as sct:
        monitors = sct.monitors
        if active_window_only and sys.platform == "win32":
            rect = _get_active_window_rect()
            if rect is not None:
                shot = sct.grab(rect)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                return {
                    "image_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
                    "width": img.width,
                    "height": img.height,
                    "display": 0,
                    "left": rect["left"],
                    "top": rect["top"],
                }

        mon_idx = 1 if display is None else max(1, min(len(monitors) - 1, int(display)))
        if len(monitors) <= 1:
            mon_idx = 0
        mon = monitors[mon_idx]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return {
            "image_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": img.width,
            "height": img.height,
            "display": mon_idx,
            "left": int(mon["left"]),
            "top": int(mon["top"]),
        }


def _restore_external_focus_if_minevoice() -> None:
    """If MineVoice owns OS foreground focus, focus the last active external app first."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if hwnd:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) != os.getpid():
            return
    target = get_target_external_hwnd()
    if target:
        _focus_hwnd(target)
        time.sleep(0.08)


def _get_active_window_rect() -> dict[str, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = get_target_external_hwnd() or int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w <= 10 or h <= 10:
        return None
    return {"left": int(rect.left), "top": int(rect.top), "width": int(w), "height": int(h)}


def _resolve_target_xy(
    x: float,
    y: float,
    *,
    display: int | None = None,
    image_width: int | None = None,
    image_height: int | None = None,
) -> tuple[int, int]:
    displays = get_displays_geometry()
    if not displays:
        return int(round(x)), int(round(y))
    chosen = next((d for d in displays if d.index == display), displays[0])
    img_w = image_width or chosen.width
    img_h = image_height or chosen.height
    return image_point_to_virtual_screen(
        x, y, image_width=img_w, image_height=img_h, display=chosen
    )


def _send_mouse_event(vx: int, vy: int, flags: int, mouse_data: int = 0) -> None:
    if sys.platform != "win32":
        raise RuntimeError("کنترل موس ویندوز فقط روی ویندوز انجام می‌شود.")
    import ctypes

    from minevoice.desktop.winapi import _INPUT, _INPUT_UNION, _MOUSEINPUT

    v_left, v_top, v_w, v_h = _virtual_bounds()
    ax, ay = virtual_to_absolute_sendinput(
        vx,
        vy,
        virtual_left=v_left,
        virtual_top=v_top,
        virtual_width=v_w,
        virtual_height=v_h,
    )
    mi = _MOUSEINPUT(
        dx=ax,
        dy=ay,
        mouseData=mouse_data & 0xFFFFFFFF,
        dwFlags=flags | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        time=0,
        dwExtraInfo=None,
    )
    inp = _INPUT(type=INPUT_MOUSE, ii=_INPUT_UNION(mi=mi))
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _split_text_for_paste(text: str, max_chunk: int = 3500) -> list[str]:
    if len(text) <= max_chunk:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chunk)
        if end < len(text):
            nl = text.rfind("\n", start, end)
            if nl > start + 200:
                end = nl + 1
        chunks.append(text[start:end])
        start = end
    return chunks


def type_unicode_with_clipboard_restore(
    text: str,
    *,
    get_cb: Callable[[], str] = get_clipboard_text,
    set_cb: Callable[[str], bool] = set_clipboard_text,
    paste_fn: Callable[[], None] | None = None,
    unicode_fallback_fn: Callable[[str], None] = send_unicode_text,
) -> str:
    """Type short or long Unicode/Persian text by preserving clipboard, chunk-pasting Ctrl+V, and restoring clipboard."""
    if not text:
        return "empty"
    previous_cb = ""
    try:
        previous_cb = get_cb()
    except Exception:
        previous_cb = ""

    chunks = _split_text_for_paste(text)
    if set_cb(chunks[0]):
        try:
            for idx, chunk in enumerate(chunks):
                if idx > 0 and not set_cb(chunk):
                    unicode_fallback_fn(chunk)
                    continue
                if paste_fn is not None:
                    paste_fn()
                elif sys.platform == "win32":
                    _send_combo_vks(parse_key_sequence("ctrl+v"))
                    time.sleep(0.14 + min(0.45, len(chunk) / 4000.0))
            return "clipboard"
        finally:
            if previous_cb != chunks[-1]:
                with contextlib.suppress(Exception):
                    time.sleep(0.08)
                    set_cb(previous_cb)

    unicode_fallback_fn(text)
    return "sendinput_unicode"


def _send_combo_vks(vk_codes: list[int]) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    from minevoice.desktop.winapi import _INPUT, _INPUT_UNION, _KEYBDINPUT

    inputs: list[_INPUT] = []
    for vk in vk_codes:
        ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=None)
        inputs.append(_INPUT(type=INPUT_KEYBOARD, ii=_INPUT_UNION(ki=ki)))
    for vk in reversed(vk_codes):
        ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=None)
        inputs.append(_INPUT(type=INPUT_KEYBOARD, ii=_INPUT_UNION(ki=ki)))
    arr = (_INPUT * len(inputs))(*inputs)
    ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


@tool(
    name="screen_capture",
    description_fa="گرفتن تصویر صفحه یا پنجره و در صورت درخواست ذخیره به‌عنوان فایل PNG",
    description_en="Capture a screenshot of a monitor or active window and optionally save to a PNG file.",
    risk="read",
    tags=("computer", "screen"),
)
def screen_capture(
    display: int | None = None,
    active_window_only: bool = False,
    save_path: str = "",
) -> ToolResult:
    """Capture screen, optionally save PNG to disk, and return metadata."""
    try:
        cap = capture_screen_png_base64(display=display, active_window_only=active_window_only)
        saved_str = ""
        if save_path.strip():
            from datetime import datetime
            from pathlib import Path

            from minevoice.tools.files import resolve_user_path

            target = resolve_user_path(save_path)
            if target.suffix.lower() != ".png":
                if target.is_dir() or not target.suffix:
                    target.mkdir(parents=True, exist_ok=True)
                    target = target / f"screenshot-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
                else:
                    target = Path(f"{target}.png")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base64.b64decode(cap["image_base64"]))
            saved_str = str(target)
            cap["saved_path"] = saved_str
        msg = f"اسکرین‌شات گرفته شد ({cap['width']}x{cap['height']})."
        if saved_str:
            msg = f"اسکرین‌شات گرفته شد و در {saved_str} ذخیره شد."
        return ToolResult(ok=True, output=msg, data=cap)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در اسکرین‌شات: {exc}")


@tool(
    name="list_displays",
    description_fa="فهرست نمایشگرهای متصل به همراه ابعاد و مختصات",
    description_en="List connected displays with bounds and resolution.",
    risk="read",
    tags=("computer",),
)
def list_displays() -> ToolResult:
    """List connected monitors."""
    try:
        displays = get_displays_geometry()
        lines = [
            f"نمایشگر {d.index}: {d.width}x{d.height} در ({d.left}, {d.top}) مقیاس {d.scale}"
            for d in displays
        ]
        return ToolResult(
            ok=True, output="\n".join(lines), data={"displays": [asdict(d) for d in displays]}
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="get_active_window",
    description_fa="گرفتن عنوان و مشخصات پنجره‌ی فعال کنونی",
    description_en="Get the title and bounds of the currently focused window.",
    risk="read",
    tags=("computer",),
)
def get_active_window() -> ToolResult:
    """Return active external window title, process, and geometry."""
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="فقط در ویندوز پشتیبانی می‌شود.")
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = get_target_external_hwnd() or int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return ToolResult(ok=False, output="", error="پنجره‌ی فعالی نیست.")
    info = _describe_hwnd(hwnd)
    rect = _get_active_window_rect() or {}
    return ToolResult(
        ok=True,
        output=info["title"],
        data={"title": info["title"], "process": info["process"], "rect": rect},
    )


@tool(
    name="mouse_move",
    description_fa="حرکت دادن نشانگر موس به مختصات مشخص",
    description_en="Move mouse cursor to (x, y) in display coordinates.",
    risk="write",
    tags=("computer",),
)
def mouse_move(x: int, y: int, display: int | None = None) -> ToolResult:
    """Move mouse pointer to display coordinates."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    try:
        vx, vy = _resolve_target_xy(x, y, display=display)
        _send_mouse_event(vx, vy, MOUSEEVENTF_MOVE)
        return ToolResult(ok=True, output=f"موس به ({vx}, {vy}) رفت.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="mouse_click",
    description_fa="کلیک موس در مختصات مشخص (چپ، راست یا وسط)",
    description_en="Click mouse button ('left', 'right', 'middle') at (x, y).",
    risk="write",
    tags=("computer",),
)
def mouse_click(x: int, y: int, button: str = "left", display: int | None = None) -> ToolResult:
    """Click mouse at (x, y) in DPI-aware virtual coordinates."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    btn = button.strip().lower()
    btn_map = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }
    if btn not in btn_map:
        return ToolResult(ok=False, output="", error=f"دکمه‌ی موس نامعتبر: {button}")
    try:
        vx, vy = _resolve_target_xy(x, y, display=display)
        down_flag, up_flag = btn_map[btn]
        _send_mouse_event(vx, vy, MOUSEEVENTF_MOVE)
        _send_mouse_event(vx, vy, down_flag)
        _send_mouse_event(vx, vy, up_flag)
        return ToolResult(ok=True, output=f"کلیک {btn} در ({vx}, {vy}) انجام شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="mouse_double_click",
    description_fa="دابل‌کلیک چپ در مختصات مشخص",
    description_en="Double-click left mouse button at (x, y).",
    risk="write",
    tags=("computer",),
)
def mouse_double_click(x: int, y: int, display: int | None = None) -> ToolResult:
    """Double-click at (x, y)."""
    res1 = mouse_click(x, y, button="left", display=display)
    if not res1.ok:
        return res1
    time.sleep(0.06)
    return mouse_click(x, y, button="left", display=display)


@tool(
    name="mouse_right_click",
    description_fa="راست‌کلیک در مختصات مشخص",
    description_en="Right-click mouse at (x, y).",
    risk="write",
    tags=("computer",),
)
def mouse_right_click(x: int, y: int, display: int | None = None) -> ToolResult:
    """Right-click at (x, y)."""
    return mouse_click(x, y, button="right", display=display)


@tool(
    name="mouse_drag",
    description_fa="کشیدن و رهاکردن موس از نقطه‌ی اول به نقطه‌ی دوم",
    description_en="Drag mouse from (x1, y1) to (x2, y2).",
    risk="write",
    tags=("computer",),
)
def mouse_drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    display: int | None = None,
) -> ToolResult:
    """Drag left mouse button from (x1, y1) to (x2, y2)."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    try:
        vx1, vy1 = _resolve_target_xy(x1, y1, display=display)
        vx2, vy2 = _resolve_target_xy(x2, y2, display=display)
        _send_mouse_event(vx1, vy1, MOUSEEVENTF_MOVE)
        _send_mouse_event(vx1, vy1, MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.05)
        _send_mouse_event(vx2, vy2, MOUSEEVENTF_MOVE)
        time.sleep(0.05)
        _send_mouse_event(vx2, vy2, MOUSEEVENTF_LEFTUP)
        return ToolResult(ok=True, output=f"کشیدن از ({vx1}, {vy1}) به ({vx2}, {vy2}) انجام شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="mouse_scroll",
    description_fa="اسکرول صفحه در مختصات مشخص (مقدار مثبت بالا، منفی پایین)",
    description_en="Scroll mouse wheel at (x, y); positive scrolls up, negative scrolls down.",
    risk="read",
    tags=("computer",),
)
def mouse_scroll(x: int, y: int, amount: int = -360, display: int | None = None) -> ToolResult:
    """Scroll mouse wheel at (x, y)."""
    try:
        vx, vy = _resolve_target_xy(x, y, display=display)
        _send_mouse_event(vx, vy, MOUSEEVENTF_MOVE)
        _send_mouse_event(vx, vy, MOUSEEVENTF_WHEEL, mouse_data=int(amount))
        return ToolResult(ok=True, output=f"اسکرول به مقدار {amount} انجام شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="press_keys",
    description_fa="فشردن کلید یا ترکیب کلید ویندوز (مثل win+r یا ctrl+s یا enter)",
    description_en="Press a key or key combination like 'win+r', 'alt+tab', 'ctrl+l', 'enter'.",
    risk="write",
    tags=("computer",),
)
def press_keys(combo: str) -> ToolResult:
    """Press and release a hotkey combination."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    try:
        vks = parse_key_sequence(combo)
        _restore_external_focus_if_minevoice()
        _send_combo_vks(vks)
        return ToolResult(ok=True, output=f"کلید {combo} فشرده شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="key_down",
    description_fa="نگه‌داشتن یک کلید صفحه‌کلید",
    description_en="Hold down a single keyboard key.",
    risk="write",
    tags=("computer",),
)
def key_down(key: str) -> ToolResult:
    """Press and hold a key until key_up or emergency stop."""
    try:
        vks = parse_key_sequence(key)
        if len(vks) != 1:
            return ToolResult(ok=False, output="", error="فقط یک کلید مجاز است.")
        vk = vks[0]
        send_vk_key(vk, key_up=False)
        with _HELD_LOCK:
            _HELD_VKS.add(vk)
        return ToolResult(ok=True, output=f"کلید {key} نگه داشته شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="key_up",
    description_fa="رها کردن یک کلید نگه‌داشته‌شده",
    description_en="Release a held keyboard key.",
    risk="write",
    tags=("computer",),
)
def key_up(key: str) -> ToolResult:
    """Release a previously held key."""
    try:
        vks = parse_key_sequence(key)
        if len(vks) != 1:
            return ToolResult(ok=False, output="", error="فقط یک کلید مجاز است.")
        vk = vks[0]
        send_vk_key(vk, key_up=True)
        with _HELD_LOCK:
            _HELD_VKS.discard(vk)
        return ToolResult(ok=True, output=f"کلید {key} رها شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="type_text",
    description_fa="تایپ متن فارسی یا انگلیسی در پنجره‌ی فعال با حفظ کلیپ‌بورد کاربر",
    description_en="Type Unicode/Persian text into the active window while preserving the clipboard.",
    risk="write",
    tags=("computer",),
)
def type_text(text: str) -> ToolResult:
    """Type Unicode/Persian text cleanly via clipboard restore + Ctrl+V or SendInput Unicode."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    if sys.platform != "win32":
        return ToolResult(
            ok=False, output="", error="تایپ روی دسکتاپ فقط در ویندوز پشتیبانی می‌شود."
        )
    _restore_external_focus_if_minevoice()
    method = type_unicode_with_clipboard_restore(text)
    return ToolResult(ok=True, output=f"متن تایپ شد ({method}).")


@tool(
    name="dictate",
    description_fa="دیکته و نوشتن متن طولانی یا ایمیل و پیام در پنجره‌ی فعال (با امکان پاک کردن قبلی یا زدن Enter)",
    description_en="Dictate short or long Persian/English prose into the active window, optionally replacing selection or pressing Enter.",
    risk="write",
    tags=("computer", "writing"),
)
def dictate(text: str, clear_first: bool = False, press_enter: bool = False) -> ToolResult:
    """Dictate long text seamlessly into any active window without touching the keyboard."""
    if is_emergency_stopped():
        return ToolResult(ok=False, output="", error="توقف اضطراری فعال است.")
    if sys.platform != "win32":
        return ToolResult(
            ok=False, output="", error="تایپ روی دسکتاپ فقط در ویندوز پشتیبانی می‌شود."
        )
    _restore_external_focus_if_minevoice()
    if clear_first:
        _send_combo_vks(parse_key_sequence("ctrl+a"))
        time.sleep(0.05)
    method = type_unicode_with_clipboard_restore(text)
    if press_enter:
        time.sleep(0.05)
        _send_combo_vks(parse_key_sequence("enter"))
    return ToolResult(
        ok=True,
        output=f"متن ({len(text)} کاراکتر) با موفقیت نوشته شد ({method}).",
        data={"chars": len(text), "method": method},
    )


@tool(
    name="wait_ms",
    description_fa="صبر کردن به اندازه‌ی چند میلی‌ثانیه بین دو عملیات",
    description_en="Wait for a bounded duration in milliseconds.",
    risk="read",
    tags=("computer",),
)
def wait_ms(ms: int = 500, ctx: ToolContext | None = None) -> ToolResult:
    """Wait up to 10 seconds with cancellation check."""
    bounded = max(50, min(10_000, int(ms)))
    end = time.monotonic() + bounded / 1000.0
    while time.monotonic() < end:
        if (ctx is not None and ctx.is_cancelled) or is_emergency_stopped():
            return ToolResult(ok=False, output="", error="انتظار لغو شد.")
        time.sleep(0.05)
    return ToolResult(ok=True, output=f"{bounded} میلی‌ثانیه صبر انجام شد.")


@tool(
    name="wait_for_window",
    description_fa="صبر کردن تا پنجره‌ای با عنوان مشخص ظاهر شود",
    description_en="Wait until a window matching title appears or timeout expires.",
    risk="read",
    tags=("computer",),
    timeout_sec=35.0,
)
def wait_for_window(
    title: str, timeout_sec: float = 10.0, ctx: ToolContext | None = None
) -> ToolResult:
    """Poll open windows until matching title appears."""
    from minevoice.tools.apps import list_open_windows

    needle = title.strip().lower()
    deadline = time.monotonic() + max(1.0, min(30.0, timeout_sec))
    while time.monotonic() < deadline:
        if (ctx is not None and ctx.is_cancelled) or is_emergency_stopped():
            return ToolResult(ok=False, output="", error="انتظار برای پنجره لغو شد.")
        res = list_open_windows()
        if res.ok and needle in res.output.lower():
            return ToolResult(ok=True, output=f"پنجره «{title}» پیدا شد.")
        time.sleep(0.3)
    return ToolResult(ok=False, output="", error=f"پنجره «{title}» در زمان تعیین‌شده باز نشد.")


@tool(
    name="wait_for_ui_element",
    description_fa="صبر کردن تا یک عنصر مشخص در پنجره با UIA پیدا شود",
    description_en="Wait until a UI Automation element appears in a window.",
    risk="read",
    tags=("computer", "uia"),
    timeout_sec=35.0,
)
def wait_for_ui_element(
    window_title: str,
    element_name_or_id: str,
    timeout_sec: float = 10.0,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Poll UIA tree until an element appears."""
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="UIA فقط در ویندوز در دسترس است.")
    from minevoice.tools.ui_automation import _find_element, _find_window, _get_uia

    auto = _get_uia()
    deadline = time.monotonic() + max(1.0, min(30.0, timeout_sec))
    while time.monotonic() < deadline:
        if (ctx is not None and ctx.is_cancelled) or is_emergency_stopped():
            return ToolResult(ok=False, output="", error="انتظار لغو شد.")
        with auto.UIAutomationInitializerInThread():
            win = _find_window(auto, window_title) if window_title else auto.GetForegroundWindow()
            if win is not None and _find_element(win, element_name_or_id) is not None:
                return ToolResult(ok=True, output=f"عنصر «{element_name_or_id}» آماده است.")
        time.sleep(0.3)
    return ToolResult(ok=False, output="", error=f"عنصر «{element_name_or_id}» پیدا نشد.")
