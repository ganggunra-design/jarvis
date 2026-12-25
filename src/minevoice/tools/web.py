"""Web search (ddgs + HTML fallback) and article extraction (trafilatura) tools."""

from __future__ import annotations

import html
import re
from urllib.parse import quote_plus

import httpx
import trafilatura

from minevoice.tools.registry import ToolResult, tool

_DDG_LINK_RE = re.compile(
    r'<a[^>]*class="result__a"[^>]*href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
    re.I | re.S,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def parse_duckduckgo_html(html_text: str, max_results: int = 5) -> list[dict[str, str]]:
    """Parse fallback DuckDuckGo HTML search results."""
    results: list[dict[str, str]] = []
    for match in _DDG_LINK_RE.finditer(html_text):
        title = html.unescape(_TAG_STRIP_RE.sub("", match.group("title"))).strip()
        href = html.unescape(match.group("href")).strip()
        if title and href:
            results.append({"title": title, "href": href, "body": ""})
        if len(results) >= max_results:
            break
    return results


@tool(
    name="web_search",
    description_fa="جستجوی وب همراه با فهرست نشانی‌های منبع",
    description_en="Search the web using ddgs with HTML fallback and return cited URLs.",
    risk="read",
    tags=("web",),
    timeout_sec=30.0,
)
def web_search(query: str, max_results: int = 5) -> ToolResult:
    """Search the web for current information with source URLs."""
    cleaned = query.strip()
    if not cleaned:
        return ToolResult(ok=False, output="", error="عبارت جستجو خالی است.")

    bounded = max(1, min(10, int(max_results)))
    errors: list[str] = []

    # Primary: ddgs
    try:
        from ddgs import DDGS

        hits = list(DDGS().text(cleaned, max_results=bounded))
        if hits:
            lines = [
                f"{i}. {h.get('title', '')}\n   منبع: {h.get('href', '')}\n   {h.get('body', '')}"
                for i, h in enumerate(hits, start=1)
            ]
            return ToolResult(ok=True, output="\n".join(lines), data={"results": hits})
    except Exception as exc:
        errors.append(f"ddgs: {exc}")

    # Fallback: DuckDuckGo HTML endpoint
    try:
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(cleaned)}"
        resp = httpx.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            follow_redirects=True,
            timeout=15.0,
        )
        resp.raise_for_status()
        hits = parse_duckduckgo_html(resp.text, max_results=bounded)
        if hits:
            lines = [
                f"{i}. {h['title']}\n   منبع: {h['href']}" for i, h in enumerate(hits, start=1)
            ]
            return ToolResult(ok=True, output="\n".join(lines), data={"results": hits})
    except Exception as exc:
        errors.append(f"html: {exc}")

    return ToolResult(
        ok=False,
        output="",
        error=f"جستجوی وب با خطا مواجه شد ({' | '.join(errors)}).",
    )


@tool(
    name="web_read",
    description_fa="خواندن متن اصلی یک صفحه‌ی وب برای خلاصه‌سازی فارسی با ارجاع به منبع",
    description_en="Fetch and extract clean main text from a webpage URL using trafilatura.",
    risk="read",
    tags=("web",),
    timeout_sec=30.0,
)
def web_read(url: str, max_chars: int = 8_000) -> ToolResult:
    """Download and extract readable text from a URL."""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    try:
        resp = httpx.get(
            cleaned,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            follow_redirects=True,
            timeout=20.0,
        )
        resp.raise_for_status()
        extracted = trafilatura.extract(resp.text, include_links=True) or ""
        if not extracted.strip():
            # Fallback to stripping script/style tags cleanly
            no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", resp.text, flags=re.I | re.S)
            extracted = re.sub(
                r"\s+", " ", html.unescape(_TAG_STRIP_RE.sub(" ", no_script))
            ).strip()
        if len(extracted) > max_chars:
            extracted = extracted[:max_chars] + "\n… [متن خلاصه شد]"
        return ToolResult(
            ok=True,
            output=f"منبع: {cleaned}\n\n{extracted}",
            data={"url": cleaned, "text": extracted},
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در خواندن نشانی {cleaned}: {exc}")
