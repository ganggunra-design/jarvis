"""Specialized Software Engineering & DevOps tools: Git, code search, test runners, HTTP APIs, ports."""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

from minevoice.logging_setup import register_secret_for_redaction
from minevoice.safety import check_blacklist, request_confirmation
from minevoice.tools.files import resolve_user_path
from minevoice.tools.registry import ToolResult, tool

_SKIP_GREP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "target",
    }
)

_ALLOWED_CHECK_BINARIES = frozenset(
    {
        "pytest",
        "python",
        "python3",
        "uv",
        "ruff",
        "mypy",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "node",
        "tsc",
        "eslint",
        "vitest",
        "jest",
        "cargo",
        "go",
        "dotnet",
        "mvn",
        "gradle",
        "make",
        "cmake",
        "pip",
    }
)

_GIT_READ_OPS = frozenset({"status", "diff_stat", "diff", "log", "branches", "fetch"})
_GIT_WRITE_OPS = frozenset({"checkout", "pull", "add_all", "commit"})


def _run_git(
    repo: Path, args: list[str], timeout_sec: float = 25.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        check=False,
    )


@tool(
    name="git_project_op",
    description_fa="اجرای عملیات تخصصی گیت روی مخزن کد (status, diff_stat, diff, log, branches, fetch, checkout, pull, add_all, commit)",
    description_en="Run Git operations on a repository: status, diff_stat, diff, log, branches, fetch, checkout, pull, add_all, commit.",
    risk="read",
    tags=("developer", "git"),
    timeout_sec=45.0,
)
def git_project_op(repo_path: str = ".", operation: str = "status", arg: str = "") -> ToolResult:
    """Inspect or update a local Git repository safely with confirmations on mutating commands."""
    repo = resolve_user_path(repo_path)
    if not repo.exists() or not repo.is_dir():
        return ToolResult(ok=False, output="", error=f"پوشه‌ی مخزن پیدا نشد: {repo}")
    if not shutil.which("git"):
        return ToolResult(ok=False, output="", error="ابزار git روی سیستم نصب نیست.")

    op = operation.strip().lower()
    if op not in _GIT_READ_OPS and op not in _GIT_WRITE_OPS:
        return ToolResult(ok=False, output="", error=f"عملیات گیت ناشناخته است: {operation}")

    cleaned_arg = arg.strip()
    blocked, reason = check_blacklist(cleaned_arg)
    if blocked:
        return ToolResult(ok=False, output="", error=reason)

    if op == "status":
        res = _run_git(repo, ["status", "--short", "--branch"])
    elif op == "diff_stat":
        res = _run_git(repo, ["diff", "--stat"])
    elif op == "diff":
        cmd = ["diff"]
        if cleaned_arg:
            cmd.append(cleaned_arg)
        res = _run_git(repo, cmd)
    elif op == "log":
        limit = "10"
        if cleaned_arg.isdigit():
            limit = str(max(1, min(50, int(cleaned_arg))))
        res = _run_git(repo, ["log", f"-n{limit}", "--oneline", "--decorate"])
    elif op == "branches":
        res = _run_git(repo, ["branch", "-a"])
    elif op == "fetch":
        res = _run_git(repo, ["fetch", "--prune"], timeout_sec=35.0)
    elif op == "add_all":
        if not request_confirmation("افزودن همه‌ی تغییرات به Stage گیت", str(repo), "write"):
            return ToolResult(ok=False, output="", error="عملیات گیت لغو شد.")
        res = _run_git(repo, ["add", "-A"])
    elif op == "pull":
        if not request_confirmation("دریافت تغییرات مخزن (git pull)", str(repo), "write"):
            return ToolResult(ok=False, output="", error="دریافت تغییرات لغو شد.")
        res = _run_git(repo, ["pull", "--ff-only"], timeout_sec=35.0)
    elif op == "checkout":
        if not cleaned_arg:
            return ToolResult(ok=False, output="", error="نام شاخه یا تگ برای checkout لازم است.")
        if not request_confirmation(f"تغییر شاخه به {cleaned_arg}", str(repo), "write"):
            return ToolResult(ok=False, output="", error="تغییر شاخه لغو شد.")
        res = _run_git(repo, ["checkout", cleaned_arg])
    else:  # commit
        msg = cleaned_arg or "Update via MineVoice"
        if not request_confirmation(f"ثبت کامیت گیت: {msg}", str(repo), "danger"):
            return ToolResult(ok=False, output="", error="ثبت کامیت لغو شد.")
        res = _run_git(repo, ["commit", "-m", msg])

    combined = "\n".join(part for part in (res.stdout.strip(), res.stderr.strip()) if part).strip()
    if len(combined) > 8000:
        combined = combined[:8000] + "\n… [ادامه‌ی خروجی خلاصه شد]"
    ok = res.returncode == 0
    return ToolResult(
        ok=ok,
        output=combined or ("عملیات گیت انجام شد." if ok else ""),
        error=None if ok else (combined or f"خطای گیت با کد {res.returncode}"),
        data={"repo": str(repo), "operation": op, "returncode": res.returncode},
    )


