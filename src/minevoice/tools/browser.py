"""Persistent visible Playwright browser tools (Edge/Chrome) on a dedicated worker thread."""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from minevoice.paths import AppPaths, get_paths
from minevoice.tools.registry import ToolContext, ToolResult, tool

logger = logging.getLogger("minevoice.tools.browser")


class BrowserManager:
    """Thread-affine Playwright persistent browser manager (always visible by default)."""

    def __init__(self) -> None:
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="MineVoicePlaywright"
        )
        self._lock = threading.Lock()
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_download_path: str = ""

    def _resolve_launch_options(
        self,
        *,
        channel: str | None,
        headless: bool,
        paths: AppPaths,
    ) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "user_data_dir": str(paths.browser_profile_dir),
            "headless": headless,
            "accept_downloads": True,
            "viewport": {"width": 1280, "height": 860},
        }
        if channel:
            opts["channel"] = channel
        elif sys.platform != "win32":
            # Look for preinstalled chromium executable if channel isn't specified
            for cand in (
                os.environ.get("MINEVOICE_BROWSER_EXECUTABLE", ""),
                "/ms-playwright/chromium-1247/chrome-linux64/chrome",
                "/ms-playwright/chromium_headless_shell-1247/chrome-headless-shell-linux64/chrome-headless-shell",
            ):
                if cand and Path(cand).exists():
                    opts["executable_path"] = cand
                    break
        return opts

    def _ensure_page_on_thread(
        self,
        *,
        channel: str | None,
        headless: bool,
        paths: AppPaths,
    ) -> Any:
        if self._page is not None:
            with contextlib.suppress(Exception):
                if not self._page.is_closed():
                    return self._page

        from playwright.sync_api import sync_playwright

        if self._pw is None:
            self._pw = sync_playwright().start()

        chosen_channel: str | None = channel
        if chosen_channel is None:
            chosen_channel = "msedge" if sys.platform == "win32" else ""

        opts = self._resolve_launch_options(channel=chosen_channel, headless=headless, paths=paths)
        try:
            self._context = self._pw.chromium.launch_persistent_context(**opts)
        except Exception:
            if chosen_channel == "msedge":
                opts["channel"] = "chrome"
                self._context = self._pw.chromium.launch_persistent_context(**opts)
            else:
                raise

        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        self._page.set_default_timeout(20_000)

        def _on_download(download: Any) -> None:
            try:
                target = paths.downloads_dir / download.suggested_filename
                download.save_as(str(target))
                self._last_download_path = str(target)
            except Exception as exc:
                logger.warning("Download save failed: %s", exc)

        self._context.on("download", _on_download)
        return self._page

    def run(
        self,
        fn: Any,
        *,
        channel: str | None = None,
        headless: bool | None = None,
        paths: AppPaths | None = None,
        timeout_sec: float = 35.0,
    ) -> Any:
        """Execute a Playwright page operation on the dedicated browser thread."""
        active_paths = paths or get_paths()
        use_headless = (
            headless
            if headless is not None
            else (os.environ.get("MINEVOICE_BROWSER_HEADLESS") == "1")
        )

        def _task() -> Any:
            page = self._ensure_page_on_thread(
                channel=channel,
                headless=use_headless,
                paths=active_paths,
            )
            return fn(page)

        with self._lock:
            future = self._executor.submit(_task)
            return future.result(timeout=timeout_sec)

    def close(self) -> None:
        """Close the persistent browser context cleanly."""

        def _close_on_thread() -> None:
            if self._context is not None:
                with contextlib.suppress(Exception):
                    self._context.close()
                self._context = None
                self._page = None
            if self._pw is not None:
                with contextlib.suppress(Exception):
                    self._pw.stop()
                self._pw = None

        with self._lock:
            future = self._executor.submit(_close_on_thread)
            with contextlib.suppress(Exception):
                future.result(timeout=10.0)


_BROWSER_MANAGER = BrowserManager()


def get_browser_manager() -> BrowserManager:
    """Return the shared persistent browser manager."""
    return _BROWSER_MANAGER


def _channel_from_ctx(ctx: ToolContext | None) -> str | None:
    if ctx and ctx.settings and hasattr(ctx.settings, "browser_channel"):
        return str(ctx.settings.browser_channel)
    return None


