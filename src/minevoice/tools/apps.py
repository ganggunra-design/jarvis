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
    "حالت تاریک": "ms-settings:colors",
    "مایکروسافت ادج": "msedge",
    "ادج": "msedge",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "دفترچه یادداشت": "notepad",
    "نوت‌پد": "notepad",
    "notepad": "notepad",
    "ماشین حساب": "calc",
    "calculator": "calc",
    "فایل اکسپلورر": "explorer",
    "explorer": "explorer",
    "وی‌اس‌کد": "code",
    "vs code": "code",
    "vscode": "code",
    "کروم": "chrome",
    "chrome": "chrome",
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
        for lnk in base.rglob("*.lnk"):
            if needle in lnk.stem.lower():
                return lnk
    return None


def resolve_app_target(name_or_path: str) -> tuple[str, str]:
    """Resolve an app name, URI, or path into (kind, resolved_target)."""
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

    lnk_hit = _find_start_menu_shortcut(cleaned)
    if lnk_hit:
        return "shortcut", str(lnk_hit)

    return "command", alias


@tool(
    name="launch_app",
    description_fa="اجرای یک برنامه با نام، میان‌بر منوی استارت یا مسیر فایل",
    description_en="Launch a Windows application by name, Start Menu shortcut, URI, or file path.",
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
        if kind in ("uri", "shortcut"):
            os.startfile(target)  # type: ignore[attr-defined]
        elif kind == "path":
            subprocess.Popen([target], start_new_session=True)
        else:
            subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
        return ToolResult(ok=True, output=f"برنامه «{name_or_path}» اجرا شد ({target}).")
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
