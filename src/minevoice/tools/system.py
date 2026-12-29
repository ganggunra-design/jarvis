"""Windows system tools: live desktop context, active tab control, brightness, clipboard, power."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil

from minevoice.config import PROFESSION_PROFILES, ProfessionProfile, save_settings
from minevoice.safety import request_confirmation
from minevoice.tools.registry import ToolContext, ToolResult, tool

_POWER_CANCEL_EVENT = threading.Event()
_LAST_EXTERNAL_HWND: int | None = None
_HWND_LOCK = threading.Lock()

_BROWSER_PROCESSES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "arc.exe",
}


def record_external_foreground_hwnd() -> int | None:
    """Record the current OS foreground window if it does not belong to MineVoice."""
    global _LAST_EXTERNAL_HWND
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd or not user32.IsWindowVisible(hwnd):
        return _LAST_EXTERNAL_HWND
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if int(pid.value) != os.getpid():
        with _HWND_LOCK:
            _LAST_EXTERNAL_HWND = hwnd
    return _LAST_EXTERNAL_HWND


def get_target_external_hwnd() -> int | None:
    """Return foreground non-MineVoice window HWND, or fall back to last active external HWND."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if hwnd and user32.IsWindowVisible(hwnd):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) != os.getpid():
            with _HWND_LOCK:
                _LAST_EXTERNAL_HWND = hwnd
            return hwnd

    with _HWND_LOCK:
        cached = _LAST_EXTERNAL_HWND
    if cached and user32.IsWindow(cached) and user32.IsWindowVisible(cached):
        return cached

    # Fallback: scan top-level Z-order for first real visible external window
    found: list[int] = []
    my_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(cand: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(cand):
            return True
        if user32.GetWindowTextLengthW(cand) <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(cand, ctypes.byref(pid))
        if int(pid.value) != my_pid:
            found.append(int(cand))
            return False
        return True

    user32.EnumWindows(_enum_cb, 0)
    return found[0] if found else None


def _describe_hwnd(hwnd: int) -> dict[str, Any]:
    if sys.platform != "win32" or not hwnd:
        return {"hwnd": 0, "title": "", "process": ""}
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    if length > 0:
        user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    with contextlib.suppress(Exception):
        proc_name = psutil.Process(int(pid.value)).name()
    return {"hwnd": hwnd, "title": buf.value.strip(), "process": proc_name}


def _focus_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    import ctypes

    user32 = ctypes.windll.user32
    with contextlib.suppress(Exception):
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    return False


_SNAPSHOT_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE_TS: float = 0.0
_SNAPSHOT_CACHE_DATA: dict[str, Any] | None = None


def collect_live_desktop_snapshot(*, force_refresh: bool = False) -> dict[str, Any]:
    """Gather lightweight real-time snapshot of laptop windows, active app, browser, and status."""
    global _SNAPSHOT_CACHE_TS, _SNAPSHOT_CACHE_DATA
    now = time.monotonic()
    if not force_refresh:
        with _SNAPSHOT_CACHE_LOCK:
            if _SNAPSHOT_CACHE_DATA is not None and (now - _SNAPSHOT_CACHE_TS) < 2.0:
                return dict(_SNAPSHOT_CACHE_DATA)

    snapshot: dict[str, Any] = {
        "platform": sys.platform,
        "active_window": {"hwnd": 0, "title": "", "process": ""},
        "open_windows": [],
        "managed_browser": None,
        "system": "",
    }
    try:
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory().percent
        bat = psutil.sensors_battery()
        bat_part = (
            f"{bat.percent:.0f}% ({'برق' if bat.power_plugged else 'باتری'})"
            if bat is not None
            else "بدون باتری"
        )
        snapshot["system"] = f"CPU {cpu:.0f}% | RAM {mem:.0f}% | باتری {bat_part}"
    except Exception:
        pass

    with contextlib.suppress(Exception):
        from minevoice.tools.browser import get_browser_manager

        snapshot["managed_browser"] = get_browser_manager().peek_active_page_info()

    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            ext_hwnd = get_target_external_hwnd()
            if ext_hwnd:
                snapshot["active_window"] = _describe_hwnd(ext_hwnd)

            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            my_pid = os.getpid()
            wins: list[dict[str, str]] = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _enum_cb(hwnd: int, _lparam: int) -> bool:
                if len(wins) >= 12:
                    return False
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) == my_pid:
                    return True
                info = _describe_hwnd(int(hwnd))
                if info["title"]:
                    wins.append({"title": info["title"], "process": info["process"]})
                return True

            user32.EnumWindows(_enum_cb, 0)
            snapshot["open_windows"] = wins

    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE_TS = time.monotonic()
        _SNAPSHOT_CACHE_DATA = dict(snapshot)
    return snapshot


