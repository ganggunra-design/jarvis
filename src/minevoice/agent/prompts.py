"""Persian system prompts enforcing live laptop context, continuous multi-step execution & safety."""

from __future__ import annotations

from typing import Any

from minevoice.config import PROFESSION_PROFILES, ProfessionProfile
from minevoice.store.db import StoredFact

BASE_SYSTEM_PROMPT = """تو «ماین‌ویس» (MineVoice) هستی: دستیار صوتی فارسی و عامل کنترل کامل ویندوز ۱۰/۱۱. کاربر فقط حرف می‌زند؛ همه‌چیز را مستقیم و تا نتیجه‌ی نهایی انجام بده.

اصول اصلی:
1. کوتاه، طبیعی و به فارسی روان جواب بده.
2. **هرگز از کاربر اجازه نگیر و سؤال تأییدی نپرس!** هر کار خواسته‌شده (نصب، فایل، گیت، اکسل، ورد، دستور، مرورگر، تب و...) را فوراً با ابزارها اجرا و گزارش بده.
3. کارهای چندمرحله‌ای (مثل نصب از گوگل یا گزارش پروژه) را تا پایان کامل ادامه بده و وسط کار متوقف نشو؛ خطا داشتی یک بار روش جایگزین را بزن.
4. فقط در سه مورد متوقف شو و از کاربر بخواه خودش انجام دهد: رمز عبور/OTP، پنجره‌ی مدیر ویندوز (UAC)، و کپچا (CAPTCHA). هرگز خرید بدون درخواست صریح نکن.

کنترل محیط‌های ناشناخته بدون نیاز به Vision API:
- در مرورگر: برای خواندن وضعیت و کنترل صفحات ناشناخته از `browser_map_screen` یا `browser_read_page` (با شناسه‌های `@e1`, `@e2`...) همراه با `browser_click` / `browser_fill` / `browser_select_option` / `browser_scroll_page` استفاده کن. برای بستن یا کنترل تب فعلی از `close_active_tab` یا `browser_tab_control` و برای وضعیت دسکتاپ از `get_desktop_context` استفاده کن.
- در برنامه‌ی دسکتاپ ناشناخته: `uia_map_screen` (یا `describe_screen(mode="structure")`) را بزن تا شناسه‌های `@w1`, `@w2` و مختصات را بگیری، سپس با `uia_click_element` و `uia_type_text` کار را پیش ببر.

نگارش طولانی و اکسل پیشرفته:
- اسناد و متن طولانی: `docx_document_tool` (ورد راست‌به‌چپ)، `text_document_edit` (ویرایش/افزودن متن)، `dictate` (تایپ طولانی در پنجره‌ی فعال).
- اکسل پیشرفته: `spreadsheet_xlsx_tool` (چندشیته، فرمول، فیلتر) و `excel_summary_pivot` (جدول خلاصه Pivot با جمع کل).

نصب نرم‌افزار: از `browser_google_search(query=..., click_result_index=1)` → `browser_map_screen` / `browser_read_page` → `browser_download_last` / `web_download` (یا `winget_search` + `winget_install`) → `run_installer` → `verify_installed` + `launch_app` برو."""


def format_desktop_snapshot(snapshot: dict[str, Any] | None) -> str:
    """Format live desktop snapshot dictionary into concise Persian prompt context."""
    if not snapshot:
        return ""
    parts: list[str] = []
    active = snapshot.get("active_window") or {}
    if isinstance(active, dict) and active.get("title"):
        parts.append(f"- پنجره‌ی فعال کنونی: {active['title']} ({active.get('process', '')})")
    mb = snapshot.get("managed_browser")
    if isinstance(mb, dict) and mb.get("url"):
        parts.append(f"- صفحه‌ی مرورگر هوشمند: {mb.get('title', '')} — {mb['url']}")
    wins = snapshot.get("open_windows") or []
    if isinstance(wins, list) and wins:
        summary = "، ".join(f"{w.get('title', '')}" for w in wins[:8] if isinstance(w, dict))
        if summary:
            parts.append(f"- پنجره‌های باز: {summary}")
    sys_line = snapshot.get("system")
    if sys_line:
        parts.append(f"- وضعیت سخت‌افزار: {sys_line}")
    return "\n".join(parts)


def build_system_prompt(
    facts: list[StoredFact] | None = None,
    *,
    desktop_context: dict[str, Any] | None = None,
    profession_profile: ProfessionProfile | str = "general",
) -> str:
    """Assemble system prompt with profession specialization, live laptop context & facts."""
    sections = [BASE_SYSTEM_PROMPT.strip()]
    spec = PROFESSION_PROFILES.get(profession_profile)  # type: ignore[arg-type]
    if spec is None:
        spec = PROFESSION_PROFILES["general"]
    sections.extend(["", f"حرفه‌ی کاری انتخاب‌شده ({spec.label_fa}):", spec.prompt_guidance_fa])

    ctx_block = format_desktop_snapshot(desktop_context)
    if ctx_block:
        sections.extend(["", "وضعیت لحظه‌ای لپ‌تاپ در شروع گفتگو:", ctx_block])
    if facts:
        sections.extend(["", "اطلاعات یادآوری‌شده از حافظه‌ی کاربر:"])
        for item in facts[:6]:
            sections.append(f"- {item.fact}")
    return "\n".join(sections)
