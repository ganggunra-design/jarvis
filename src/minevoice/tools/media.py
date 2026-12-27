"""Volume and media playback control tools for Windows."""

from __future__ import annotations

import sys

from minevoice.desktop.winapi import VK_MAP, send_vk_key
from minevoice.tools.registry import ToolResult, tool


def _send_vk_tap(name: str) -> None:
    vk = VK_MAP[name]
    send_vk_key(vk, key_up=False)
    send_vk_key(vk, key_up=True)


def _get_pycaw_endpoint() -> object | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]
        from pycaw.pycaw import (  # type: ignore[import-not-found]
            AudioUtilities,
            IAudioEndpointVolume,
        )

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))
    except Exception:
        return None


@tool(
    name="set_volume",
    description_fa="تنظیم دقیق صدای سیستم بین ۰ تا ۱۰۰ درصد",
    description_en="Set Windows master audio volume percentage (0 to 100).",
    risk="read",
    tags=("media", "audio"),
)
def set_volume(percent: int) -> ToolResult:
    """Set system master volume to an exact percentage."""
    clamped = max(0, min(100, int(percent)))
    endpoint = _get_pycaw_endpoint()
    if endpoint is not None:
        endpoint.SetMasterVolumeLevelScalar(clamped / 100.0, None)  # type: ignore[attr-defined]
        return ToolResult(ok=True, output=f"صدا روی {clamped} درصد تنظیم شد.")
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="تنظیم صدا فقط در ویندوز پشتیبانی می‌شود.")
    return ToolResult(ok=False, output="", error="رابط کنترل صدای pycaw در دسترس نیست.")


@tool(
    name="change_volume",
    description_fa="کم یا زیاد کردن صدای سیستم به مقدار مشخص (مثلاً +10 یا -15)",
    description_en="Adjust system volume up or down by a delta percentage.",
    risk="read",
    tags=("media", "audio"),
)
def change_volume(delta_percent: int = -10) -> ToolResult:
    """Increase or decrease system volume by delta_percent."""
    endpoint = _get_pycaw_endpoint()
    if endpoint is not None:
        current = int(round(endpoint.GetMasterVolumeLevelScalar() * 100))  # type: ignore[attr-defined]
        target = max(0, min(100, current + int(delta_percent)))
        endpoint.SetMasterVolumeLevelScalar(target / 100.0, None)  # type: ignore[attr-defined]
        return ToolResult(ok=True, output=f"صدا به {target} درصد تغییر یافت.")

    if sys.platform == "win32":
        steps = max(1, min(20, abs(int(delta_percent)) // 2))
        key = "volume_up" if delta_percent > 0 else "volume_down"
        for _ in range(steps):
            _send_vk_tap(key)
        return ToolResult(ok=True, output="میزان صدا تغییر داده شد.")
    return ToolResult(ok=False, output="", error="تنظیم صدا فقط در ویندوز پشتیبانی می‌شود.")


@tool(
    name="get_volume",
    description_fa="دریافت درصد فعلی صدای سیستم و وضعیت قطع صدا",
    description_en="Get current Windows master audio volume percentage and mute state.",
    risk="read",
    tags=("media", "audio"),
)
def get_volume() -> ToolResult:
    """Return current master volume percentage and mute state."""
    endpoint = _get_pycaw_endpoint()
    if endpoint is not None:
        level = int(round(endpoint.GetMasterVolumeLevelScalar() * 100))  # type: ignore[attr-defined]
        muted = bool(endpoint.GetMute())  # type: ignore[attr-defined]
        state_txt = "قطع (میوت)" if muted else "وصل"
        return ToolResult(
            ok=True,
            output=f"صدای سیستم {level} درصد است ({state_txt}).",
            data={"percent": level, "muted": muted},
        )
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="خواندن صدا فقط در ویندوز پشتیبانی می‌شود.")
    return ToolResult(ok=False, output="", error="رابط کنترل صدای pycaw در دسترس نیست.")


@tool(
    name="mute_volume",
    description_fa="قطع یا وصل کردن صدای سیستم",
    description_en="Mute or unmute Windows master audio.",
    risk="read",
    tags=("media", "audio"),
)
def mute_volume(mute: bool = True) -> ToolResult:
    """Mute or unmute system volume."""
    endpoint = _get_pycaw_endpoint()
    if endpoint is not None:
        endpoint.SetMute(int(mute), None)  # type: ignore[attr-defined]
        return ToolResult(ok=True, output="صدا قطع شد." if mute else "صدا وصل شد.")
    if sys.platform == "win32":
        _send_vk_tap("volume_mute")
        return ToolResult(ok=True, output="وضعیت قطع صدا تغییر کرد.")
    return ToolResult(ok=False, output="", error="کنترل صدا فقط در ویندوز پشتیبانی می‌شود.")


@tool(
    name="media_control",
    description_fa="پخش، توقف، آهنگ بعدی یا قبلی رسانه",
    description_en="Control media playback: play_pause, next, previous, or stop.",
    risk="read",
    tags=("media",),
)
def media_control(action: str) -> ToolResult:
    """Send media transport key (play_pause, next, previous, stop)."""
    mapping = {
        "play_pause": "media_play_pause",
        "play": "media_play_pause",
        "pause": "media_play_pause",
        "پخش": "media_play_pause",
        "مکث": "media_play_pause",
        "next": "media_next",
        "بعدی": "media_next",
        "previous": "media_prev",
        "prev": "media_prev",
        "قبلی": "media_prev",
        "stop": "media_stop",
        "توقف": "media_stop",
    }
    vk_name = mapping.get(action.strip().lower())
    if vk_name is None:
        return ToolResult(ok=False, output="", error=f"عملکرد رسانه‌ای ناشناخته: {action}")
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="کنترل رسانه فقط در ویندوز پشتیبانی می‌شود.")
    _send_vk_tap(vk_name)
    return ToolResult(ok=True, output=f"فرمان رسانه ({action}) ارسال شد.")
