"""Specialized Design/Media, SysAdmin/Network & Browser Research tools."""

from __future__ import annotations

import contextlib
import json
import socket
import ssl
import time
from typing import Any
from urllib.parse import urlparse

import psutil
from PIL import Image, ImageOps

from minevoice.safety import request_confirmation
from minevoice.tools.files import classify_file_operation, resolve_user_path
from minevoice.tools.registry import ToolContext, ToolResult, tool


@tool(
    name="image_process_tool",
    description_fa="بررسی و پردازش تخصصی تصویر: inspect، تغییر اندازه (resize)، تبدیل فرمت (convert)، فشرده‌سازی (compress)، سیاه‌وسفید (grayscale) یا چرخش (rotate)",
    description_en="Inspect, resize, convert (PNG/JPG/WEBP/ICO), compress, grayscale, or rotate an image via Pillow.",
    risk="write",
    tags=("design", "media", "files"),
)
def image_process_tool(
    src_path: str,
    operation: str = "inspect",
    dst_path: str = "",
    width: int = 0,
    height: int = 0,
    quality: int = 88,
    degrees: int = 90,
) -> ToolResult:
    """Inspect or transform images cleanly while preserving aspect ratio when one dimension is 0."""
    src_p = resolve_user_path(src_path)
    if not src_p.exists() or not src_p.is_file():
        return ToolResult(ok=False, output="", error=f"تصویر پیدا نشد: {src_p}")

    op = operation.strip().lower()
    with Image.open(src_p) as im:
        orig_w, orig_h = im.size
        orig_fmt = str(im.format or src_p.suffix.lstrip(".").upper())
        orig_mode = im.mode
        size_kb = round(src_p.stat().st_size / 1024.0, 1)

        if op == "inspect":
            return ToolResult(
                ok=True,
                output=f"تصویر «{src_p.name}»: {orig_w}×{orig_h} پیکسل | فرمت {orig_fmt} | مد {orig_mode} | حجم {size_kb} KB",
                data={
                    "width": orig_w,
                    "height": orig_h,
                    "format": orig_fmt,
                    "mode": orig_mode,
                    "size_kb": size_kb,
                },
            )

        out_p = resolve_user_path(dst_path) if dst_path.strip() else src_p
        allowed, needs_confirm, reason = classify_file_operation(out_p, "write")
        if not allowed:
            return ToolResult(ok=False, output="", error=reason)
        if needs_confirm and not request_confirmation("بازنویسی فایل تصویر", str(out_p), "write"):
            return ToolResult(ok=False, output="", error="پردازش تصویر لغو شد.")

        if op == "resize":
            tw, th = int(width), int(height)
            if tw <= 0 and th <= 0:
                return ToolResult(
                    ok=False, output="", error="حداقل یکی از عرض یا ارتفاع باید بزرگ‌تر از صفر باشد."
                )
            if tw > 0 and th <= 0:
                th = max(1, round(orig_h * (tw / orig_w)))
            elif th > 0 and tw <= 0:
                tw = max(1, round(orig_w * (th / orig_h)))
            result_img = im.resize((tw, th), Image.Resampling.LANCZOS)
        elif op == "grayscale":
            result_img = ImageOps.grayscale(im)
        elif op == "rotate":
            result_img = im.rotate(-int(degrees), expand=True)
        elif op in ("convert", "compress"):
            result_img = im.copy()
        else:
            return ToolResult(ok=False, output="", error=f"عملیات تصویر ناشناخته: {operation}")

        ext = out_p.suffix.lower()
        if ext in (".jpg", ".jpeg") and result_img.mode in ("RGBA", "LA", "P"):
            result_img = result_img.convert("RGB")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        save_kwargs: dict[str, Any] = {}
        q = max(10, min(100, int(quality)))
        if ext in (".jpg", ".jpeg", ".webp"):
            save_kwargs["quality"] = q
            save_kwargs["optimize"] = True
        elif ext == ".png":
            save_kwargs["optimize"] = True
        result_img.save(out_p, **save_kwargs)
        new_w, new_h = result_img.size
        new_kb = round(out_p.stat().st_size / 1024.0, 1)

    return ToolResult(
        ok=True,
        output=f"تصویر با موفقیت ذخیره شد: {out_p} ({new_w}×{new_h} | {new_kb} KB)",
        data={"path": str(out_p), "width": new_w, "height": new_h, "size_kb": new_kb},
    )


