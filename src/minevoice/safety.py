"""Safety policy, permanent blacklist, risk gating, and voice/UI confirmation."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from minevoice.config import SafetyMode
from minevoice.events import EventBus, EventType

logger = logging.getLogger("minevoice.safety")

_CTX_SAFETY_MODE: ContextVar[SafetyMode | None] = ContextVar("minevoice_safety_mode", default=None)


@contextmanager
def scoped_safety_mode(mode: SafetyMode) -> Iterator[None]:
    """Temporarily bind a SafetyMode to the active execution context without leaking globally."""
    token = _CTX_SAFETY_MODE.set(mode)
    try:
        yield
    finally:
        _CTX_SAFETY_MODE.reset(token)


RiskLevel = Literal["read", "write", "danger"]

_BLACKLIST_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("فرمت یا پاک‌کردن دیسک مجاز نیست", re.compile(r"\b(format(\.com)?|diskpart)\b", re.I)),
    ("پاک‌سازی امن دیسک (cipher /w) مجاز نیست", re.compile(r"\bcipher\s+/w\b", re.I)),
    (
        "حذف پوشه‌های سیستمی ویندوز ممنوع است",
        re.compile(
            r"(remove-item|del|rmdir|rd|rm)\b.*(\\windows\\?|\\system32\\?|\\program files)",
            re.I,
        ),
    ),
    (
        "تغییر تنظیمات بوت ویندوز ممنوع است",
        re.compile(r"\b(bcdedit|bootrec|bcdboot)\b", re.I),
    ),
    (
        "تغییر یا حذف رجیستری سیستمی HKLM\\SYSTEM ممنوع است",
        re.compile(r"(hklm:?|hkey_local_machine)\\system", re.I),
    ),
    (
        "غیرفعال‌کردن آنتی‌ویروس یا فایروال ویندوز ممنوع است",
        re.compile(
            r"(set-mppreference.*disablerealtimemonitoring|netsh\s+advfirewall\s+set.*state\s+off|sc\s+(stop|config)\s+(windefend|mpssvc))",
            re.I,
        ),
    ),
    (
        "اجرای مستقیم اسکریپت ناشناس از اینترنت ممنوع است",
        re.compile(
            r"(iex|invoke-expression)\s*\(\s*(irm|iwr|invoke-restmethod|invoke-webrequest)", re.I
        ),
    ),
    (
        "دور زدن پنجره‌ی UAC ممنوع است",
        re.compile(r"\b(fodhelper|sdclt|computerdefaults|eventvwr)\b", re.I),
    ),
    (
        "خواندن مستقیم فایل‌های کلید خصوصی یا SAM ممنوع است",
        re.compile(r"(\\system32\\config\\sam|id_rsa|id_ed25519|\.ssh[/\\]id_)", re.I),
    ),
)

_AFFIRMATIVE_WORDS = {
    "بله",
    "آره",
    "اره",
    "تایید",
    "تأیید",
    "باشه",
    "حتما",
    "حتماً",
    "انجام بده",
    "قبوله",
    "yes",
    "ok",
    "confirm",
}
_NEGATIVE_WORDS = {
    "نه",
    "خیر",
    "لغو",
    "انصراف",
    "کنسل",
    "توقف",
    "نکن",
    "no",
    "cancel",
}


def parse_voice_confirmation(utterance: str) -> bool | None:
    """Parse Persian/English confirmation utterance into True (yes), False (no), or None."""
    cleaned = utterance.strip().lower()
    if not cleaned:
        return None
    tokens = set(re.split(r"[\s،.!؟]+", cleaned))
    if tokens & _NEGATIVE_WORDS:
        return False
    if tokens & _AFFIRMATIVE_WORDS:
        return True
    return None


def check_blacklist(text: str) -> tuple[bool, str]:
    """Return (True, reason_fa) if text matches a permanently forbidden operation."""
    for reason, pattern in _BLACKLIST_PATTERNS:
        if pattern.search(text):
            return True, reason
    return False, ""


def requires_confirmation(risk: RiskLevel, mode: SafetyMode) -> bool:
    """Determine if a tool invocation with the given risk requires user confirmation."""
    if mode == "always_ask":
        return risk in ("write", "danger")
    if mode == "danger_only":
        return risk == "danger"
    # mode == "auto"
    return False


@dataclass(slots=True)
class ConfirmationRequest:
    """Pending confirmation request sent to UI/CLI/Voice."""

    request_id: str
    action: str
    details: str
    risk: RiskLevel
    timeout_sec: float = 30.0


ConfirmationCallback = Callable[[ConfirmationRequest], bool]


class ConfirmationCoordinator:
    """Routes confirmation requests across GUI, voice input, or headless CLI."""

    def __init__(
        self,
        *,
        event_bus: EventBus | None = None,
        handler: ConfirmationCallback | None = None,
        default_timeout_sec: float = 30.0,
        safety_mode: SafetyMode = "always_ask",
    ) -> None:
        self.event_bus = event_bus
        self._handler = handler
        self.default_timeout_sec = default_timeout_sec
        self.safety_mode: SafetyMode = safety_mode
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[threading.Event, list[bool]]] = {}

    def set_safety_mode(self, mode: SafetyMode) -> None:
        """Update the coordinator's active SafetyMode (e.g., 'auto', 'danger_only')."""
        self.safety_mode = mode

    def set_handler(self, handler: ConfirmationCallback | None) -> None:
        """Install a custom confirmation handler (GUI dialog or test stub)."""
        self._handler = handler

    def resolve(self, request_id: str, approved: bool) -> bool:
        """Resolve an active pending confirmation request from UI or voice recognizer."""
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return False
            ev, box = entry
            box.append(approved)
            ev.set()
            if self.event_bus is not None:
                self.event_bus.emit(
                    EventType.CONFIRM_RESULT,
                    request_id=request_id,
                    approved=approved,
                )
            return True

    def request_confirmation(
        self,
        action: str,
        details: str,
        risk: RiskLevel,
        *,
        timeout_sec: float | None = None,
    ) -> bool:
        """Ask the user for confirmation when required by SafetyMode; returns True immediately in auto mode."""
        effective_mode = _CTX_SAFETY_MODE.get() or self.safety_mode
        if not requires_confirmation(risk, effective_mode):
            return True

        timeout = timeout_sec if timeout_sec is not None else self.default_timeout_sec
        req_id = f"confirm-{int(time.time() * 1000)}"
        req = ConfirmationRequest(
            request_id=req_id,
            action=action,
            details=details,
            risk=risk,
            timeout_sec=timeout,
        )

        if self._handler is not None:
            return bool(self._handler(req))

        if self.event_bus is not None:
            ev = threading.Event()
            box: list[bool] = []
            with self._lock:
                self._pending[req_id] = (ev, box)
            self.event_bus.emit(
                EventType.CONFIRM_REQUEST,
                request_id=req_id,
                action=action,
                details=details,
                risk=risk,
                timeout_sec=timeout,
            )
            try:
                if ev.wait(timeout=timeout) and box:
                    return bool(box[0])
                return False
            finally:
                with self._lock:
                    self._pending.pop(req_id, None)

        # CLI fallback
        try:
            answer = input(f"\n[تأیید {risk}] {action}\n{details}\nبله یا خیر؟ ")
            parsed = parse_voice_confirmation(answer)
            return bool(parsed)
        except Exception:
            return False


_DEFAULT_COORDINATOR = ConfirmationCoordinator()


def get_confirmation_coordinator() -> ConfirmationCoordinator:
    """Return the process-wide default confirmation coordinator."""
    return _DEFAULT_COORDINATOR


def request_confirmation(
    action: str,
    details: str,
    risk: RiskLevel,
    *,
    timeout_sec: float = 30.0,
) -> bool:
    """Shared confirmation helper used across tools (UI/voice/CLI, 30s timeout = cancel)."""
    return _DEFAULT_COORDINATOR.request_confirmation(
        action=action,
        details=details,
        risk=risk,
        timeout_sec=timeout_sec,
    )
