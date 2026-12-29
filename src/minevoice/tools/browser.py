"""Persistent visible Playwright browser tools (Edge/Chrome) on a dedicated worker thread."""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import logging
import os
import re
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
            "args": [
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
            ],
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

    def peek_active_page_info(self) -> dict[str, Any] | None:
        """Return currently open Playwright page title/url without launching a browser."""
        if self._page is None:
            return None
        if not self._lock.acquire(blocking=False):
            return None
        try:

            def _peek() -> dict[str, Any] | None:
                if self._page is None or self._page.is_closed():
                    return None
                pages = self._context.pages if self._context else []
                return {
                    "title": self._page.title(),
                    "url": self._page.url,
                    "tab_count": len(pages),
                }

            fut = self._executor.submit(_peek)
            return fut.result(timeout=1.5)
        except Exception:
            return None
        finally:
            self._lock.release()

    def close_active_tab(self) -> dict[str, Any] | None:
        """Close the active tab inside the managed Playwright browser if open."""
        if self._page is None:
            return None

        def _close_tab() -> dict[str, Any] | None:
            if self._page is None or self._page.is_closed():
                return None
            closed_title = ""
            with contextlib.suppress(Exception):
                closed_title = self._page.title()
            self._page.close()
            pages = self._context.pages if self._context else []
            self._page = pages[-1] if pages else None
            rem_title = ""
            rem_url = ""
            if self._page is not None:
                with contextlib.suppress(Exception):
                    rem_title = self._page.title()
                    rem_url = self._page.url
            return {
                "closed": closed_title or "تب قبلی",
                "remaining_title": rem_title,
                "remaining_url": rem_url,
            }

        with self._lock:
            fut = self._executor.submit(_close_tab)
            with contextlib.suppress(Exception):
                return fut.result(timeout=5.0)
        return None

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
    description_fa="باز کردن یک نشانی اینترنتی در مرورگر واقعی و قابل دیدن (در تب فعلی یا تب جدید)",
    description_en="Open a URL in the persistent visible browser window (same tab or new_tab=true).",
    risk="read",
    tags=("browser",),
    timeout_sec=40.0,
)
def browser_open(url: str, new_tab: bool = False, ctx: ToolContext | None = None) -> ToolResult:
    """Open a URL in the persistent browser."""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"

    def _op(page: Any) -> dict[str, str]:
        target_page = page
        if new_tab and _BROWSER_MANAGER._context is not None:
            target_page = _BROWSER_MANAGER._context.new_page()
            target_page.set_default_timeout(20_000)
            _BROWSER_MANAGER._page = target_page
        target_page.goto(cleaned, wait_until="domcontentloaded")
        return {"title": target_page.title(), "url": target_page.url}

    try:
        info = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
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
        # Instantly dismiss Google EU/region consent banner if already in DOM (0ms overhead)
        with contextlib.suppress(Exception):
            clicked_consent = page.evaluate(
                """() => {
                    const btn = document.querySelector('#L2AGLb') ||
                        Array.from(document.querySelectorAll('button')).find(
                            b => /^(Accept all|I agree|قبول همه)$/i.test((b.innerText || '').trim())
                        );
                    if (btn) { btn.click(); return true; }
                    return false;
                }"""
            )
            if clicked_consent:
                page.wait_for_load_state("domcontentloaded", timeout=3500)

        results = page.eval_on_selector_all(
            "a h3, #search a:has(h3)",
            """els => els.slice(0, 10).map((node, i) => {
                const a = node.tagName === 'A' ? node : node.closest('a');
                let href = a ? (a.href || '') : '';
                if (href.includes('/url?q=')) {
                    try { href = new URL(href).searchParams.get('q') || href; } catch {}
                }
                return {
                    index: i + 1,
                    title: (node.textContent || '').trim(),
                    href: href
                };
            }).filter(r => r.href && r.title)""",
        )
        # Fallback if Google returned CAPTCHA (/sorry/) or empty organic links
        if not results or "/sorry/" in page.url.lower():
            with contextlib.suppress(Exception):
                from ddgs import DDGS

                with DDGS() as ddgs:
                    hits = list(ddgs.text(query.strip(), max_results=6))
                results = [
                    {
                        "index": i + 1,
                        "title": str(h.get("title", "")),
                        "href": str(h.get("href", "")),
                    }
                    for i, h in enumerate(hits)
                    if h.get("href")
                ]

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


