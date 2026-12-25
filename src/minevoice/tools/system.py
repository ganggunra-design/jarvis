"""Windows system tools: brightness, clipboard, battery/Wi-Fi, power, window management, toast."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading

import psutil

from minevoice.safety import request_confirmation
from minevoice.tools.registry import ToolResult, tool

_POWER_CANCEL_EVENT = threading.Event()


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
    description_fa="گزارش وضعیت باتری، حافظه، پردازنده و شبکه",
    description_en="Get battery level, CPU/RAM usage, and Wi-Fi connection status.",
    risk="read",
    tags=("system",),
)
def get_system_status() -> ToolResult:
    """Return battery, CPU, RAM, and Wi-Fi status."""
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory().percent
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
    summary = f"پردازنده: {cpu:.0f}% | حافظه: {mem:.0f}% | باتری: {bat_str} | وای‌فای: {wifi_info}"
    return ToolResult(ok=True, output=summary)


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
    description_fa="بزرگ‌کردن، کوچک‌کردن، بستن یا چیدن کنار هم پنجره‌ی فعال",
    description_en="Manage the active window: maximize, minimize, close, snap_left, snap_right.",
    risk="write",
    tags=("system", "windows"),
)
def window_manage(action: str) -> ToolResult:
    """Maximize, minimize, close, or snap the foreground window."""
    act = action.strip().lower()
    if sys.platform != "win32":
        return ToolResult(ok=False, output="", error="مدیریت پنجره فقط در ویندوز پشتیبانی می‌شود.")
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ToolResult(ok=False, output="", error="پنجره‌ی فعالی پیدا نشد.")

    if act == "maximize":
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        return ToolResult(ok=True, output="پنجره بزرگ شد.")
    if act == "minimize":
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return ToolResult(ok=True, output="پنجره کوچک شد.")
    if act == "close":
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
        return ToolResult(ok=True, output="پنجره بسته شد.")
    if act in ("snap_left", "snap_right"):
        from minevoice.tools.computer import press_keys

        return press_keys("win+left" if act == "snap_left" else "win+right")
    return ToolResult(ok=False, output="", error=f"عملکرد پنجره‌ی ناشناخته: {action}")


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
