"""Software installation tools: winget, verified web downloads, Authenticode, and silent setup."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from minevoice.paths import get_paths
from minevoice.safety import check_blacklist, request_confirmation
from minevoice.tools.apps import resolve_app_target
from minevoice.tools.registry import ToolContext, ToolResult, tool

_ALLOWED_INSTALLER_EXTS = {".exe", ".msi", ".msix", ".appx"}


@dataclass(frozen=True, slots=True)
class WingetPackage:
    """Parsed row from `winget search` or `winget list`."""

    name: str
    package_id: str
    version: str
    source: str = ""


def parse_winget_table(output: str) -> list[WingetPackage]:
    """Parse winget CLI table output into WingetPackage items."""
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    sep_idx = -1
    for i, line in enumerate(lines):
        if re.match(r"^-{5,}", line.strip()):
            sep_idx = i
            break
    if sep_idx <= 0:
        return []

    header = lines[sep_idx - 1]
    # Locate column start positions dynamically when standard headers appear
    id_pos = header.find("Id")
    ver_pos = header.find("Version")
    match_pos = header.find("Match")
    src_pos = header.find("Source")

    packages: list[WingetPackage] = []
    for row in lines[sep_idx + 1 :]:
        if id_pos > 0 and ver_pos > id_pos and len(row) > ver_pos:
            name = row[:id_pos].strip()
            pkg_id = row[id_pos:ver_pos].strip()
            ver_end = match_pos if match_pos > ver_pos else src_pos
            if ver_end > ver_pos and len(row) > ver_end:
                version = row[ver_pos:ver_end].strip().split()[0]
                source = row[src_pos:].strip() if src_pos > ver_pos and len(row) > src_pos else ""
            else:
                parts = row[ver_pos:].strip().split()
                version = parts[0] if parts else ""
                source = parts[-1] if len(parts) > 1 else ""
            if pkg_id:
                packages.append(
                    WingetPackage(name=name, package_id=pkg_id, version=version, source=source)
                )
        else:
            cols = re.split(r"\s{2,}", row.strip())
            if len(cols) >= 3:
                packages.append(
                    WingetPackage(
                        name=cols[0],
                        package_id=cols[1],
                        version=cols[2],
                        source=cols[-1] if len(cols) > 3 else "",
                    )
                )
    return packages


def verify_expected_domain(url: str, expected_domain: str) -> tuple[bool, str]:
    """Ensure download URL uses HTTPS and matches expected official domain or subdomain."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False, "فقط دانلود از نشانی امن HTTPS مجاز است."
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "نام دامنه در نشانی معتبر نیست."
    exp = expected_domain.strip().lower().lstrip(".")
    if exp and host != exp and not host.endswith(f".{exp}"):
        return False, f"دامنه «{host}» با دامنه‌ی مورد انتظار «{exp}» هم‌خوانی ندارد."
    return True, host


def validate_installer_path(path: Path) -> tuple[bool, str]:
    """Ensure installer executable resides in a safe user/downloads path with valid extension."""
    resolved = path.expanduser().resolve()
    blocked, reason = check_blacklist(str(resolved))
    if blocked:
        return False, reason
    if resolved.suffix.lower() not in _ALLOWED_INSTALLER_EXTS:
        return False, f"پسوند فایل نصبی مجاز نیست: {resolved.suffix}"
    if not resolved.exists() or not resolved.is_file():
        return False, f"فایل نصبی پیدا نشد: {resolved}"
    parts = [p.lower() for p in resolved.parts]
    if any(p in {"windows", "system32", "syswow64"} for p in parts):
        return False, "اجرای نصب‌کننده از پوشه‌های سیستمی مجاز نیست."
    return True, "مسیر معتبر است."


def verify_authenticode_signature(path: Path) -> tuple[bool, str]:
    """Check digital Authenticode signature of a Windows binary via PowerShell."""
    if sys.platform != "win32":
        return False, "بررسی امضای دیجیتال Authenticode فقط روی ویندوز انجام می‌شود."
    escaped = str(path.resolve()).replace("'", "''")
    cmd = (
        f"$sig = Get-AuthenticodeSignature -LiteralPath '{escaped}'; "
        "$obj = [PSCustomObject]@{ Status = [string]$sig.Status; "
        "Signer = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' } }; "
        "$obj | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=15,
        )
        data = json.loads(res.stdout.strip() or "{}")
        status = str(data.get("Status", "Unknown"))
        signer = str(data.get("Signer", ""))
        return (status == "Valid"), f"وضعیت امضا: {status}" + (f" ({signer})" if signer else "")
    except Exception as exc:
        return False, f"خطا در بررسی امضای دیجیتال: {exc}"


