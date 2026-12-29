"""Zero-latency deterministic fast-path for unambiguous everyday OS/tab/media/app commands."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from minevoice.safety import check_blacklist
from minevoice.tools.registry import ToolContext, ToolRegistry, ToolResult

_MULTI_STEP_HINTS = (
    " و ",
    "سپس",
    "بعدش",
    "گوگل",
    "دانلود",
    "نصب",
    "بنویس",
    "تایپ",
    "اکسل",
    "ورد",
    "فایل",
    "گزارش",
    "پروژه",
    "کد",
    "جستجو",
    "سرچ",
    "چرا",
    "چطور",
    "توضیح",
    "خلاصه",
    "؟",
    "?",
)

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

_APP_LAUNCH_MAP: dict[str, str] = {
    "نوت‌پد": "notepad",
    "نوت پد": "notepad",
    "دفترچه یادداشت": "notepad",
    "notepad": "notepad",
    "ماشین حساب": "calc",
    "ماشین‌حساب": "calc",
    "calculator": "calc",
    "کروم": "chrome",
    "گوگل کروم": "chrome",
    "chrome": "chrome",
    "ادج": "msedge",
    "مایکروسافت ادج": "msedge",
    "edge": "msedge",
    "فایرفاکس": "firefox",
    "firefox": "firefox",
    "وی‌اس‌کد": "code",
    "وی اس کد": "code",
    "vs code": "code",
    "vscode": "code",
    "ترمینال": "wt",
    "پاورشل": "powershell",
    "powershell": "powershell",
    "اکسل": "excel",
    "excel": "excel",
    "ورد": "winword",
    "پاورپوینت": "powerpnt",
    "تنظیمات ویندوز": "تنظیمات",
    "تنظیمات سیستم": "تنظیمات",
    "فایل اکسپلورر": "explorer",
    "اکسپلورر": "explorer",
    "تلگرام": "telegram",
    "دیسکورد": "discord",
    "اسپاتیفای": "spotify",
}


@dataclass(frozen=True, slots=True)
class FastPathMatch:
    """Matched deterministic tool invocation."""

    tool_name: str
    arguments: dict[str, object]


def _normalize_text(text: str) -> str:
    cleaned = text.translate(_PERSIAN_DIGITS).strip()
    cleaned = re.sub(r"[.!،؛]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def match_fast_local_command(text: str) -> FastPathMatch | None:
    """Match simple unambiguous single-intent commands to skip cloud LLM latency."""
    cleaned = _normalize_text(text)
    if not cleaned or len(cleaned.split()) > 7:
        return None
    lower = cleaned.lower()

    # Never intercept multi-step or complex intents
    padded = f" {lower} "
    if any(hint in padded or hint in lower for hint in _MULTI_STEP_HINTS):
        return None

    # Browser active tab shortcuts
    if any(
        p in lower
        for p in (
            "تب فعلی رو ببند",
            "تب فعلی را ببند",
            "این تب رو ببند",
            "این تب را ببند",
            "تب رو ببند",
            "تب را ببند",
            "بستن تب",
            "close active tab",
            "close tab",
        )
    ):
        return FastPathMatch("close_active_tab", {})

    if any(p in lower for p in ("تب جدید", "تب نو", "new tab")):
        return FastPathMatch("browser_tab_control", {"action": "new"})
    if any(p in lower for p in ("تب بعدی", "برو تب بعد", "next tab")):
        return FastPathMatch("browser_tab_control", {"action": "next"})
    if any(p in lower for p in ("تب قبلی", "برو تب قبل", "previous tab", "prev tab")):
        return FastPathMatch("browser_tab_control", {"action": "prev"})
    if any(p in lower for p in ("صفحه رو رفرش", "رفرش کن", "تازه‌سازی صفحه", "refresh page")):
        return FastPathMatch("browser_tab_control", {"action": "refresh"})

    # Volume & mute
    if any(
        p in lower
        for p in (
            "صدا رو قطع کن",
            "صدای سیستم رو قطع",
            "میوت کن",
            "بی‌صدا کن",
            "mute volume",
            "mute",
        )
    ):
        return FastPathMatch("mute_volume", {"mute": True})
    if any(
        p in lower
        for p in ("صدا رو وصل کن", "صدای سیستم رو وصل", "آنمیوت", "صدا رو باز کن", "unmute")
    ):
        return FastPathMatch("mute_volume", {"mute": False})

    vol_num = re.search(r"(?:صدا|ولوم|volume).*?(\d{1,3})", lower)
    if vol_num and any(k in lower for k in ("روی", "بذار", "بگذار", "تنظیم", "به", "set")):
        pct = max(0, min(100, int(vol_num.group(1))))
        return FastPathMatch("set_volume", {"percent": pct})

    if any(p in lower for p in ("صدا رو زیاد", "صدا زیاد", "بلندتر کن", "صدا بیشتر", "volume up")):
        return FastPathMatch("change_volume", {"delta_percent": 12})
    if any(p in lower for p in ("صدا رو کم", "صدا کم", "آروم‌تر کن", "صدا کمتر", "volume down")):
        return FastPathMatch("change_volume", {"delta_percent": -12})

    # Media transport
    if any(p in lower for p in ("آهنگ بعدی", "موزیک بعدی", "ترک بعدی", "next track", "next song")):
        return FastPathMatch("media_control", {"action": "next"})
    if any(
        p in lower for p in ("آهنگ قبلی", "موزیک قبلی", "ترک قبلی", "previous track", "prev song")
    ):
        return FastPathMatch("media_control", {"action": "previous"})
    if lower in ("مکث کن", "پاز کن", "آهنگ رو نگه دار", "pause", "play", "ادامه پخش"):
        return FastPathMatch("media_control", {"action": "play_pause"})

    # Theme switching
    if lower in (
        "حالت تاریک",
        "تم تاریک",
        "حالت شب",
        "دارک مود",
        "ویندوز رو تاریک کن",
        "dark mode",
    ):
        return FastPathMatch("set_windows_theme", {"mode": "dark"})
    if lower in (
        "حالت روشن",
        "تم روشن",
        "حالت روز",
        "لایت مود",
        "ویندوز رو روشن کن",
        "light mode",
    ):
        return FastPathMatch("set_windows_theme", {"mode": "light"})

    # Active window management
    if lower in ("پنجره رو بزرگ کن", "پنجره را بزرگ کن", "تمام صفحه کن", "maximize window"):
        return FastPathMatch("window_manage", {"action": "maximize"})
    if lower in ("پنجره رو کوچک کن", "پنجره را کوچک کن", "مینیمایز کن", "minimize window"):
        return FastPathMatch("window_manage", {"action": "minimize"})
    if lower in ("پنجره رو ببند", "پنجره را ببند", "این پنجره رو ببند", "close window"):
        return FastPathMatch("window_manage", {"action": "close"})
    if lower in ("پنجره بعدی", "برو پنجره بعدی", "سوییچ کن", "alt tab", "next window"):
        return FastPathMatch("window_manage", {"action": "switch_next"})

    # Direct well-known app launch (e.g. "نوت‌پد رو باز کن" / "open notepad")
    launch_match = re.fullmatch(
        r"(?:برنامه‌ی?\s+|اپ\s+)?(.+?)\s+(?:رو|را)?\s*(?:باز کن|اجرا کن|بیاور بالا|بیار بالا)",
        lower,
    ) or re.fullmatch(r"(?:open|launch|start)\s+(.+)", lower)
    if launch_match:
        app_phrase = launch_match.group(1).strip()
        target = _APP_LAUNCH_MAP.get(app_phrase)
        if target:
            return FastPathMatch("launch_app", {"name_or_path": target})

    return None


def execute_fast_local_command(
    text: str,
    *,
    registry: ToolRegistry,
    ctx: ToolContext | None = None,
) -> tuple[FastPathMatch, ToolResult] | None:
    """Match and execute a zero-latency local command if safe and registered."""
    match = match_fast_local_command(text)
    if match is None or registry.get(match.tool_name) is None:
        return None
    raw_args = json.dumps(match.arguments, ensure_ascii=False)
    blocked, _reason = check_blacklist(f"{match.tool_name} {raw_args}")
    if blocked:
        return None
    result = registry.execute(match.tool_name, raw_args, ctx=ctx)
    if not result.ok:
        return None
    return match, result