@tool(
    name="get_desktop_context",
    description_fa="دریافت وضعیت زنده‌ی لپ‌تاپ: پنجره‌ی فعال، برنامه‌های باز، صفحه‌ی مرورگر و باتری/حافظه",
    description_en="Inspect current laptop state: active foreground window, open apps, managed browser page, and CPU/RAM/battery.",
    risk="read",
    tags=("system", "windows", "context"),
)
def get_desktop_context() -> ToolResult:
    """Return live snapshot of what is currently open and focused on the user's laptop."""
    snap = collect_live_desktop_snapshot()
    active = snap["active_window"]
    lines: list[str] = []
    if active.get("title"):
        lines.append(f"پنجره‌ی فعال کنونی: {active['title']} ({active.get('process', '')})")
    else:
        lines.append("پنجره‌ی فعال کنونی: نامشخص")
    if snap.get("managed_browser"):
        mb = snap["managed_browser"]
        lines.append(f"مرورگر هوشمند ماین‌ویس: {mb.get('title', '')} — {mb.get('url', '')}")
    if snap.get("open_windows"):
        win_list = " | ".join(f"{w['title']} ({w['process']})" for w in snap["open_windows"][:10])
        lines.append(f"پنجره‌های باز: {win_list}")
    if snap.get("system"):
        lines.append(f"وضعیت سیستم: {snap['system']}")
    return ToolResult(ok=True, output="\n".join(lines), data=snap)


def _find_visible_browser_hwnd() -> int | None:
    if sys.platform != "win32":
        return None
    ext_hwnd = get_target_external_hwnd()
    if ext_hwnd:
        info = _describe_hwnd(ext_hwnd)
        if str(info.get("process", "")).lower() in _BROWSER_PROCESSES:
            return ext_hwnd

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        with contextlib.suppress(Exception):
            pname = psutil.Process(int(pid.value)).name().lower()
            if pname in _BROWSER_PROCESSES:
                found.append(int(hwnd))
                return False
        return True

    user32.EnumWindows(_enum_cb, 0)
    return found[0] if found else ext_hwnd


@tool(
    name="browser_tab_control",
    description_fa="مدیریت تب‌های مرورگر فعلی کاربر (بستن تب فعلی، تب جدید، تب بعدی/قبلی، رفرش، بازگشت)",
    description_en="Control active browser tab on desktop: 'close', 'new', 'next', 'prev', 'reopen', 'refresh', or 'back'.",
    risk="write",
    tags=("browser", "windows", "computer"),
)
def browser_tab_control(action: str = "close") -> ToolResult:
    """Close, open, switch, reopen, refresh, or navigate back in the currently active browser tab."""
    act = action.strip().lower()
    combo_map = {
        "close": "ctrl+w",
        "new": "ctrl+t",
        "next": "ctrl+tab",
        "prev": "ctrl+shift+tab",
        "reopen": "ctrl+shift+t",
        "refresh": "ctrl+r",
        "back": "alt+left",
    }
    if act not in combo_map:
        return ToolResult(ok=False, output="", error=f"عملکرد تب ناشناخته: {action}")

    # First handle Playwright managed browser natively if it is open and either
    # the active external window is not a separate browser or its title matches the managed page.
    if act == "close":
        with contextlib.suppress(Exception):
            from minevoice.tools.browser import get_browser_manager

            mgr = get_browser_manager()
            mb_info = mgr.peek_active_page_info()
            if mb_info:
                ext = _describe_hwnd(get_target_external_hwnd() or 0)
                ext_proc = str(ext.get("process", "")).lower()
                ext_title = str(ext.get("title", "")).lower()
                mb_title = str(mb_info.get("title", "")).lower()
                should_close_managed = (
                    ext_proc not in _BROWSER_PROCESSES
                    or not ext_title
                    or (bool(mb_title) and mb_title in ext_title)
                )
                if should_close_managed:
                    closed_info = mgr.close_active_tab()
                    if closed_info:
                        return ToolResult(
                            ok=True,
                            output=f"تب فعال ({closed_info.get('closed', '')}) در مرورگر بسته شد.",
                            data=closed_info,
                        )

    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="کنترل تب دسکتاپ فقط روی ویندوز انجام می‌شود.")

    target_hwnd = _find_visible_browser_hwnd()
    if not target_hwnd:
        return ToolResult(ok=False, output="", error="پنجره‌ی مرورگر یا پنجره‌ی فعالی پیدا نشد.")

    before = _describe_hwnd(target_hwnd)
    _focus_hwnd(target_hwnd)
    time.sleep(0.04)

    from minevoice.tools.computer import press_keys

    key_res = press_keys(combo_map[act])
    if not key_res.ok:
        return key_res
    time.sleep(0.05)
    after = _describe_hwnd(target_hwnd)
    return ToolResult(
        ok=True,
        output=f"دستور تب ({act}) روی «{before.get('title') or 'مرورگر'}» اجرا شد. عنوان فعلی: «{after.get('title', '')}»",
        data={"before": before, "after": after, "action": act},
    )