@tool(
    name="code_grep",
    description_fa="جستجوی سریع متن یا الگوی Regex در سورس‌کد پروژه (با رد کردن node_modules و .git و .venv)",
    description_en="Search source code recursively with regex/text matching while skipping build/vendor folders.",
    risk="read",
    tags=("developer", "files"),
)
def code_grep(
    pattern: str,
    root: str = ".",
    file_glob: str = "*",
    max_matches: int = 40,
) -> ToolResult:
    """Fast code search skipping dependency/cache directories."""
    base = resolve_user_path(root)
    if not base.exists() or not base.is_dir():
        return ToolResult(ok=False, output="", error=f"پوشه پیدا نشد: {base}")
    if not pattern.strip():
        return ToolResult(ok=False, output="", error="الگوی جستجو خالی است.")

    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error:
        regex = re.compile(re.escape(pattern), re.IGNORECASE)

    cap = max(1, min(200, int(max_matches)))
    matches: list[dict[str, Any]] = []
    lines_out: list[str] = []

    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_GREP_DIRS)
        for fname in sorted(filenames):
            if file_glob and file_glob != "*" and not fnmatch.fnmatch(fname, file_glob):
                continue
            fpath = Path(dirpath) / fname
            try:
                if fpath.stat().st_size > 1_000_000:
                    continue
                raw = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "\x00" in raw[:1024]:
                continue
            rel = str(fpath.relative_to(base))
            for lineno, line in enumerate(raw.splitlines(), start=1):
                if regex.search(line):
                    snippet = line.strip()[:220]
                    matches.append({"file": rel, "line": lineno, "text": snippet})
                    lines_out.append(f"{rel}:{lineno}: {snippet}")
                    if len(matches) >= cap:
                        return ToolResult(
                            ok=True,
                            output="\n".join(lines_out),
                            data={"matches": matches, "truncated": True},
                        )

    return ToolResult(
        ok=True,
        output="\n".join(lines_out) if lines_out else "موردی در کد پیدا نشد.",
        data={"matches": matches, "truncated": False},
    )


def _detect_project_check_cmd(repo: Path) -> list[str] | None:
    if (repo / "pyproject.toml").exists() or (repo / "pytest.ini").exists():
        import sys

        if shutil.which("uv") and (repo / "uv.lock").exists():
            return ["uv", "run", "pytest", "-q"]
        return [sys.executable, "-m", "pytest", "-q"]
    pkg_json = repo / "package.json"
    if pkg_json.exists():
        npm_bin = shutil.which("npm") or "npm"
        with contextlib.suppress(Exception):
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            scripts = pkg.get("scripts") or {}
            if "test" in scripts:
                return [npm_bin, "test"]
            if "lint" in scripts:
                return [npm_bin, "run", "lint"]
            if "build" in scripts:
                return [npm_bin, "run", "build"]
        return [npm_bin, "test"]
    if (repo / "Cargo.toml").exists() and shutil.which("cargo"):
        return ["cargo", "test"]
    if (repo / "go.mod").exists() and shutil.which("go"):
        return ["go", "test", "./..."]
    return None


