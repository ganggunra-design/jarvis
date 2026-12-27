"""PowerShell execution tool with risk classifier, timeout, and output bounds."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Literal

from minevoice.safety import check_blacklist, request_confirmation
from minevoice.tools.registry import ToolContext, ToolResult, tool

ShellRiskClass = Literal["read", "write", "blocked"]

_READ_ONLY_CMDLETS = {
    "get-childitem",
    "gci",
    "dir",
    "ls",
    "get-content",
    "gc",
    "cat",
    "get-process",
    "gps",
    "get-service",
    "get-location",
    "pwd",
    "test-path",
    "resolve-path",
    "select-object",
    "where-object",
    "sort-object",
    "measure-object",
    "write-output",
    "echo",
    "get-date",
    "get-computerinfo",
    "get-netipaddress",
    "get-netconnectionprofile",
    "get-netadapter",
    "get-disk",
    "get-volume",
    "get-uptime",
    "ipconfig",
    "whoami",
    "hostname",
    "systeminfo",
    "tasklist",
    "ping",
    "nslookup",
    "winget",
}

_MUTATING_HINT_RE = re.compile(
    r"\b(set-|new-|remove-|rm|del|rmdir|copy-|move-|rename-|stop-|restart-|start-|install-|uninstall-|reg\s+|add-content|out-file|sc\.exe|netsh|winget\s+(install|uninstall|upgrade))\b|>{1,2}",
    re.I,
)


def classify_powershell_risk(command: str) -> tuple[ShellRiskClass, str]:
    """Classify a PowerShell command into 'read', 'write', or 'blocked'."""
    cleaned = command.strip()
    if not cleaned:
        return "blocked", "دستور خالی است."

    is_blocked, reason = check_blacklist(cleaned)
    if is_blocked:
        return "blocked", reason

    if (
        re.search(r"\b(stop-computer|restart-computer)\b", cleaned, re.I)
        and "-confirm" not in cleaned.lower()
    ):
        return "write", "خاموش یا راه‌اندازی مجدد سیستم نیازمند تأیید است."

    if _MUTATING_HINT_RE.search(cleaned):
        return "write", "دستور تغییردهنده نیازمند تأیید کاربر است."

    # Inspect leading cmdlets across pipeline stages
    stages = [s.strip() for s in cleaned.split("|") if s.strip()]
    for stage in stages:
        first_token = stage.split()[0].lower()
        if first_token not in _READ_ONLY_CMDLETS and not first_token.startswith("$"):
            return "write", f"دستور «{first_token}» فقط‌خواندنی تشخیص داده نشد و نیازمند تأیید است."

    return "read", "دستور فقط‌خواندنی مجاز است."


@tool(
    name="run_powershell",
    description_fa="اجرای دستور PowerShell با بررسی ایمنی، مهلت زمانی و محدودیت خروجی",
    description_en="Execute a PowerShell command safely with risk classification and timeout.",
    risk="write",
    tags=("shell",),
    timeout_sec=45.0,
)
def run_powershell(
    command: str,
    cwd: str | None = None,
    timeout_sec: int = 20,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Run a PowerShell command in a bounded subprocess after safety checks."""
    risk_class, reason = classify_powershell_risk(command)
    if risk_class == "blocked":
        return ToolResult(ok=False, output="", error=f"دستور مسدود شد: {reason}")

    if risk_class == "write":
        approved = request_confirmation(
            action="اجرای دستور PowerShell",
            details=command,
            risk="danger",
        )
        if not approved:
            return ToolResult(ok=False, output="", error="اجرای دستور توسط کاربر لغو شد.")

    work_dir = Path(cwd).expanduser() if cwd else Path.home()
    if not work_dir.exists():
        return ToolResult(ok=False, output="", error=f"پوشه‌ی کاری وجود ندارد: {work_dir}")

    exe = "powershell.exe" if sys.platform == "win32" else "pwsh"
    bounded_timeout = max(2, min(60, int(timeout_sec)))
    try:
        proc = subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-Command", command],
            cwd=str(work_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        elapsed = 0.0
        while proc.poll() is None:
            if ctx is not None and ctx.is_cancelled:
                proc.kill()
                return ToolResult(ok=False, output="", error="اجرای دستور لغو شد.")
            if elapsed >= bounded_timeout:
                proc.kill()
                return ToolResult(
                    ok=False, output="", error="مهلت زمانی اجرای دستور به پایان رسید."
                )
            import time

            time.sleep(0.1)
            elapsed += 0.1

        stdout, stderr = proc.communicate(timeout=2)
        combined = (stdout or "").strip()
        if stderr and stderr.strip():
            combined = f"{combined}\n[stderr]\n{stderr.strip()}".strip()
        if len(combined) > 12_000:
            combined = combined[:12_000] + "\n… [خروجی خلاصه شد]"
        return ToolResult(
            ok=(proc.returncode == 0),
            output=combined or "دستور با موفقیت انجام شد.",
            error=None if proc.returncode == 0 else f"کد خروج {proc.returncode}: {combined}",
        )
    except FileNotFoundError:
        return ToolResult(ok=False, output="", error="PowerShell روی این سیستم در دسترس نیست.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در اجرای PowerShell: {exc}")