@tool(
    name="close_active_tab",
    description_fa="بستن فوری تبی که کاربر الان داخل آن است (بدون بستن کل برنامه)",
    description_en="Close only the currently active tab in the browser or tabbed window the user is viewing.",
    risk="write",
    tags=("browser", "windows"),
)
def close_active_tab() -> ToolResult:
    """Close only the current tab inside the user's active browser/window."""
    return browser_tab_control("close")


def get_clipboard_text() -> str:
    """Read current Unicode text from the clipboard (Win32 ctypes or Qt/fallback)."""
    if sys.platform == "win32":
        import ctypes

        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    return ""


def set_clipboard_text(text: str) -> bool:
    """Write Unicode text to the Windows clipboard safely."""
    if sys.platform != "win32":
        return False
    import ctypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        encoded = (text + "\0").encode("utf-16-le")
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            return False
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            return False
        ctypes.memmove(ptr, encoded, len(encoded))
        kernel32.GlobalUnlock(h_mem)
        user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        return True
    finally:
        user32.CloseClipboard()


@tool(
    name="set_brightness",
    description_fa="تنظیم روشنایی صفحه‌نمایش بین ۰ تا ۱۰۰ درصد",
    description_en="Set display brightness level (0 to 100).",
    risk="read",
    tags=("system",),
)
def set_brightness(percent: int) -> ToolResult:
    """Set screen brightness percentage."""
    level = max(0, min(100, int(percent)))
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="تنظیم روشنایی فقط در ویندوز پشتیبانی می‌شود.")
    try:
        import screen_brightness_control as sbc  # type: ignore[import-not-found]

        sbc.set_brightness(level)
        return ToolResult(ok=True, output=f"روشنایی صفحه روی {level} درصد تنظیم شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در تنظیم روشنایی: {exc}")


@tool(
    name="clipboard_read",
    description_fa="خواندن متن فعلی داخل کلیپ‌بورد",
    description_en="Read current text stored in the system clipboard.",
    risk="read",
    tags=("system",),
)
def clipboard_read() -> ToolResult:
    """Read current text from clipboard."""
    text = get_clipboard_text()
    return ToolResult(ok=True, output=text or "کلیپ‌بورد خالی است.")


@tool(
    name="clipboard_write",
    description_fa="نوشتن متن داخل کلیپ‌بورد سیستم",
    description_en="Write text to the system clipboard.",
    risk="write",
    tags=("system",),
)
def clipboard_write(text: str) -> ToolResult:
    """Write text to the system clipboard."""
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="کلیپ‌بورد فقط روی ویندوز در دسترس است.")
    ok = set_clipboard_text(text)
    return ToolResult(
        ok=ok, output="متن در کلیپ‌بورد کپی شد." if ok else "دسترسی به کلیپ‌بورد ناموفق بود."
    )