@tool(
    name="project_run_checks",
    description_fa="اجرای خودکار تست، لینت یا بیلد پروژه (تشخیص خودکار پایتون/نود/راست/گو یا دستور مشخص مجاز)",
    description_en="Run project tests, linter, or build checks with auto-detection or an allowlisted dev command.",
    risk="write",
    tags=("developer",),
    timeout_sec=120.0,
)
def project_run_checks(repo_path: str = ".", command: str = "") -> ToolResult:
    """Run automated developer test/lint/build checks inside a project directory."""
    repo = resolve_user_path(repo_path)
    if not repo.exists() or not repo.is_dir():
        return ToolResult(ok=False, output="", error=f"پوشه‌ی پروژه پیدا نشد: {repo}")

    cleaned_cmd = command.strip()
    if cleaned_cmd:
        blocked, reason = check_blacklist(cleaned_cmd)
        if blocked:
            return ToolResult(ok=False, output="", error=reason)
        if any(tok in cleaned_cmd for tok in ("&&", "||", ";", "|", "`", "$(")):
            return ToolResult(
                ok=False,
                output="",
                error="زنجیره‌سازی شل در دستور تست مجاز نیست؛ فقط یک دستور ساده بفرستید.",
            )
        argv = shlex.split(cleaned_cmd, posix=os.name != "nt")
        if not argv:
            return ToolResult(ok=False, output="", error="دستور خالی است.")
        exe_name = Path(argv[0]).stem.lower()
        if exe_name not in _ALLOWED_CHECK_BINARIES:
            return ToolResult(
                ok=False,
                output="",
                error=f"ابزار «{argv[0]}» در فهرست مجاز تست/بیلد نیست.",
            )
    else:
        detected = _detect_project_check_cmd(repo)
        if not detected:
            return ToolResult(
                ok=False,
                output="",
                error="نوع پروژه برای تست خودکار تشخیص داده نشد؛ لطفاً دستور تست را مشخص کنید.",
            )
        argv = detected

    t0 = time.monotonic()
    res = subprocess.run(
        argv,
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    elapsed = round(time.monotonic() - t0, 2)
    combined = "\n".join(part for part in (res.stdout.strip(), res.stderr.strip()) if part).strip()
    if len(combined) > 8000:
        combined = combined[-8000:]
    ok = res.returncode == 0
    return ToolResult(
        ok=ok,
        output=f"[{'موفق' if ok else 'ناموفق'} | {elapsed}s] {' '.join(argv)}\n{combined}".strip(),
        error=None if ok else f"بررسی با کد خطای {res.returncode} متوقف شد.",
        data={"returncode": res.returncode, "elapsed_sec": elapsed, "command": argv},
    )


@tool(
    name="http_api_request",
    description_fa="ارسال درخواست HTTP/REST به API برای تست وب‌سرویس (GET/POST/PUT/PATCH/DELETE) و مشاهده‌ی پاسخ",
    description_en="Send an HTTP/REST API request (GET, HEAD, POST, PUT, PATCH, DELETE) and inspect status and response.",
    risk="read",
    tags=("developer", "network"),
    timeout_sec=30.0,
)
def http_api_request(
    url: str,
    method: str = "GET",
    headers_json: str = "{}",
    body_json: str = "",
    timeout_sec: float = 20.0,
) -> ToolResult:
    """Test REST/HTTP endpoints safely with confirmation on mutating methods."""
    target_url = url.strip()
    if not target_url.lower().startswith(("http://", "https://")):
        return ToolResult(ok=False, output="", error="نشانی باید با http:// یا https:// شروع شود.")

    verb = method.strip().upper() or "GET"
    if verb not in ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"):
        return ToolResult(ok=False, output="", error=f"متد HTTP نامعتبر است: {method}")

    try:
        headers_raw = json.loads(headers_json) if headers_json.strip() else {}
        if not isinstance(headers_raw, dict):
            return ToolResult(ok=False, output="", error="headers_json باید یک آبجکت JSON باشد.")
        headers = {str(k): str(v) for k, v in headers_raw.items()}
    except json.JSONDecodeError as exc:
        return ToolResult(ok=False, output="", error=f"خطا در JSON هدرها: {exc}")

    for hk, hv in headers.items():
        if hk.lower() in ("authorization", "x-api-key", "api-key") and hv.strip():
            register_secret_for_redaction(hv.strip())

    json_payload: Any = None
    content_bytes: bytes | None = None
    if body_json.strip():
        try:
            json_payload = json.loads(body_json)
        except json.JSONDecodeError:
            content_bytes = body_json.encode("utf-8")

    if verb in ("POST", "PUT", "PATCH", "DELETE"):
        risk = "danger" if verb == "DELETE" else "write"
        if not request_confirmation(f"ارسال درخواست API با متد {verb}", target_url, risk):
            return ToolResult(ok=False, output="", error="ارسال درخواست API لغو شد.")

    t0 = time.monotonic()
    with httpx.Client(timeout=max(2.0, min(60.0, float(timeout_sec))), follow_redirects=True) as c:
        resp = c.request(
            verb,
            target_url,
            headers=headers or None,
            json=json_payload,
            content=content_bytes,
        )
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    body_text = resp.text
    with contextlib.suppress(Exception):
        parsed_body = resp.json()
        body_text = json.dumps(parsed_body, ensure_ascii=False, indent=2)
    if len(body_text) > 10_000:
        body_text = body_text[:10_000] + "\n… [پاسخ طولانی کوتاه شد]"

    ctype = resp.headers.get("content-type", "")
    summary = f"HTTP {resp.status_code} ({elapsed_ms} ms) | {ctype}\n{body_text}".strip()
    return ToolResult(
        ok=resp.status_code < 400,
        output=summary,
        error=None if resp.status_code < 400 else f"کد وضعیت HTTP {resp.status_code}",
        data={
            "status_code": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "url": str(resp.url),
        },
    )


@tool(
    name="inspect_ports_and_processes",
    description_fa="بررسی پورت‌های باز و در حال گوش دادن سیستم و نام برنامه‌های متصل یا پردازش‌های جاری",
    description_en="Inspect listening TCP/UDP network ports and matching running processes.",
    risk="read",
    tags=("developer", "sysadmin", "network"),
)
def inspect_ports_and_processes(port: int = 0, name_filter: str = "") -> ToolResult:
    """List listening ports with PID/process info and filter optionally by port or process name."""
    target_port = int(port) if port else 0
    needle = name_filter.strip().lower()
    rows: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, int, str]] = set()

    with contextlib.suppress(psutil.AccessDenied, PermissionError, OSError):
        for conn in psutil.net_connections(kind="inet"):
            laddr = conn.laddr
            if not laddr:
                continue
            lport = int(getattr(laddr, "port", 0) or 0)
            lip = str(getattr(laddr, "ip", "") or "")
            if target_port and lport != target_port:
                continue
            pid = int(conn.pid or 0)
            pname = ""
            if pid:
                with contextlib.suppress(Exception):
                    pname = psutil.Process(pid).name()
            if needle and needle not in pname.lower():
                continue
            status = str(conn.status or "")
            if status not in ("LISTEN", "NONE", "") and not target_port and not needle:
                continue
            key = (lport, pid, status)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            rows.append(
                {
                    "ip": lip,
                    "port": lport,
                    "status": status or "UDP",
                    "pid": pid,
                    "process": pname or "نامشخص",
                }
            )
            if len(rows) >= 60:
                break

    rows.sort(key=lambda r: (r["port"], r["pid"]))
    if not rows:
        # Fallback to matching processes by name if socket inspection returned empty/denied
        if needle:
            proc_lines: list[str] = []
            for p in psutil.process_iter(["pid", "name", "memory_percent"]):
                pname = str(p.info.get("name") or "")
                if needle in pname.lower():
                    mem = float(p.info.get("memory_percent") or 0.0)
                    proc_lines.append(f"PID {p.info['pid']} | {pname} | RAM {mem:.1f}%")
                if len(proc_lines) >= 25:
                    break
            if proc_lines:
                return ToolResult(ok=True, output="\n".join(proc_lines))
        return ToolResult(ok=True, output="پورت یا پردازش منطبقی پیدا نشد.", data={"ports": []})

    lines = [
        f":{r['port']} ({r['ip']}) | {r['status']} | PID {r['pid']} ({r['process']})" for r in rows
    ]
    return ToolResult(ok=True, output="\n".join(lines), data={"ports": rows})