_WEB_SEMANTIC_MAP_JS = """(maxItems) => {
    const isVisible = (el) => {
        if (!el) return false;
        const st = window.getComputedStyle(el);
        if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
            return false;
        }
        const r = el.getBoundingClientRect();
        return r.width >= 2 && r.height >= 2;
    };

    const getLabel = (el) => {
        const parts = [];
        const aria = el.getAttribute('aria-label');
        if (aria) parts.push(aria.trim());
        const id = el.getAttribute('id');
        if (id) {
            const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
            if (lbl && lbl.innerText) parts.push(lbl.innerText.trim());
        }
        const wrapLbl = el.closest('label');
        if (wrapLbl && wrapLbl.innerText) parts.push(wrapLbl.innerText.trim());
        const ph = el.getAttribute('placeholder');
        if (ph) parts.push(ph.trim());
        const ttl = el.getAttribute('title');
        if (ttl) parts.push(ttl.trim());
        const txt = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (txt && txt.length <= 120) parts.push(txt);
        const nm = el.getAttribute('name');
        if (!parts.length && nm) parts.push(nm.trim());
        return [...new Set(parts.filter(Boolean))].join(' | ').slice(0, 140);
    };

    // Detect visible modals / alerts / CAPTCHA hints
    const alerts = [];
    document.querySelectorAll('[role="dialog"], dialog[open], [aria-modal="true"], [role="alert"]').forEach((d) => {
        if (isVisible(d)) {
            const t = (d.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 180);
            if (t) alerts.push(t);
        }
    });
    const hasCaptcha = Boolean(
        document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], [class*="captcha"], #captcha')
    );

    // Readable text skeleton
    const textLines = [];
    const seenTxt = new Set();
    document.querySelectorAll('h1,h2,h3,h4,p,li,th,td,[role="status"],[role="heading"]').forEach((el) => {
        if (textLines.length >= 120 || !isVisible(el)) return;
        const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
        if (!t || seenTxt.has(t)) return;
        seenTxt.add(t);
        const tag = el.tagName;
        if (tag === 'H1') textLines.push('# ' + t);
        else if (tag === 'H2' || tag === 'H3') textLines.push('## ' + t);
        else textLines.push(t);
    });

    // Clear old tags and tag every visible interactive control deterministically (@e1, @e2, ...)
    document.querySelectorAll('[data-mv-eid]').forEach((el) => el.removeAttribute('data-mv-eid'));
    const selector = 'a[href],button,input,textarea,select,summary,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="combobox"],[role="checkbox"],[role="switch"],[role="radio"],[contenteditable="true"]';
    const controls = [];
    let eidCounter = 0;
    for (const el of document.querySelectorAll(selector)) {
        if (controls.length >= maxItems) break;
        if (!isVisible(el)) continue;
        const tag = el.tagName.toLowerCase();
        const typeAttr = (el.getAttribute('type') || '').toLowerCase();
        if (typeAttr === 'hidden') continue;
        eidCounter += 1;
        const eid = `e${eidCounter}`;
        el.setAttribute('data-mv-eid', eid);
        const role = el.getAttribute('role') || (typeAttr ? `${tag}:${typeAttr}` : tag);
        const label = getLabel(el);
        const disabled = el.disabled || el.getAttribute('aria-disabled') === 'true';
        const rect = el.getBoundingClientRect();
        let stateInfo = '';
        if (typeAttr === 'password') {
            stateInfo = ' [PASSWORD - از کاربر بخواه وارد کند]';
        } else if (tag === 'input' || tag === 'textarea' || el.isContentEditable) {
            const val = (el.value !== undefined ? String(el.value) : (el.innerText || '')).trim();
            if (typeAttr === 'checkbox' || typeAttr === 'radio') {
                stateInfo = el.checked ? ' [checked]' : ' [unchecked]';
            } else if (val) {
                stateInfo = ` value="${val.slice(0, 60)}"`;
            }
        } else if (tag === 'select') {
            const opts = Array.from(el.options || []).slice(0, 8).map(o => o.text.trim()).filter(Boolean);
            stateInfo = ` options=[${opts.join(', ')}]`;
        } else if (el.getAttribute('aria-selected') === 'true') {
            stateInfo = ' [selected]';
        }
        const href = tag === 'a' && el.href ? ` href="${el.href.slice(0, 120)}"` : '';
        controls.push({
            handle: '@' + eid,
            role,
            label: label || '(بدون برچسب)',
            disabled: Boolean(disabled),
            x: Math.round(rect.left + rect.width / 2),
            y: Math.round(rect.top + rect.height / 2),
            line: `[@${eid}] [${role}] "${label || '(بدون برچسب)'}"${stateInfo}${disabled ? ' [disabled]' : ''}${href}`
        });
    }

    const scrollMax = Math.max(1, (document.documentElement.scrollHeight || 1) - window.innerHeight);
    const scrollPct = Math.min(100, Math.round((window.scrollY / scrollMax) * 100));
    return {
        title: document.title || '',
        url: window.location.href,
        scroll_pct: scrollPct,
        has_captcha: hasCaptcha,
        alerts,
        text: textLines.join('\\n'),
        controls,
    };
}"""


