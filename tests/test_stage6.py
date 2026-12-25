"""Stage 6 tests: local HTTP server web_read + Playwright browser open/read/click/password guard."""

from __future__ import annotations

import functools
import http.server
import os
import socketserver
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from minevoice.paths import AppPaths
from minevoice.tools.browser import (
    browser_click,
    browser_close,
    browser_fill,
    browser_open,
    browser_read_page,
)
from minevoice.tools.web import parse_duckduckgo_html, web_read


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture()
def local_test_server(tmp_path: Path) -> Iterator[str]:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        """<!doctype html>
        <html lang="fa">
        <head><meta charset="utf-8"><title>صفحه آزمایشی ماین‌ویس</title></head>
        <body>
            <h1>سلام از سرور محلی</h1>
            <p>این یک متن آزمایشی برای بررسی خواندن و کلیک است.</p>
            <input type="text" placeholder="نام کاربر" />
            <input type="password" placeholder="رمز عبور" />
            <button onclick="document.getElementById('msg').textContent='کلیک انجام شد'">تایید آزمایش</button>
            <p id="msg"></p>
        </body>
        </html>""",
        encoding="utf-8",
    )
    handler = functools.partial(_QuietHandler, directory=str(site))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}/index.html"
        finally:
            httpd.shutdown()


def test_web_read_local_page_and_ddg_html_parser(local_test_server: str) -> None:
    res = web_read(local_test_server)
    assert res.ok
    assert "سلام از سرور محلی" in res.output

    sample_ddg = '<a class="result__a" href="https://code.visualstudio.com/">VS Code Official</a>'
    parsed = parse_duckduckgo_html(sample_ddg)
    assert len(parsed) == 1
    assert parsed[0]["href"] == "https://code.visualstudio.com/"


def _find_local_chromium() -> bool:
    for path in (
        os.environ.get("MINEVOICE_BROWSER_EXECUTABLE", ""),
        "/ms-playwright/chromium-1247/chrome-linux64/chrome",
        "/ms-playwright/chromium_headless_shell-1247/chrome-headless-shell-linux64/chrome-headless-shell",
    ):
        if path and Path(path).exists():
            return True
    return False


@pytest.mark.skipif(
    not _find_local_chromium(),
    reason="Playwright Chromium/Edge browser binary unavailable in this environment",
)
def test_playwright_browser_local_open_read_click_and_password_block(
    local_test_server: str,
    isolated_paths: AppPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINEVOICE_BROWSER_HEADLESS", "1")
    try:
        opened = browser_open(local_test_server)
        assert opened.ok, opened.error

        page_text = browser_read_page()
        assert page_text.ok
        assert "سلام از سرور محلی" in page_text.output

        # Non-password field fills cleanly
        filled = browser_fill("نام کاربر", "کاربر تست")
        assert filled.ok

        # Password field must be blocked
        pw_res = browser_fill("رمز عبور", "secret123")
        assert not pw_res.ok
        assert "رمز عبور" in (pw_res.error or "")

        clicked = browser_click("تایید آزمایش")
        assert clicked.ok
        after = browser_read_page()
        assert "کلیک انجام شد" in after.output
    finally:
        browser_close()