@tool(
    name="network_diagnostics",
    description_fa="عیب‌یابی تخصصی شبکه: آی‌پی کارت‌های شبکه، تست DNS، تست پورت TCP با تأخیر و بررسی انقضای گواهی SSL",
    description_en="Inspect local network interfaces, resolve DNS, measure TCP port latency, and check TLS/SSL certificate expiry.",
    risk="read",
    tags=("sysadmin", "network"),
)
def network_diagnostics(
    target: str = "8.8.8.8",
    port: int = 0,
    timeout_sec: float = 4.0,
) -> ToolResult:
    """Run local interface listing, DNS resolution, TCP connect latency, and optional TLS expiry check."""
    ifaces: list[str] = []
    with contextlib.suppress(Exception):
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        for nic, addr_list in addrs.items():
            if not (stats.get(nic) and stats[nic].isup):
                continue
            for addr in addr_list:
                if addr.family == socket.AF_INET and not str(addr.address).startswith("127."):
                    ifaces.append(f"{nic}: {addr.address}")

    raw_target = target.strip()
    inferred_port = int(port) if port else 0
    host = raw_target
    if raw_target.lower().startswith(("http://", "https://")):
        parsed = urlparse(raw_target)
        host = parsed.hostname or ""
        if not inferred_port:
            inferred_port = parsed.port or (443 if parsed.scheme == "https" else 80)

    lines: list[str] = []
    if ifaces:
        lines.append("کارت‌های شبکه‌ی فعال: " + " | ".join(ifaces[:6]))

    ips: list[str] = []
    tcp_ms: float | None = None
    ssl_expiry = ""
    if host:
        try:
            info = socket.getaddrinfo(host, inferred_port or 80, type=socket.SOCK_STREAM)
            ips = sorted({str(item[4][0]) for item in info})
            lines.append(f"DNS ({host}): {', '.join(ips[:4])}")
        except OSError as exc:
            return ToolResult(
                ok=False, output="\n".join(lines), error=f"خطا در DNS برای {host}: {exc}"
            )

        if inferred_port > 0:
            t0 = time.monotonic()
            try:
                with socket.create_connection(
                    (host, inferred_port), timeout=max(1.0, float(timeout_sec))
                ) as sock:
                    tcp_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    lines.append(f"اتصال TCP به {host}:{inferred_port} برقرار است ({tcp_ms} ms).")
                    if inferred_port == 443:
                        ctx = ssl.create_default_context()
                        with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                            cert = ssock.getpeercert() or {}
                            not_after = cert.get("notAfter", "")
                            if not_after:
                                ssl_expiry = str(not_after)
                                lines.append(f"اعتبار گواهی SSL تا: {ssl_expiry}")
            except OSError as exc:
                return ToolResult(
                    ok=False,
                    output="\n".join(lines),
                    error=f"پورت {inferred_port} روی {host} پاسخ نداد: {exc}",
                )

    return ToolResult(
        ok=True,
        output="\n".join(lines) if lines else "اطلاعات شبکه آماده است.",
        data={
            "interfaces": ifaces,
            "host": host,
            "ips": ips,
            "tcp_ms": tcp_ms,
            "ssl_not_after": ssl_expiry,
        },
    )


@tool(
    name="browser_extract_structured",
    description_fa="استخراج ساختاریافته‌ی تیترها، لینک‌ها یا ردیف‌های جدول از یک صفحه‌ی وب واقعی با انتخابگر CSS",
    description_en="Open a URL in the browser and extract structured DOM items matching a CSS selector.",
    risk="read",
    tags=("browser", "research"),
    timeout_sec=45.0,
)
def browser_extract_structured(
    url: str,
    css_selector: str = "h1, h2, h3, a, table tr",
    max_items: int = 50,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Load a web page via BrowserManager and return structured matching DOM elements."""
    from minevoice.tools.browser import get_browser_manager

    target_url = url.strip()
    if not target_url.startswith(("http://", "https://")):
        target_url = "https://" + target_url

    channel = getattr(ctx.settings, "browser_channel", None) if ctx and ctx.settings else None
    mgr = get_browser_manager()
    selector = css_selector.strip() or "h1, h2, h3, a"
    cap = max(1, min(150, int(max_items)))

    def _run(page: Any) -> dict[str, Any]:
        page.goto(target_url, wait_until="domcontentloaded", timeout=25_000)
        items = page.eval_on_selector_all(
            selector,
            """(els, limit) => els.slice(0, limit).map(el => ({
                tag: el.tagName.toLowerCase(),
                text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 220),
                href: el.getAttribute('href') || ''
            })).filter(x => x.text || x.href)""",
            cap,
        )
        return {"url": page.url, "title": page.title(), "items": items}

    data = mgr.run(_run, channel=channel, headless=False)
    items = data.get("items") or []
    formatted = [
        f"[{it.get('tag')}] {it.get('text', '')}" + (f" -> {it['href']}" if it.get("href") else "")
        for it in items
    ]
    return ToolResult(
        ok=True,
        output=json.dumps(
            {"url": data["url"], "title": data["title"], "items": formatted[:cap]},
            ensure_ascii=False,
            indent=2,
        ),
        data=data,
    )
