"""Application launch, closing, and open-window listing tools for Windows."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import psutil

from minevoice.tools.registry import ToolResult, tool

_KNOWN_URI_ALIASES: dict[str, str] = {
    "تنظیمات": "ms-settings:",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "تنظیمات وای‌فای": "ms-settings:network-wifi",
    "وای‌فای": "ms-settings:network-wifi",
    "تنظیمات بلوتوث": "ms-settings:bluetooth",
    "بلوتوث": "ms-settings:bluetooth",
    "تنظیمات صدا": "ms-settings:sound",
    "تنظیمات نمایشگر": "ms-settings:display",
    "حالت تاریک": "ms-settings:colors",
    "مایکروسافت ادج": "msedge",
    "ادج": "msedge",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "دفترچه یادداشت": "notepad",
    "نوت‌پد": "notepad",
    "notepad": "notepad",
    "ماشین حساب": "calc",
    "ماشین‌حساب": "calc",
    "calculator": "calc",
    "فایل اکسپلورر": "explorer",
    "اکسپلورر": "explorer",
    "explorer": "explorer",
    "وی‌اس‌کد": "code",
    "vs code": "code",
    "vscode": "code",
    "کروم": "chrome",
    "گوگل کروم": "chrome",
    "chrome": "chrome",
    "فایرفاکس": "firefox",
    "firefox": "firefox",
    "ترمینال": "wt",
    "terminal": "wt",
    "windows terminal": "wt",
    "پاورشل": "powershell",
    "powershell": "powershell",
    "سی‌ام‌دی": "cmd",
    "خط فرمان": "cmd",
    "cmd": "cmd",
    "نقاشی": "mspaint",
    "پینت": "mspaint",
    "paint": "mspaint",
    "اسکرین‌شات": "ms-screenclip:",
    "ابزار برش": "ms-screenclip:",
    "snipping tool": "ms-screenclip:",
    "دوربین": "microsoft.windows.camera:",
    "camera": "microsoft.windows.camera:",
    "مایکروسافت استور": "ms-windows-store:",
    "استور": "ms-windows-store:",
    "store": "ms-windows-store:",
    "مدیر وظایف": "taskmgr",
    "تسک منیجر": "taskmgr",
    "task manager": "taskmgr",
    "کنترل پنل": "control",
    "control panel": "control",
    "ورد": "winword",
    "word": "winword",
    "اکسل": "excel",
    "excel": "excel",
    "پاورپوینت": "powerpnt",
    "powerpoint": "powerpnt",
    "تلگرام": "telegram",
    "telegram": "telegram",
    "واتساپ": "whatsapp",
    "whatsapp": "whatsapp",
    "دیسکورد": "discord",
    "discord": "discord",
    "اسپاتیفای": "spotify",
    "spotify": "spotify",
    "وی‌ال‌سی": "vlc",
    "vlc": "vlc",
}


def _find_app_paths_registry(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    candidates = (
        [exe_name, f"{exe_name}.exe"] if not exe_name.lower().endswith(".exe") else [exe_name]
    )
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for cand in candidates:
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{cand}"
            with contextlib.suppress(OSError), winreg.OpenKey(root, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if isinstance(val, str) and val.strip():
                    cleaned = val.strip().strip('"')
                    if Path(cleaned).exists():
                        return cleaned
    return None


def _find_start_menu_shortcut(query: str) -> Path | None:
    if sys.platform != "win32":
        return None
    needle = query.strip().lower()
    dirs = [
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / r"Microsoft\Windows\Start Menu\Programs",
    ]
    for base in dirs:
        if not base.exists():
            continue
        with contextlib.suppress(OSError):
            for lnk in base.rglob("*.lnk"):
                if needle in lnk.stem.lower():
                    return lnk
    return None


def _find_local_program_exe(query: str) -> Path | None:
    if sys.platform != "win32":
        return None
    needle = query.strip().lower()
    if not needle:
        return None
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
    ]
    for root in roots:
        if not root.exists():
            continue
        with contextlib.suppress(OSError):
            for folder in root.iterdir():
                if not folder.is_dir():
                    continue
                if needle in folder.name.lower():
                    direct_exes = sorted(folder.glob("*.exe"))
                    for exe in direct_exes:
                        if "unins" not in exe.name.lower() and "update" not in exe.name.lower():
                            return exe
    return None


def _find_uwp_app_uri(query: str) -> str | None:
    if sys.platform != "win32":
        return None
    safe_q = query.strip().replace("'", "''")
    if not safe_q:
        return None
    cmd = (
        f"$a = Get-StartApps | Where-Object {{ $_.Name -like '*{safe_q}*' }} | "
        "Select-Object -First 1 -ExpandProperty AppID; if ($a) { Write-Output $a }"
    )
    with contextlib.suppress(Exception):
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=6,
        )
        app_id = res.stdout.strip()
        if app_id:
            return f"shell:AppsFolder\\{app_id}"
    return None


def resolve_app_target(name_or_path: str) -> tuple[str, str]:
    """Resolve an app name, URI, shortcut, UWP AppID, or path into (kind, resolved_target)."""
    cleaned = name_or_path.strip()
    alias = _KNOWN_URI_ALIASES.get(cleaned.lower(), cleaned)

    if ":" in alias and not Path(alias).drive:
        return "uri", alias

    direct = Path(alias).expanduser()
    if direct.exists():
        return "path", str(direct)

    which_hit = shutil.which(alias)
    if which_hit:
        return "path", which_hit

    reg_hit = _find_app_paths_registry(alias)
    if reg_hit:
        return "path", reg_hit

    lnk_hit = _find_start_menu_shortcut(alias) or (
        _find_start_menu_shortcut(cleaned) if alias != cleaned else None
    )
    if lnk_hit:
        return "shortcut", str(lnk_hit)

    local_exe = _find_local_program_exe(alias) or (
        _find_local_program_exe(cleaned) if alias != cleaned else None
    )
    if local_exe:
        return "path", str(local_exe)

    uwp_uri = _find_uwp_app_uri(alias) or (_find_uwp_app_uri(cleaned) if alias != cleaned else None)
    if uwp_uri:
        return "uwp", uwp_uri

    return "command", alias


@tool(
    name="launch_app",
    description_fa="اجرای یک برنامه با نام، میان‌بر منوی استارت، برنامه‌های استور یا مسیر فایل",
    description_en="Launch a Windows desktop or Store application by name, Start Menu shortcut, URI, or path.",
    risk="read",
    tags=("apps",),
)
def launch_app(name_or_path: str) -> ToolResult:
    """Launch a desktop application or Windows settings URI by name or path."""
    kind, target = resolve_app_target(name_or_path)
    if sys.platform != "win32":
        if kind == "path":
            subprocess.Popen([target], start_new_session=True)
            return ToolResult(ok=True, output=f"برنامه {target} اجرا شد.")
        return ToolResult(
            ok=False, output="", error="اجرای برنامه‌های ویندوز فقط روی ویندوز انجام می‌شود."
        )

    try:
        if kind in ("uri", "shortcut", "uwp"):
            os.startfile(target)  # type: ignore[attr-defined]
            return ToolResult(ok=True, output=f"برنامه «{name_or_path}» اجرا شد ({target}).")
        if kind == "path":
            subprocess.Popen([target], start_new_session=True)
            return ToolResult(ok=True, output=f"برنامه «{name_or_path}» اجرا شد ({target}).")
        return ToolResult(
            ok=False,
            output="",
            error=f"برنامه‌ی «{name_or_path}» روی سیستم پیدا نشد. اگر نام انگلیسی دارد با آن امتحان کنید یا برای نصب از winget_search استفاده کنید.",
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در اجرای «{name_or_path}»: {exc}")


@tool(
    name="list_open_windows",
    description_fa="فهرست پنجره‌های باز و برنامه‌های در حال اجرا",
    description_en="List currently open top-level windows with titles and process names.",
    risk="read",
    tags=("apps", "windows"),
)
def list_open_windows() -> ToolResult:
    """List visible top-level windows and their owning processes."""
    if sys.platform != "win32":
        procs = [
            f"{p.info['pid']}: {p.info['name']}"
            for p in psutil.process_iter(["pid", "name"])
            if p.info.get("name")
        ][:20]
        return ToolResult(ok=True, output="\n".join(procs), data={"windows": procs})

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    windows: list[dict[str, str | int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        with contextlib.suppress(Exception):
            proc_name = psutil.Process(pid.value).name()
        windows.append(
            {"hwnd": int(hwnd), "pid": int(pid.value), "process": proc_name, "title": title}
        )
        return True

    user32.EnumWindows(_enum_cb, 0)
    lines = [f"- {w['title']} ({w['process']}, PID={w['pid']})" for w in windows[:40]]
    return ToolResult(
        ok=True,
        output="\n".join(lines) if lines else "پنجره‌ی بازی پیدا نشد.",
        data={"windows": windows},
    )


@tool(
    name="close_app",
    description_fa="بستن محترمانه یا خاتمه دادن به یک برنامه بر اساس نام پنجره یا پردازه",
    description_en="Close an application gracefully by window title or process name, falling back to taskkill.",
    risk="danger",
    tags=("apps",),
)
def close_app(target: str) -> ToolResult:
    """Close an application cleanly by window title or process name."""
    needle = target.strip().lower()
    if not needle:
        return ToolResult(ok=False, output="", error="نام برنامه مشخص نشده است.")

    closed_count = 0
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        WM_CLOSE = 0x0010
        user32 = ctypes.windll.user32

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _close_matching(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if needle in buf.value.lower():
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    nonlocal closed_count
                    closed_count += 1
            return True

        user32.EnumWindows(_close_matching, 0)

    if closed_count == 0:
        for proc in psutil.process_iter(["pid", "name"]):
            pname = (proc.info.get("name") or "").lower()
            if needle in pname:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    closed_count += 1

    if closed_count == 0:
        return ToolResult(ok=False, output="", error=f"برنامه‌ای مطابق «{target}» پیدا نشد.")
    return ToolResult(
        ok=True, output=f"درخواست بستن برای {closed_count} مورد از «{target}» ارسال شد."
    )
