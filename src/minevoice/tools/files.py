"""Safe file management tools scoped to user/data directories with send2trash."""

from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Literal

from send2trash import send2trash

from minevoice.safety import request_confirmation
from minevoice.tools.registry import ToolResult, tool

FileOp = Literal["read", "write", "delete"]

_WINDOWS_SYSTEM_DIRS = frozenset(
    {"windows", "program files", "program files (x86)", "system32", "syswow64"}
)
_POSIX_ROOT_SYSTEM_DIRS = frozenset({"etc", "usr", "bin", "sbin", "boot"})

_FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "desktop": ("Desktop", "OneDrive/Desktop"),
    "دسکتاپ": ("Desktop", "OneDrive/Desktop"),
    "میز کار": ("Desktop", "OneDrive/Desktop"),
    "downloads": ("Downloads",),
    "دانلودها": ("Downloads",),
    "دانلود": ("Downloads",),
    "documents": ("Documents", "OneDrive/Documents"),
    "اسناد": ("Documents", "OneDrive/Documents"),
    "pictures": ("Pictures", "OneDrive/Pictures"),
    "عکس‌ها": ("Pictures", "OneDrive/Pictures"),
    "تصاویر": ("Pictures", "OneDrive/Pictures"),
    "videos": ("Videos",),
    "ویدیوها": ("Videos",),
    "music": ("Music",),
    "موسیقی": ("Music",),
}


def resolve_user_path(raw_path: str) -> Path:
    """Resolve user path strings including Persian folder aliases and Windows OneDrive folders."""
    cleaned = raw_path.strip()
    lowered = cleaned.lower().lstrip("~/\\")
    if lowered in _FOLDER_ALIASES:
        home = Path.home()
        for rel in _FOLDER_ALIASES[lowered]:
            cand = home / rel
            if cand.exists():
                return cand.resolve()
        return (home / _FOLDER_ALIASES[lowered][0]).resolve()
    return Path(cleaned).expanduser().resolve()


def is_protected_system_path(path: Path) -> bool:
    """Return True if path points into protected OS system directories."""
    resolved = path.expanduser().resolve()
    parts = [p.lower() for p in resolved.parts]
    if any(part in _WINDOWS_SYSTEM_DIRS for part in parts):
        return True
    return len(parts) >= 2 and parts[1] in _POSIX_ROOT_SYSTEM_DIRS


def classify_file_operation(path: Path, op: FileOp) -> tuple[bool, bool, str]:
    """Return (allowed, needs_confirmation, reason) for a file path operation."""
    if is_protected_system_path(path):
        if op == "read":
            return True, False, "خواندن مجاز است."
        return False, True, "نوشتن یا حذف در پوشه‌های سیستمی مجاز نیست."
    if op == "delete":
        return True, True, "حذف فایل نیازمند تأیید است."
    if op == "write" and path.exists():
        return True, True, "بازنویسی فایل موجود نیازمند تأیید است."
    return True, False, "مجاز است."


@tool(
    name="list_directory",
    description_fa="فهرست فایل‌ها و پوشه‌های یک مسیر",
    description_en="List files and subdirectories in a directory.",
    risk="read",
    tags=("files",),
)
def list_directory(path: str = "~", max_items: int = 100) -> ToolResult:
    """List directory entries up to max_items."""
    target = resolve_user_path(path)
    if not target.exists() or not target.is_dir():
        return ToolResult(ok=False, output="", error=f"پوشه پیدا نشد: {target}")
    entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:max_items]
    lines = [f"{'[پوشه]' if p.is_dir() else '[فایل]'} {p.name}" for p in entries]
    return ToolResult(
        ok=True,
        output="\n".join(lines) if lines else "پوشه خالی است.",
        data={"path": str(target), "count": len(entries)},
    )


@tool(
    name="search_files",
    description_fa="جستجوی فایل‌ها بر اساس الگو در پوشه‌ی مشخص",
    description_en="Search for files matching a glob pattern inside a directory.",
    risk="read",
    tags=("files",),
)
def search_files(pattern: str, root: str = "~", max_results: int = 50) -> ToolResult:
    """Search files recursively matching a pattern."""
    base = resolve_user_path(root)
    if not base.exists():
        return ToolResult(ok=False, output="", error=f"مسیر پیدا نشد: {base}")
    matches: list[str] = []
    for item in base.rglob(pattern):
        matches.append(str(item))
        if len(matches) >= max_results:
            break
    return ToolResult(
        ok=True,
        output="\n".join(matches) if matches else "فایلی مطابق جستجو پیدا نشد.",
        data={"matches": matches},
    )