@tool(
    name="get_system_status",
    description_fa="گزارش وضعیت باتری، حافظه، پردازنده، فضای دیسک، ساعت و شبکه",
    description_en="Get current time, battery, CPU/RAM usage, disk free space, and Wi-Fi status.",
    risk="read",
    tags=("system",),
)
def get_system_status() -> ToolResult:
    """Return time, battery, CPU, RAM, disk free space, and Wi-Fi status."""
    cpu = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory().percent
    disk = psutil.disk_usage(str(Path.home()))
    free_gb = disk.free / (1024**3)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    bat = psutil.sensors_battery()
    bat_str = (
        f"{bat.percent:.0f}% ({'در حال شارژ' if bat.power_plugged else 'باتری'})"
        if bat is not None
        else "دسکتاپ (بدون باتری)"
    )
    wifi_info = "نامشخص"
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            res = subprocess.run(
                ["netsh", "wlan", "show", "interfaces"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            for line in res.stdout.splitlines():
                if "SSID" in line and "BSSID" not in line:
                    wifi_info = line.split(":", 1)[-1].strip()
                    break
    summary = (
        f"ساعت/تاریخ: {now_str} | پردازنده: {cpu:.0f}% | حافظه: {mem:.0f}% | "
        f"فضای آزاد دیسک: {free_gb:.1f} GB | باتری: {bat_str} | وای‌فای: {wifi_info}"
    )
    return ToolResult(
        ok=True,
        output=summary,
        data={
            "time": now_str,
            "cpu": cpu,
            "ram": mem,
            "free_gb": round(free_gb, 1),
            "wifi": wifi_info,
        },
    )


@tool(
    name="show_windows_notification",
    description_fa="نمایش اعلان روی ویندوز",
    description_en="Display a desktop toast notification.",
    risk="read",
    tags=("system",),
)
def show_windows_notification(title: str, message: str) -> ToolResult:
    """Show a notification via PowerShell/Qt balloon fallback."""
    if sys.platform != "win32":
        return ToolResult(ok=True, output=f"[اعلان] {title}: {message}")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$nodes = $xml.GetElementsByTagName('text');"
        f"$nodes.Item(0).AppendChild($xml.CreateTextNode('{title.replace(chr(39), '')}')) > $null;"
        f"$nodes.Item(1).AppendChild($xml.CreateTextNode('{message.replace(chr(39), '')}')) > $null;"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('MineVoice').Show($toast)"
    )
    with contextlib.suppress(Exception):
        subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", script])
    return ToolResult(ok=True, output=f"اعلان «{title}» نمایش داده شد.")


@tool(
    name="window_manage",
    description_fa="بزرگ، کوچک، بازگردانی، تمرکز/سوییچ به پنجره‌ی مشخص، بستن یا چیدن پنجره",
    description_en="Manage active or named window: maximize, minimize, restore, focus, switch_next, close, snap_left, snap_right.",
    risk="write",
    tags=("system", "windows"),
)
def window_manage(action: str, target_title: str = "") -> ToolResult:
    """Maximize, minimize, restore, focus, switch, close, or snap a window."""
    act = action.strip().lower()
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="مدیریت پنجره فقط در ویندوز پشتیبانی می‌شود.")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd: int | None = None
    needle = target_title.strip().lower()
    if needle:
        matches: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _find_cb(cand: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(cand):
                return True
            info = _describe_hwnd(int(cand))
            if needle in info["title"].lower() or needle in info["process"].lower():
                matches.append(int(cand))
                return False
            return True

        user32.EnumWindows(_find_cb, 0)
        hwnd = matches[0] if matches else None
    else:
        hwnd = get_target_external_hwnd() or user32.GetForegroundWindow()

    if act == "switch_next":
        from minevoice.tools.computer import press_keys

        return press_keys("alt+tab")

    if not hwnd:
        return ToolResult(ok=False, output="", error="پنجره‌ی مورد نظر پیدا نشد.")

    if act == "maximize":
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        return ToolResult(ok=True, output="پنجره بزرگ شد.")
    if act == "minimize":
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return ToolResult(ok=True, output="پنجره کوچک شد.")
    if act == "restore":
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        _focus_hwnd(hwnd)
        return ToolResult(ok=True, output="پنجره به حالت عادی برگشت.")
    if act == "focus":
        _focus_hwnd(hwnd)
        return ToolResult(ok=True, output=f"روی «{_describe_hwnd(hwnd)['title']}» متمرکز شد.")
    if act == "close":
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
        return ToolResult(ok=True, output="پنجره بسته شد.")
    if act in ("snap_left", "snap_right"):
        _focus_hwnd(hwnd)
        from minevoice.tools.computer import press_keys

        return press_keys("win+left" if act == "snap_left" else "win+right")
    return ToolResult(ok=False, output="", error=f"عملکرد پنجره‌ی ناشناخته: {action}")


@tool(
    name="set_windows_theme",
    description_fa="تغییر ظاهر ویندوز بین حالت تاریک (Dark) و روشن (Light)",
    description_en="Switch Windows 10/11 system and app appearance between 'dark' and 'light'.",
    risk="write",
    tags=("system",),
)
def set_windows_theme(mode: str) -> ToolResult:
    """Switch Windows theme between dark and light mode."""
    cleaned = mode.strip().lower()
    if cleaned in ("dark", "تاریک", "دارک", "شب"):
        light_val = 0
        label = "تاریک (Dark)"
    elif cleaned in ("light", "روشن", "لایت", "روز"):
        light_val = 1
        label = "روشن (Light)"
    else:
        return ToolResult(ok=False, output="", error="حالت باید dark یا light باشد.")

    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="تغییر تم فقط در ویندوز پشتیبانی می‌شود.")
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, light_val)
        winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, light_val)
    return ToolResult(ok=True, output=f"ظاهر ویندوز به حالت {label} تغییر یافت.")