def _resolve_browser_locator(page: Any, target: str, *, for_fill: bool = False) -> Any:
    """Resolve @eN zero-vision handle, CSS selector, ARIA role/label, or visible text cleanly."""
    cleaned = target.strip()
    if re.fullmatch(r"@?e\d+", cleaned, re.I):
        eid = cleaned.lstrip("@").lower()
        return page.locator(f'[data-mv-eid="{eid}"]').first
    if cleaned.startswith(("#", ".", "[", "//")) or (
        for_fill and cleaned.startswith(("input", "textarea", "select"))
    ):
        return page.locator(cleaned).first
    if for_fill:
        return (
            page.get_by_label(cleaned, exact=False)
            .or_(page.get_by_placeholder(cleaned, exact=False))
            .or_(page.get_by_role("textbox", name=cleaned, exact=False))
        ).first
    return (
        page.get_by_role("button", name=cleaned, exact=False)
        .or_(page.get_by_role("link", name=cleaned, exact=False))
        .or_(page.get_by_text(cleaned, exact=False))
    ).first


def _run_semantic_web_map(page: Any, max_items: int = 80) -> dict[str, Any]:
    return dict(page.evaluate(_WEB_SEMANTIC_MAP_JS, max(10, min(150, int(max_items)))))


@tool(
    name="browser_read_page",
    description_fa="خواندن کامل متن صفحه‌ی وب به همراه نقشه‌ی المان‌های تعاملی (@e1, @e2...) برای تشخیص صفحات ناشناخته بدون نیاز به مدل تصویر",
    description_en="Read visible page text plus zero-vision interactive element map (@e1, @e2...) on any unknown web page.",
    risk="read",
    tags=("browser", "zero-vision"),
    timeout_sec=30.0,
)
def browser_read_page(max_chars: int = 12_000, ctx: ToolContext | None = None) -> ToolResult:
    """Extract readable Markdown text and interactive @eN handles from the active browser page."""

    def _op(page: Any) -> dict[str, Any]:
        return _run_semantic_web_map(page, max_items=70)

    try:
        data = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        parts: list[str] = [f"# {data['title']} ({data['url']}) | اسکرول: {data['scroll_pct']}%"]
        if data.get("has_captcha"):
            parts.append("⚠ هشدار: کپچا روی صفحه دیده شد — از کاربر بخواهید حل کند.")
        if data.get("alerts"):
            parts.append(
                "پنجره/اعلان باز روی صفحه:\n" + "\n".join(f"! {a}" for a in data["alerts"])
            )
        if data.get("text"):
            parts.append("## متن صفحه:\n" + str(data["text"])[: max(1500, max_chars // 2)])
        controls = data.get("controls") or []
        if controls:
            parts.append(
                "## المان‌های تعاملی (با شناسه‌ی @eN در browser_click / browser_fill / browser_select_option استفاده کن):\n"
                + "\n".join(str(c["line"]) for c in controls)
            )
        out = "\n\n".join(parts)[:max_chars]
        return ToolResult(ok=True, output=out or "صفحه متنی ندارد.", data=data)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در خواندن صفحه: {exc}")


@tool(
    name="browser_map_screen",
    description_fa="نقشه‌برداری دقیق المان‌های تعاملی (دکمه‌ها، فیلدها، تب‌ها، منوها و فرم‌ها) در هر صفحه‌ی وب ناشناخته با شناسه‌ی @e1, @e2 بدون نیاز به API بینایی",
    description_en="Map all visible interactive controls (@e1, @e2...) and modals/CAPTCHAs on any unknown webpage without needing a Vision API.",
    risk="read",
    tags=("browser", "zero-vision"),
    timeout_sec=30.0,
)
def browser_map_screen(max_items: int = 90, ctx: ToolContext | None = None) -> ToolResult:
    """Inspect any unknown web UI structurally using live DOM + ARIA semantics."""

    def _op(page: Any) -> dict[str, Any]:
        return _run_semantic_web_map(page, max_items=max_items)

    try:
        data = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        controls = data.get("controls") or []
        lines = [f"صفحه: {data['title']} | {data['url']} | اسکرول: {data['scroll_pct']}%"]
        if data.get("has_captcha"):
            lines.append("⚠ کپچا شناسایی شد: از کاربر کمک بخواهید.")
        for alert in data.get("alerts") or []:
            lines.append(f"[Modal/Alert] {alert}")
        lines.extend(str(c["line"]) for c in controls)
        return ToolResult(ok=True, output="\n".join(lines), data=data)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در نقشه‌برداری صفحه: {exc}")


@tool(
    name="browser_click",
    description_fa="کلیک روی یک دکمه، لینک یا المان در صفحه‌ی مرورگر با شناسه‌ی @eN، متن یا انتخابگر CSS",
    description_en="Click a link, button, tab, or control in the browser using @eN handle, visible text, or CSS selector.",
    risk="write",
    tags=("browser",),
    timeout_sec=30.0,
)
def browser_click(text_or_selector: str, ctx: ToolContext | None = None) -> ToolResult:
    """Click an element by @eN semantic handle, CSS selector, ARIA label, or visible text."""
    target = text_or_selector.strip()

    def _op(page: Any) -> dict[str, str]:
        loc = _resolve_browser_locator(page, target, for_fill=False)
        with contextlib.suppress(Exception):
            loc.scroll_into_view_if_needed(timeout=3_000)
        loc.click(timeout=8_000)
        with contextlib.suppress(Exception):
            page.wait_for_load_state("domcontentloaded", timeout=2_500)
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
    description_fa="پر کردن یک فیلد متنی در صفحه‌ی مرورگر با شناسه‌ی @eN، برچسب یا انتخابگر CSS (به‌جز فیلد رمز عبور)",
    description_en="Fill a non-password input or textarea in the browser using @eN handle, label, placeholder, or CSS selector.",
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
    """Fill a text input cleanly via @eN handle or label/selector; refuses password fields."""
    target = selector_or_label.strip()

    def _op(page: Any) -> str:
        loc = _resolve_browser_locator(page, target, for_fill=True)
        with contextlib.suppress(Exception):
            loc.scroll_into_view_if_needed(timeout=3_000)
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
    name="browser_select_option",
    description_fa="انتخاب گزینه‌ای از منوی کشویی (<select>) در صفحه‌ی مرورگر با شناسه‌ی @eN یا نام فیلد",
    description_en="Select an option by visible label or value inside a <select> dropdown in the browser.",
    risk="write",
    tags=("browser",),
    timeout_sec=25.0,
)
def browser_select_option(
    selector_or_handle: str,
    option_label_or_value: str,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Select a dropdown option by visible text or value cleanly."""
    target = selector_or_handle.strip()
    choice = option_label_or_value.strip()

    def _op(page: Any) -> str:
        loc = _resolve_browser_locator(page, target, for_fill=True)
        try:
            loc.select_option(label=choice, timeout=8_000)
        except Exception:
            loc.select_option(value=choice, timeout=8_000)
        return page.url

    try:
        url = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        return ToolResult(ok=True, output=f"گزینه‌ی «{choice}» انتخاب شد ({url}).")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"انتخاب گزینه ناموفق بود: {exc}")


@tool(
    name="browser_scroll_page",
    description_fa="اسکرول صفحه‌ی مرورگر به بالا یا پایین برای دیدن بخش‌های بعدی صفحات ناشناخته",
    description_en="Scroll the active browser page down, up, top, or bottom and return new scroll percentage.",
    risk="read",
    tags=("browser",),
)
def browser_scroll_page(
    direction: str = "down",
    amount: int = 650,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Scroll the current webpage vertically so new dynamic content/controls become visible."""
    d = direction.strip().lower()
    px = max(100, min(5000, int(amount)))

    def _op(page: Any) -> dict[str, int]:
        if d == "top":
            page.evaluate("window.scrollTo(0, 0)")
        elif d == "bottom":
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        elif d == "up":
            page.evaluate(f"window.scrollBy(0, -{px})")
        else:
            page.evaluate(f"window.scrollBy(0, {px})")
        pct = page.evaluate(
            "() => Math.min(100, Math.round((window.scrollY / Math.max(1, document.documentElement.scrollHeight - window.innerHeight)) * 100))"
        )
        return {"scroll_pct": int(pct)}

    try:
        info = _BROWSER_MANAGER.run(_op, channel=_channel_from_ctx(ctx))
        return ToolResult(
            ok=True,
            output=f"اسکرول صفحه انجام شد (موقعیت فعلی: {info['scroll_pct']}%).",
            data=info,
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"اسکرول صفحه ناموفق بود: {exc}")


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
        elif not _BROWSER_MANAGER._last_download_path:
            page.wait_for_timeout(1500)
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