def _run_winget(
    args: list[str], *, timeout_sec: int = 180, ctx: ToolContext | None = None
) -> tuple[int, str]:
    if sys.platform != "win32" or not shutil.which("winget"):
        return 1, "ابزار winget روی این سیستم در دسترس نیست."
    proc = subprocess.Popen(
        ["winget", *args, "--accept-source-agreements"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: list[str] = []
    start = time.monotonic()
    assert proc.stdout is not None
    while True:
        if ctx is not None and ctx.is_cancelled:
            proc.kill()
            return 1, "عملیات winget توسط کاربر لغو شد."
        if time.monotonic() - start > timeout_sec:
            proc.kill()
            return 1, "مهلت زمانی winget به پایان رسید."
        line = proc.stdout.readline()
        if not line and proc.poll() is not None:
            break
        if line:
            cleaned = line.strip()
            if cleaned and not re.fullmatch(r"[-\\|/]+", cleaned):
                lines.append(cleaned)
                if ctx is not None and ctx.on_progress is not None:
                    ctx.on_progress(cleaned)
    return proc.returncode or 0, "\n".join(lines)


@tool(
    name="winget_search",
    description_fa="جستجوی نرم‌افزار در مخزن رسمی winget ویندوز",
    description_en="Search for a software package in Windows winget.",
    risk="read",
    tags=("installers",),
)
def winget_search(query: str, ctx: ToolContext | None = None) -> ToolResult:
    """Search packages via winget."""
    code, out = _run_winget(["search", query], timeout_sec=30, ctx=ctx)
    if code != 0:
        return ToolResult(ok=False, output="", error=out)
    pkgs = parse_winget_table(out)
    formatted = "\n".join(
        f"- {p.name} | شناسه: {p.package_id} | نسخه: {p.version}" for p in pkgs[:15]
    )
    return ToolResult(
        ok=True,
        output=formatted or out,
        data={
            "packages": [{"name": p.name, "id": p.package_id, "version": p.version} for p in pkgs]
        },
    )


@tool(
    name="winget_show",
    description_fa="نمایش جزئیات و ناشر یک بسته در winget",
    description_en="Show package details and publisher in winget.",
    risk="read",
    tags=("installers",),
)
def winget_show(package_id: str, ctx: ToolContext | None = None) -> ToolResult:
    """Inspect a winget package metadata."""
    code, out = _run_winget(["show", "--id", package_id, "--exact"], timeout_sec=30, ctx=ctx)
    return ToolResult(ok=(code == 0), output=out, error=None if code == 0 else out)


@tool(
    name="winget_list",
    description_fa="فهرست برنامه‌های نصب‌شده در سیستم با winget",
    description_en="List installed applications via winget.",
    risk="read",
    tags=("installers",),
)
def winget_list(query: str = "", ctx: ToolContext | None = None) -> ToolResult:
    """List installed applications via winget."""
    args = ["list"] + (["--query", query] if query.strip() else [])
    code, out = _run_winget(args, timeout_sec=30, ctx=ctx)
    if code != 0:
        return ToolResult(ok=False, output="", error=out)
    pkgs = parse_winget_table(out)
    formatted = "\n".join(f"- {p.name} ({p.package_id}) {p.version}" for p in pkgs[:25])
    return ToolResult(ok=True, output=formatted or out)


@tool(
    name="winget_install",
    description_fa="نصب خودکار نرم‌افزار با winget (پس از تأیید کاربر)",
    description_en="Install a package via winget silently after user confirmation.",
    risk="danger",
    tags=("installers",),
    timeout_sec=300.0,
)
def winget_install(
    package_id: str,
    silent: bool = True,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Install a package using winget."""
    if not request_confirmation(
        f"نصب نرم‌افزار {package_id}",
        "در صورت نمایش پنجره‌ی UAC ویندوز، لطفاً آن را تأیید کنید.",
        "danger",
    ):
        return ToolResult(ok=False, output="", error="نصب توسط کاربر لغو شد.")
    args = ["install", "--id", package_id, "--exact", "--accept-package-agreements"]
    if silent:
        args.append("--silent")
    code, out = _run_winget(args, timeout_sec=280, ctx=ctx)
    return ToolResult(
        ok=(code == 0),
        output=f"نصب {package_id} انجام شد.\n{out[-1500:]}",
        error=None if code == 0 else out[-1500:],
    )


@tool(
    name="winget_uninstall",
    description_fa="حذف نرم‌افزار با winget (پس از تأیید کاربر)",
    description_en="Uninstall a package via winget after confirmation.",
    risk="danger",
    tags=("installers",),
    timeout_sec=180.0,
)
def winget_uninstall(package_id: str, ctx: ToolContext | None = None) -> ToolResult:
    """Uninstall a package via winget."""
    if not request_confirmation(f"حذف نرم‌افزار {package_id}", "حذف کامل برنامه از سیستم", "danger"):
        return ToolResult(ok=False, output="", error="حذف لغو شد.")
    code, out = _run_winget(["uninstall", "--id", package_id, "--exact", "--silent"], ctx=ctx)
    return ToolResult(ok=(code == 0), output=out[-1500:], error=None if code == 0 else out[-1500:])


@tool(
    name="winget_upgrade",
    description_fa="به‌روزرسانی نرم‌افزار با winget",
    description_en="Upgrade an installed package via winget.",
    risk="danger",
    tags=("installers",),
    timeout_sec=240.0,
)
def winget_upgrade(package_id: str, ctx: ToolContext | None = None) -> ToolResult:
    """Upgrade a package via winget."""
    if not request_confirmation(f"به‌روزرسانی {package_id}", "به‌روزرسانی با winget", "danger"):
        return ToolResult(ok=False, output="", error="به‌روزرسانی لغو شد.")
    code, out = _run_winget(
        ["upgrade", "--id", package_id, "--exact", "--silent", "--accept-package-agreements"],
        ctx=ctx,
    )
    return ToolResult(ok=(code == 0), output=out[-1500:], error=None if code == 0 else out[-1500:])


def _infer_download_filename(url: str, final_url: str, headers: Any) -> str:
    """Resolve real filename from Content-Disposition header, final redirect URL, or fallback."""
    cd = ""
    if headers is not None:
        with contextlib.suppress(Exception):
            cd = str(headers.get("content-disposition", "") or "")
    if cd:
        match_star = re.search(r"filename\*\s*=\s*UTF-8''([^;\r\n]+)", cd, re.I)
        if match_star:
            from urllib.parse import unquote

            cand = Path(unquote(match_star.group(1).strip().strip('"'))).name
            if cand:
                return cand
        match_plain = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', cd, re.I)
        if match_plain:
            cand = Path(match_plain.group(1).strip()).name
            if cand:
                return cand

    for candidate_url in (final_url, url):
        name = Path(urlparse(candidate_url).path).name
        if name and "." in name:
            return name
    raw_name = Path(urlparse(final_url or url).path).name
    return raw_name or "installer.exe"


def _ensure_installer_extension(dest_path: Path) -> Path:
    """Rename download without valid installer suffix if binary magic bytes identify EXE or MSI."""
    if dest_path.suffix.lower() in _ALLOWED_INSTALLER_EXTS or not dest_path.exists():
        return dest_path
    with contextlib.suppress(OSError), dest_path.open("rb") as handle:
        head = handle.read(8)
    new_suffix = ""
    if head.startswith(b"MZ"):
        new_suffix = ".exe"
    elif head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        new_suffix = ".msi"
    if not new_suffix:
        return dest_path
    renamed = dest_path.with_name(f"{dest_path.name}{new_suffix}")
    dest_path.replace(renamed)
    return renamed


@tool(
    name="web_download",
    description_fa="دانلود امن فایل نصبی از وب با بررسی دامنه و امضای دیجیتال",
    description_en="Download an installer file from an HTTPS URL, verify expected domain and Authenticode signature.",
    risk="write",
    tags=("installers", "web"),
    timeout_sec=180.0,
)
def web_download(
    url: str,
    dest_dir: str = "",
    expected_domain: str = "",
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Download a file securely and inspect its digital signature."""
    ok_domain, domain_msg = verify_expected_domain(url, expected_domain)
    if not ok_domain:
        return ToolResult(ok=False, output="", error=domain_msg)

    target_dir = Path(dest_dir).expanduser().resolve() if dest_dir else get_paths().downloads_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as resp:
            resp.raise_for_status()
            filename = _infer_download_filename(url, str(resp.url), resp.headers)
            dest_path = target_dir / filename
            tmp = dest_path.with_suffix(dest_path.suffix + ".part")
            downloaded = 0
            with tmp.open("wb") as handle:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    if ctx is not None and ctx.is_cancelled:
                        tmp.unlink(missing_ok=True)
                        return ToolResult(ok=False, output="", error="دانلود توسط کاربر لغو شد.")
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if ctx is not None and ctx.on_progress is not None:
                        ctx.on_progress(f"دریافت شد: {downloaded // 1024} کیلوبایت")
            tmp.replace(dest_path)
            dest_path = _ensure_installer_extension(dest_path)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در دانلود فایل: {exc}")

    sig_valid, sig_info = verify_authenticode_signature(dest_path)
    return ToolResult(
        ok=True,
        output=f"فایل در {dest_path} ذخیره شد. {sig_info}",
        data={"path": str(dest_path), "signature_valid": sig_valid, "signature_info": sig_info},
    )


@tool(
    name="run_installer",
    description_fa="اجرای فایل نصبی دانلودشده با بررسی امضای دیجیتال و حالت بی‌صدا",
    description_en="Run a verified installer executable silently after Authenticode and confirmation checks.",
    risk="danger",
    tags=("installers",),
    timeout_sec=300.0,
)
def run_installer(
    path: str,
    silent_args: str = "/VERYSILENT /NORESTART",
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Execute a local installer after path validation, signature check, and user confirmation."""
    inst_path = Path(path).expanduser().resolve()
    ok_path, reason = validate_installer_path(inst_path)
    if not ok_path:
        return ToolResult(ok=False, output="", error=reason)

    if sys.platform != "win32":
        return ToolResult(
            ok=False, output="", error="اجرای نصب‌کننده‌ی ویندوزی فقط در ویندوز انجام می‌شود."
        )

    sig_valid, sig_info = verify_authenticode_signature(inst_path)
    if not sig_valid:
        explicit = request_confirmation(
            f"هشدار: امضای دیجیتال فایل «{inst_path.name}» معتبر نیست!",
            f"{sig_info}\nآیا مطمئنید می‌خواهید اجرا شود؟",
            "danger",
        )
        if not explicit:
            return ToolResult(ok=False, output="", error="نصب فایل بدون امضای معتبر لغو شد.")
    elif not request_confirmation(
        f"اجرای نصب‌کننده‌ی «{inst_path.name}»",
        f"{sig_info}\nاگر پنجره‌ی UAC ویندوز ظاهر شد، آن را تأیید کنید.",
        "danger",
    ):
        return ToolResult(ok=False, output="", error="اجرای نصب‌کننده توسط کاربر لغو شد.")

    args_list = [arg for arg in silent_args.split() if arg]
    if inst_path.suffix.lower() == ".msi":
        cmd = ["msiexec", "/i", str(inst_path), "/qn", "/norestart", *args_list]
    elif inst_path.suffix.lower() in (".msix", ".appx"):
        escaped = str(inst_path).replace("'", "''")
        cmd = ["powershell.exe", "-NoProfile", "-Command", f"Add-AppxPackage -Path '{escaped}'"]
    else:
        cmd = [str(inst_path), *args_list]

    proc = subprocess.Popen(cmd)
    start = time.monotonic()
    while proc.poll() is None:
        if ctx is not None and ctx.is_cancelled:
            with contextlib.suppress(Exception):
                proc.terminate()
            return ToolResult(ok=False, output="", error="نصب لغو شد.")
        if time.monotonic() - start > 280:
            return ToolResult(ok=False, output="", error="مهلت زمانی نصب تمام شد.")
        time.sleep(0.5)

    return ToolResult(
        ok=(proc.returncode == 0),
        output=f"نصب‌کننده با کد {proc.returncode} پایان یافت.",
        error=None if proc.returncode == 0 else f"کد خطای نصب‌کننده: {proc.returncode}",
    )


@tool(
    name="verify_installed",
    description_fa="تأیید نهایی اینکه برنامه واقعاً نصب شده و قابل اجراست",
    description_en="Verify an application is installed via winget list, registry, or executable path.",
    risk="read",
    tags=("installers",),
)
def verify_installed(name: str) -> ToolResult:
    """Verify an app is installed and executable."""
    kind, target = resolve_app_target(name)
    if kind in ("path", "shortcut", "uwp"):
        return ToolResult(ok=True, output=f"برنامه «{name}» در {target} پیدا شد و آماده‌ی اجراست.")
    if sys.platform == "win32" and shutil.which("winget"):
        code, out = _run_winget(["list", "--query", name], timeout_sec=20)
        if code == 0 and name.lower() in out.lower():
            return ToolResult(ok=True, output=f"نصب «{name}» در winget تأیید شد.")
    if os.name == "nt":
        needle = name.strip().lower()
        roots = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
        ]
        for root in roots:
            if not root.exists():
                continue
            with contextlib.suppress(OSError):
                for entry in root.iterdir():
                    if entry.is_dir() and needle in entry.name.lower():
                        return ToolResult(ok=True, output=f"پوشه‌ی برنامه در {entry} موجود است.")
    return ToolResult(ok=False, output="", error=f"برنامه‌ی «{name}» هنوز در سیستم تأیید نشد.")