@tool(
    name="browser_open",
    description_fa="باز کردن یک نشانی اینترنتی در مرورگر واقعی و قابل دیدن",
    description_en="Open a URL in the persistent visible browser window.",
    risk="read",
    tags=("browser",),
    timeout_sec=40.0,
)
def browser_open(url: str, ctx: ToolContext | None = None) -> ToolResult:
    """Open a URL in the persistent browser."""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    try:
        info = _BROWSER_MANAGER.run(
            lambda page: (
                page.goto(cleaned, wait_until="domcontentloaded"),
                {"title": page.title(), "url": page.url},
            )[1],
            channel=_channel_from_ctx(ctx),
        )
        return ToolResult(
            ok=True, output=f"صفحه «{info['title']}» باز شد ({info['url']}).", data=info
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در باز کردن صفحه: {exc}")


@tool(
    name="browser_google_search",
    description_fa="جستجو در گوگل داخل مرورگر واقعی و در صورت درخواست باز کردن نتیجه‌ی مشخص",
    description_en="Search Google in the visible browser and optionally click a 1-based result.",
    risk="read",
    tags=("browser",),
    timeout_sec=45.0,
)
def browser_google_search(
    query: str,
    click_result_index: int = 0,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Search Google and optionally open the Nth organic result."""
    search_url = f"https://www.google.com/search?q={quote_plus(query.strip())}"

    def _op(page: Any) -> dict[str, Any]:
        page.goto(search_url, wait_until="domcontentloaded")
        results = page.eval_on_selector_all(
            "a h3",
            """els => els.slice(0, 8).map((h, i) => ({
                index: i + 1,
                title: (h.textContent || '').trim(),
                href: h.closest('a') ? h.closest('a').href : ''
            }))""",
        )
        clicked = None
        if click_result_index > 0 and results and click_result_index <= len(results):
            target_href = results[click_result_index - 1]["href"]
            if target_href:
                page.goto(target_href, wait_until="domcontentloaded")
                clicked = {"title": page.title(), "url": page.url}
        return {"results": results, "clicked": clicked, "url": page.url}

    try:
        data = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        if data["clicked"]:
            c = data["clicked"]
            return ToolResult(
                ok=True, output=f"نتیجه باز شد: «{c['title']}» ({c['url']}).", data=data
            )
        lines = [f"{r['index']}. {r['title']} — {r['href']}" for r in data["results"]]
        return ToolResult(ok=True, output="\n".join(lines) or "نتیجه‌ای یافت نشد.", data=data)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در جستجوی گوگل: {exc}")


@tool(
    name="browser_read_page",
    description_fa="خواندن متن و لینک‌های صفحه‌ی بازشده در مرورگر به قالب خوانا",
    description_en="Read visible page text, headings, and links in Markdown-like format.",
    risk="read",
    tags=("browser",),
    timeout_sec=30.0,
)
def browser_read_page(max_chars: int = 10_000, ctx: ToolContext | None = None) -> ToolResult:
    """Extract readable Markdown text from the active browser page."""

    def _op(page: Any) -> dict[str, str]:
        text = page.evaluate(
            """() => {
                const lines = [];
                const title = document.title || '';
                if (title) lines.push('# ' + title);
                const walker = document.querySelectorAll('h1,h2,h3,p,li,a,button');
                const seen = new Set();
                for (const el of walker) {
                    const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!t || seen.has(t)) continue;
                    seen.add(t);
                    const tag = el.tagName;
                    if (tag === 'H1') lines.push('## ' + t);
                    else if (tag === 'H2' || tag === 'H3') lines.push('### ' + t);
                    else if (tag === 'A' && el.href) lines.push(`[${t}](${el.href})`);
                    else if (tag === 'BUTTON') lines.push(`[Button: ${t}]`);
                    else lines.push(t);
                }
                return lines.join('\\n');
            }"""
        )
        return {"title": page.title(), "url": page.url, "text": str(text)}

    try:
        data = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        out = data["text"][:max_chars]
        return ToolResult(ok=True, output=out or "صفحه متنی ندارد.", data=data)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در خواندن صفحه: {exc}")


@tool(
    name="browser_click",
    description_fa="کلیک روی یک دکمه، لینک یا عنصر در صفحه‌ی مرورگر با متن یا انتخابگر CSS",
    description_en="Click a link, button, or element in the open browser page by visible text or CSS selector.",
    risk="write",
    tags=("browser",),
    timeout_sec=30.0,
)
def browser_click(text_or_selector: str, ctx: ToolContext | None = None) -> ToolResult:
    """Click an element by CSS selector or visible text."""
    target = text_or_selector.strip()

    def _op(page: Any) -> dict[str, str]:
        loc = (
            page.locator(target)
            if target.startswith(("#", ".", "[", "//"))
            else page.get_by_text(target, exact=False)
        )
        loc.first.click(timeout=10_000)
        page.wait_for_load_state("domcontentloaded", timeout=10_000)
        return {"title": page.title(), "url": page.url}

    try:
        info = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        return ToolResult(
            ok=True, output=f"روی «{target}» کلیک شد. صفحه‌ی فعلی: {info['title']}", data=info
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"کلیک روی «{target}» ناموفق بود: {exc}")


@tool(
    name="browser_fill",
    description_fa="پر کردن یک فیلد متنی در صفحه‌ی مرورگر (به‌جز فیلد رمز عبور)",
    description_en="Fill a non-password input field in the open browser page.",
    risk="write",
    tags=("browser",),
    timeout_sec=30.0,
)
def browser_fill(
    selector_or_label: str,
    text: str,
    submit: bool = False,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Fill a text input cleanly; refuses password fields for safety."""
    target = selector_or_label.strip()

    def _op(page: Any) -> str:
        loc = (
            page.locator(target)
            if target.startswith(("#", ".", "[", "input", "textarea"))
            else page.get_by_label(target, exact=False).or_(
                page.get_by_placeholder(target, exact=False)
            )
        ).first
        input_type = (loc.get_attribute("type") or "").lower()
        if input_type == "password":
            raise PermissionError("رمز عبور را هرگز خودکار وارد نمی‌کنم؛ لطفاً خودتان تایپ کنید.")
        loc.fill(text, timeout=10_000)
        if submit:
            loc.press("Enter")
        return page.url

    try:
        url = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        return ToolResult(ok=True, output=f"فیلد «{target}» پر شد ({url}).")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="browser_screenshot",
    description_fa="گرفتن تصویر از صفحه‌ی فعلی مرورگر برای بررسی وضعیت",
    description_en="Capture a PNG screenshot of the active browser page.",
    risk="read",
    tags=("browser",),
    timeout_sec=30.0,
)
def browser_screenshot(ctx: ToolContext | None = None) -> ToolResult:
    """Take a screenshot of the current browser page."""

    def _op(page: Any) -> dict[str, str]:
        raw = page.screenshot(type="png")
        return {
            "url": page.url,
            "title": page.title(),
            "image_base64": base64.b64encode(raw).decode("ascii"),
        }

    try:
        data = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        return ToolResult(ok=True, output=f"تصویر صفحه‌ی «{data['title']}» گرفته شد.", data=data)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"اسکرین‌شات مرورگر ناموفق بود: {exc}")