@tool(
    name="read_text_file",
    description_fa="خواندن محتوای متنی یک فایل با محدودیت حجم",
    description_en="Read UTF-8 text content from a file with a size limit.",
    risk="read",
    tags=("files",),
)
def read_text_file(path: str, max_chars: int = 12_000) -> ToolResult:
    """Read text from a file up to max_chars characters."""
    target = resolve_user_path(path)
    if not target.exists() or not target.is_file():
        return ToolResult(ok=False, output="", error=f"فایل پیدا نشد: {target}")
    if target.stat().st_size > 2 * 1024 * 1024:
        return ToolResult(ok=False, output="", error="حجم فایل بیش از ۲ مگابایت است.")
    content = target.read_text(encoding="utf-8", errors="replace")
    if len(content) > max_chars:
        content = content[:max_chars] + "\n… [ادامه‌ی فایل خلاصه شد]"
    return ToolResult(ok=True, output=content)


@tool(
    name="write_text_file",
    description_fa="نوشتن یا ساخت فایل متنی در پوشه‌های کاربر",
    description_en="Write text to a file in allowed user directories.",
    risk="write",
    tags=("files",),
)
def write_text_file(path: str, content: str, overwrite: bool = False) -> ToolResult:
    """Write UTF-8 text to a file after checking protection and overwrite rules."""
    target = Path(path).expanduser().resolve()
    allowed, needs_confirm, reason = classify_file_operation(target, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    if target.exists() and not overwrite:
        return ToolResult(
            ok=False,
            output="",
            error="فایل از قبل وجود دارد؛ برای بازنویسی overwrite=true بفرستید.",
        )
    if needs_confirm and not request_confirmation(
        action="بازنویسی فایل موجود",
        details=str(target),
        risk="write",
    ):
        return ToolResult(ok=False, output="", error="بازنویسی فایل لغو شد.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return ToolResult(ok=True, output=f"فایل در {target} ذخیره شد.")


@tool(
    name="copy_file",
    description_fa="کپی کردن فایل یا پوشه به مسیر مقصد",
    description_en="Copy a file or directory to a destination path.",
    risk="write",
    tags=("files",),
)
def copy_file(src: str, dst: str) -> ToolResult:
    """Copy a file or directory to destination."""
    src_p = Path(src).expanduser().resolve()
    dst_p = Path(dst).expanduser().resolve()
    if not src_p.exists():
        return ToolResult(ok=False, output="", error=f"مبدأ پیدا نشد: {src_p}")
    allowed, needs_confirm, reason = classify_file_operation(dst_p, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    if needs_confirm and not request_confirmation("کپی روی مقصد موجود", str(dst_p), "write"):
        return ToolResult(ok=False, output="", error="کپی لغو شد.")
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if src_p.is_dir():
        shutil.copytree(src_p, dst_p, dirs_exist_ok=True)
    else:
        shutil.copy2(src_p, dst_p)
    return ToolResult(ok=True, output=f"در {dst_p} کپی شد.")


@tool(
    name="move_file",
    description_fa="جابه‌جایی یا تغییر نام فایل و پوشه",
    description_en="Move or rename a file or directory.",
    risk="write",
    tags=("files",),
)
def move_file(src: str, dst: str) -> ToolResult:
    """Move or rename a file or directory."""
    src_p = Path(src).expanduser().resolve()
    dst_p = Path(dst).expanduser().resolve()
    if not src_p.exists():
        return ToolResult(ok=False, output="", error=f"مبدأ پیدا نشد: {src_p}")
    if is_protected_system_path(src_p) or is_protected_system_path(dst_p):
        return ToolResult(ok=False, output="", error="جابه‌جایی در پوشه‌های سیستمی مجاز نیست.")
    if dst_p.exists() and not request_confirmation("جابه‌جایی روی مقصد موجود", str(dst_p), "write"):
        return ToolResult(ok=False, output="", error="جابه‌جایی لغو شد.")
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_p), str(dst_p))
    return ToolResult(ok=True, output=f"به {dst_p} منتقل شد.")


@tool(
    name="delete_to_trash",
    description_fa="حذف امن فایل یا پوشه با انتقال به سبد بازیافت",
    description_en="Safely delete a file or folder by moving it to the Recycle Bin.",
    risk="danger",
    tags=("files",),
)
def delete_to_trash(path: str) -> ToolResult:
    """Move a file or directory safely to the OS trash/Recycle Bin."""
    target = Path(path).expanduser().resolve()
    if not target.exists():
        return ToolResult(ok=False, output="", error=f"مسیر پیدا نشد: {target}")
    allowed, _, reason = classify_file_operation(target, "delete")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    if not request_confirmation("انتقال به سبد بازیافت", str(target), "danger"):
        return ToolResult(ok=False, output="", error="حذف لغو شد.")
    send2trash(str(target))
    return ToolResult(ok=True, output=f"«{target.name}» به سبد بازیافت منتقل شد.")


@tool(
    name="compress_to_zip",
    description_fa="فشرده‌سازی فایل یا پوشه به قالب ZIP",
    description_en="Compress a file or directory into a ZIP archive.",
    risk="write",
    tags=("files",),
)
def compress_to_zip(src: str, zip_path: str) -> ToolResult:
    """Compress a file or folder into a ZIP archive."""
    src_p = Path(src).expanduser().resolve()
    out_p = Path(zip_path).expanduser().resolve()
    if not src_p.exists():
        return ToolResult(ok=False, output="", error=f"مبدأ پیدا نشد: {src_p}")
    if is_protected_system_path(out_p):
        return ToolResult(ok=False, output="", error="ذخیره در پوشه‌های سیستمی مجاز نیست.")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if src_p.is_file():
            zf.write(src_p, arcname=src_p.name)
        else:
            for item in src_p.rglob("*"):
                if item.is_file():
                    zf.write(item, arcname=str(item.relative_to(src_p)))
    return ToolResult(ok=True, output=f"فایل فشرده در {out_p} ساخته شد.")


@tool(
    name="create_directory",
    description_fa="ساخت پوشه‌ی جدید در مسیر دلخواه (از جمله دسکتاپ یا اسناد)",
    description_en="Create a new directory cleanly if it does not already exist.",
    risk="write",
    tags=("files",),
)
def create_directory(path: str) -> ToolResult:
    """Create a directory safely inside non-system locations."""
    target = resolve_user_path(path)
    allowed, _, reason = classify_file_operation(target, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    target.mkdir(parents=True, exist_ok=True)
    return ToolResult(ok=True, output=f"پوشه آماده شد: {target}", data={"path": str(target)})


@tool(
    name="extract_archive",
    description_fa="استخراج و خارج کردن فایل فشرده‌ی ZIP از حالت فشرده",
    description_en="Safely extract a ZIP archive into a target folder with path-traversal protection.",
    risk="write",
    tags=("files",),
)
def extract_archive(zip_path: str, dest_dir: str = "") -> ToolResult:
    """Extract a ZIP archive safely after validating every archive member path."""
    src_p = resolve_user_path(zip_path)
    if not src_p.exists() or not src_p.is_file():
        return ToolResult(ok=False, output="", error=f"فایل فشرده پیدا نشد: {src_p}")
    out_dir = resolve_user_path(dest_dir) if dest_dir.strip() else src_p.with_suffix("")
    if is_protected_system_path(out_dir):
        return ToolResult(ok=False, output="", error="استخراج در پوشه‌های سیستمی مجاز نیست.")
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted = 0
    with zipfile.ZipFile(src_p, "r") as zf:
        for member in zf.infolist():
            member_dest = (out_dir / member.filename).resolve()
            if not member_dest.is_relative_to(out_dir.resolve()):
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"فایل فشرده مسیر ناامن دارد: {member.filename}",
                )
        for member in zf.infolist():
            zf.extract(member, out_dir)
            extracted += 1
    return ToolResult(
        ok=True,
        output=f"{extracted} مورد از «{src_p.name}» در {out_dir} استخراج شد.",
        data={"dest_dir": str(out_dir), "count": extracted},
    )


@tool(
    name="open_path",
    description_fa="باز کردن فایل یا پوشه با برنامه‌ی پیش‌فرض ویندوز",
    description_en="Open a file or folder with the default OS handler.",
    risk="read",
    tags=("files",),
)
def open_path(path: str) -> ToolResult:
    """Open a file or folder in Explorer or default application."""
    target = resolve_user_path(path)
    if not target.exists():
        return ToolResult(ok=False, output="", error=f"مسیر پیدا نشد: {target}")
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
        return ToolResult(ok=True, output=f"{target.name} باز شد.")
    return ToolResult(ok=True, output=f"مسیر آماده است: {target}")