@tool(
    name="set_profession_profile",
    description_fa="تغییر حالت تخصصی دستیار بین حرفه‌های مختلف (برنامه‌نویس، تحلیل‌گر داده/حسابداری، اداری/حقوقی، طراح، مدیر سیستم/شبکه، پژوهشگر، عمومی)",
    description_en="Switch MineVoice specialized profession workflow profile (general, developer, data_analyst, office_docs, designer, sysadmin, researcher).",
    risk="write",
    tags=("system", "profile"),
)
def set_profession_profile(profile: str, ctx: ToolContext | None = None) -> ToolResult:
    """Resolve a profession name/alias and activate that specialized profile."""
    cleaned = profile.strip().lower()
    matched_id: ProfessionProfile | None = None
    for pid, spec in PROFESSION_PROFILES.items():
        if cleaned == pid or cleaned in [a.lower() for a in spec.aliases_fa]:
            matched_id = pid
            break
    if matched_id is None:
        for pid, spec in PROFESSION_PROFILES.items():
            if any(a.lower() in cleaned or cleaned in a.lower() for a in spec.aliases_fa):
                matched_id = pid
                break
    if matched_id is None:
        available = "، ".join(f"{s.label_fa} ({pid})" for pid, s in PROFESSION_PROFILES.items())
        return ToolResult(
            ok=False, output="", error=f"تخصص «{profile}» شناخته نشد. گزینه‌ها: {available}"
        )

    spec = PROFESSION_PROFILES[matched_id]
    if ctx is not None and ctx.settings is not None:
        ctx.settings.profession_profile = matched_id
        if ctx.db is not None:
            with contextlib.suppress(Exception):
                save_settings(ctx.settings, paths=getattr(ctx.db, "paths", None))
    return ToolResult(
        ok=True,
        output=f"حالت تخصصی دستیار روی «{spec.label_fa}» تنظیم شد. از گفتگوی بعدی این راهنمای تخصصی اعمال می‌شود.",
        data={"profession_profile": matched_id, "label_fa": spec.label_fa},
    )


@tool(
    name="power_action",
    description_fa="قفل صفحه، خواب، خاموش یا راه‌اندازی مجدد ویندوز با شمارش معکوس و امکان لغو",
    description_en="Perform lock, sleep, shutdown, restart, or cancel pending shutdown.",
    risk="danger",
    tags=("system",),
)
def power_action(action: str, countdown_sec: int = 15) -> ToolResult:
    """Lock, sleep, shutdown, restart, or cancel a scheduled power action."""
    act = action.strip().lower()
    if act == "cancel":
        _POWER_CANCEL_EVENT.set()
        if sys.platform == "win32":
            with contextlib.suppress(Exception):
                subprocess.run(["shutdown", "/a"], check=False)
        return ToolResult(ok=True, output="خاموش یا راه‌اندازی مجدد لغو شد.")

    if not request_confirmation(
        f"اجرای فرمان سیستم: {act}", f"مهلت لغو: {countdown_sec} ثانیه", "danger"
    ):
        return ToolResult(ok=False, output="", error="فرمان سیستم لغو شد.")

    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="فرمان برق فقط در ویندوز پشتیبانی می‌شود.")

    import ctypes

    if act == "lock":
        ctypes.windll.user32.LockWorkStation()
        return ToolResult(ok=True, output="صفحه قفل شد.")
    if act == "sleep":
        ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
        return ToolResult(ok=True, output="سیستم به حالت خواب رفت.")
    if act in ("shutdown", "restart"):
        _POWER_CANCEL_EVENT.clear()
        flag = "/s" if act == "shutdown" else "/r"
        delay = max(5, min(120, int(countdown_sec)))
        subprocess.run(["shutdown", flag, "/t", str(delay)], check=False)
        return ToolResult(
            ok=True,
            output=f"سیستم تا {delay} ثانیه دیگر {'خاموش' if act == 'shutdown' else 'راه‌اندازی مجدد'} می‌شود؛ برای لغو بگویید «لغو کن».",
        )
    return ToolResult(ok=False, output="", error=f"فرمان ناشناخته: {action}")