@tool(
    name="browser_download_last",
    description_fa="کلیک برای دانلود فایل در مرورگر و برگرداندن مسیر فایل دانلودشده",
    description_en="Optionally click a download trigger and return the path of the last downloaded file.",
    risk="write",
    tags=("browser", "installers"),
    timeout_sec=90.0,
)
def browser_download_last(
    trigger_text_or_selector: str = "", ctx: ToolContext | None = None
) -> ToolResult:
    """Download a file via Playwright and return its local path."""
    active_paths = get_paths()

    def _op(page: Any) -> str:
        if trigger_text_or_selector.strip():
            target = trigger_text_or_selector.strip()
            with page.expect_download(timeout=45_000) as dl_info:
                loc = (
                    page.locator(target)
                    if target.startswith(("#", ".", "["))
                    else page.get_by_text(target, exact=False)
                )
                loc.first.click(timeout=10_000)
            dl = dl_info.value
            dest = active_paths.downloads_dir / dl.suggested_filename
            dl.save_as(str(dest))
            _BROWSER_MANAGER._last_download_path = str(dest)
        return _BROWSER_MANAGER._last_download_path

    try:
        path_str = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx), timeout_sec=75.0)
        if not path_str:
            return ToolResult(ok=False, output="", error="هنوز فایلی از مرورگر دانلود نشده است.")
        return ToolResult(ok=True, output=f"فایل دانلود شد: {path_str}", data={"path": path_str})
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در دانلود از مرورگر: {exc}")


@tool(
    name="browser_close",
    description_fa="بستن مرورگر کنترل‌شده توسط دستیار",
    description_en="Close the managed Playwright browser window.",
    risk="read",
    tags=("browser",),
)
def browser_close() -> ToolResult:
    """Close the persistent browser session."""
    _BROWSER_MANAGER.close()
    return ToolResult(ok=True, output="مرورگر بسته شد.")
