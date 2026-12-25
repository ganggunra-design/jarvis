"""Persian (fa-IR) localization helpers and UI strings."""

from __future__ import annotations

_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_ENGLISH_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def to_persian_digits(text: str | int | float) -> str:
    """Convert ASCII digits in text or numbers to Persian numerals."""
    return str(text).translate(_PERSIAN_DIGITS)


def to_ascii_digits(text: str) -> str:
    """Convert Persian and Arabic-Indic digits in text to ASCII digits."""
    return text.translate(_ENGLISH_DIGITS)


STRINGS: dict[str, str] = {
    "app_title": "ماین‌ویس (MineVoice)",
    "tray_chat": "گفتگو",
    "tray_settings": "تنظیمات",
    "tray_activity": "گزارش فعالیت",
    "tray_stop": "توقف",
    "tray_exit": "خروج",
    "state_idle": "آماده",
    "state_listening": "در حال گوش‌دادن…",
    "state_thinking": "در حال فکر کردن…",
    "state_speaking": "در حال صحبت…",
    "confirm_title": "تأیید انجام کار",
    "confirm_accept": "تأیید (بله)",
    "confirm_reject": "لغو (نه)",
    "confirm_voice_hint": "برای تأیید بگویید «بله» یا «تأیید»، و برای انصراف بگویید «نه» یا «لغو».",
    "input_placeholder": "پیام خود را بنویسید یا دکمه‌ی Ctrl+Space را نگه دارید…",
    "fatal_crash_prefix": "برنامه بسته شد، گزارش خطا در مسیر زیر ذخیره شد:",
    "key_saved": "ذخیره شده",
    "key_missing": "ذخیره نشده",
    "uac_prompt": "لطفاً پنجره‌ی تأیید دسترسی مدیر (UAC) ویندوز را تأیید کنید تا ادامه بدهم.",
    "password_prompt": "برای حفظ امنیت، لطفاً رمز عبور یا کد تأیید را خودتان وارد کنید و بعد بگویید ادامه بدهم.",
    "captcha_prompt": "صفحه کپچا نشان داده شده است؛ لطفاً آن را حل کنید و بگویید تمام شد.",
}
