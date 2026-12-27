"""Colloquial Persian datetime parser and persistent APScheduler reminder tools."""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from minevoice.agent.normalize import normalize_persian_chars
from minevoice.events import EventBus, EventType
from minevoice.i18n.fa import to_ascii_digits
from minevoice.store.db import MineVoiceDB, StoredReminder
from minevoice.tools.registry import ToolContext, ToolResult, tool
from minevoice.tools.system import show_windows_notification

# Python weekday(): Monday=0 .. Sunday=6
_PERSIAN_WEEKDAYS: dict[str, int] = {
    "دوشنبه": 0,
    "سه شنبه": 1,
    "سه‌شنبه": 1,
    "چهارشنبه": 2,
    "پنج شنبه": 3,
    "پنج‌شنبه": 3,
    "پنجشنبه": 3,
    "جمعه": 4,
    "شنبه": 5,
    "یکشنبه": 6,
    "یک شنبه": 6,
}

_PERIOD_DEFAULT_HOUR: dict[str, int] = {
    "صبح": 9,
    "ظهر": 12,
    "بعدازظهر": 15,
    "بعد از ظهر": 15,
    "عصر": 17,
    "شب": 21,
}


@dataclass(frozen=True, slots=True)
class ParsedReminderTime:
    """Result of parsing a colloquial Persian date/time phrase."""

    trigger_at: datetime
    is_recurring: bool
    cron_expr: str | None
    label_fa: str


_PERSIAN_NUMBER_WORDS: tuple[tuple[str, str], ...] = (
    ("چهل و پنج", "45"),
    ("پانزده", "15"),
    ("پونزده", "15"),
    ("دوازده", "12"),
    ("یازده", "11"),
    ("شصت", "60"),
    ("چهل", "40"),
    ("بیست", "20"),
    ("چهار", "4"),
    ("پنج", "5"),
    ("هفت", "7"),
    ("هشت", "8"),
    ("یک", "1"),
    ("یه", "1"),
    ("دو", "2"),
    ("سه", "3"),
    ("شش", "6"),
    ("نه", "9"),
    ("ده", "10"),
)


def _normalize_number_words(text: str) -> str:
    out = text
    for word, digit in _PERSIAN_NUMBER_WORDS:
        out = re.sub(rf"(?<!\w){re.escape(word)}(?!\w|\s*شنبه)", digit, out)
    return out


def _extract_clock(text: str) -> tuple[int, int] | None:
    match = re.search(r"(?:ساعت\s*)?(\d{1,2})(?::(\d{2}))?(?:\s*و\s*نیم)?", text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = 30 if ("و نیم" in text and not match.group(2)) else int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    if any(p in text for p in ("عصر", "بعدازظهر", "بعد از ظهر", "شب", "امشب")) and 1 <= hour <= 11:
        hour += 12
    return hour, minute


def parse_persian_datetime(
    phrase: str,
    *,
    now: datetime | None = None,
) -> ParsedReminderTime:
    """Parse colloquial Persian time expressions into an absolute datetime or cron rule."""
    ref = now or datetime.now()
    cleaned = to_ascii_digits(normalize_persian_chars(phrase))
    cleaned_zwnj = _normalize_number_words(cleaned.replace("\u200c", " "))

    # 1. Recurring daily: "هر روز ساعت ۸" / "هر شب ساعت ۲۲" / "هر روز صبح"
    if "هر روز" in cleaned_zwnj or "هر شب" in cleaned_zwnj or "هر صبح" in cleaned_zwnj:
        period_hour = 9
        for period, h in _PERIOD_DEFAULT_HOUR.items():
            if period in cleaned_zwnj:
                period_hour = h
                break
        if "هر شب" in cleaned_zwnj:
            period_hour = 21
        clock = _extract_clock(cleaned_zwnj)
        hour, minute = clock if clock is not None else (period_hour, 0)
        next_dt = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if next_dt <= ref:
            next_dt += timedelta(days=1)
        return ParsedReminderTime(
            trigger_at=next_dt,
            is_recurring=True,
            cron_expr=f"{minute} {hour} * * *",
            label_fa=f"هر روز ساعت {hour:02d}:{minute:02d}",
        )

    # 2. Relative durations & quick timers: "۱۰ ثانیه دیگه", "نیم ساعت دیگه", "۲۰ دقیقه", "۲ ساعت دیگه"
    rel_sec = re.search(r"(\d+)\s*ثانیه", cleaned_zwnj)
    if rel_sec:
        secs = max(5, int(rel_sec.group(1)))
        target = ref + timedelta(seconds=secs)
        return ParsedReminderTime(target, False, None, f"{secs} ثانیه‌ی دیگر")

    if "نیم ساعت" in cleaned_zwnj:
        target = ref + timedelta(minutes=30)
        return ParsedReminderTime(target, False, None, "۳۰ دقیقه‌ی دیگر")
    if "ربع" in cleaned_zwnj:
        target = ref + timedelta(minutes=15)
        return ParsedReminderTime(target, False, None, "۱۵ دقیقه‌ی دیگر")

    rel_min = re.search(r"(\d+)\s*دقیقه", cleaned_zwnj)
    if rel_min:
        mins = max(1, int(rel_min.group(1)))
        target = ref + timedelta(minutes=mins)
        return ParsedReminderTime(target, False, None, f"{mins} دقیقه‌ی دیگر")

    rel_hour = re.search(r"(\d+)\s*ساعت\s*(?:دیگه|دیگر|بعد)?", cleaned_zwnj)
    if rel_hour:
        hrs = max(1, int(rel_hour.group(1)))
        target = ref + timedelta(hours=hrs)
        return ParsedReminderTime(target, False, None, f"{hrs} ساعت دیگر")

    rel_day = re.search(r"(\d+)\s*روز\s*(?:دیگه|دیگر|بعد)", cleaned_zwnj)
    if rel_day:
        days = max(1, int(rel_day.group(1)))
        clock = _extract_clock(cleaned_zwnj) or (9, 0)
        target = (ref + timedelta(days=days)).replace(
            hour=clock[0], minute=clock[1], second=0, microsecond=0
        )
        return ParsedReminderTime(target, False, None, f"{days} روز دیگر")

    # 3. Day offset ("امروز", "امشب", "فردا", "پس فردا") or weekday ("سه‌شنبه صبح")
    day_offset: int | None = None
    if "پس فردا" in cleaned_zwnj or "پس‌فردا" in cleaned:
        day_offset = 2
    elif "فردا" in cleaned_zwnj:
        day_offset = 1
    elif "امروز" in cleaned_zwnj or "امشب" in cleaned_zwnj:
        day_offset = 0
    else:
        for name, wd in sorted(_PERSIAN_WEEKDAYS.items(), key=lambda x: len(x[0]), reverse=True):
            if name in cleaned_zwnj or name in cleaned:
                delta = (wd - ref.weekday()) % 7
                if delta == 0:
                    delta = 7
                day_offset = delta
                break

    default_hour = 21 if "امشب" in cleaned_zwnj else 9
    if "امشب" not in cleaned_zwnj:
        for period, h in _PERIOD_DEFAULT_HOUR.items():
            if period in cleaned_zwnj:
                default_hour = h
                break

    clock = _extract_clock(cleaned_zwnj)
    if day_offset is not None:
        hour, minute = clock if clock is not None else (default_hour, 0)
        target = (ref + timedelta(days=day_offset)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if day_offset == 0 and target <= ref:
            target += timedelta(days=1)
        return ParsedReminderTime(target, False, None, target.strftime("%Y-%m-%d %H:%M"))

    if clock is not None:
        hour, minute = clock
        target = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= ref:
            target += timedelta(days=1)
        return ParsedReminderTime(target, False, None, target.strftime("%Y-%m-%d %H:%M"))

    raise ValueError(f"زمان یادآور قابل تشخیص نبود: «{phrase}»")


class ReminderManager:
    """Schedules one-shot and recurring reminders backed by SQLite + APScheduler."""

    def __init__(
        self,
        *,
        db: MineVoiceDB,
        event_bus: EventBus | None = None,
        on_fire: Callable[[StoredReminder], None] | None = None,
    ) -> None:
        self.db = db
        self.event_bus = event_bus
        self.on_fire = on_fire
        self._scheduler = BackgroundScheduler()
        self._started = False

    def start(self) -> None:
        """Start APScheduler and reload pending reminders from SQLite."""
        if not self._started:
            self._scheduler.start()
            self._started = True
        self.reload_pending()

    def stop(self) -> None:
        """Shut down APScheduler cleanly."""
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False

    def reload_pending(self) -> int:
        """Schedule every pending reminder stored in SQLite."""
        count = 0
        now_ts = datetime.now().timestamp()
        for rem in self.db.list_reminders(status="pending"):
            if not rem.is_recurring and rem.trigger_at <= now_ts:
                self._fire_reminder(rem)
                continue
            self._schedule_job(rem)
            count += 1
        return count

    def _schedule_job(self, rem: StoredReminder) -> None:
        if not self._started:
            return
        if rem.is_recurring and rem.cron_expr:
            minute, hour, day, month, dow = rem.cron_expr.split()
            trigger: Any = CronTrigger(
                minute=minute, hour=hour, day=day, month=month, day_of_week=dow
            )
        else:
            trigger = DateTrigger(run_date=datetime.fromtimestamp(rem.trigger_at))
        self._scheduler.add_job(
            self._fire_reminder,
            trigger=trigger,
            args=[rem],
            id=rem.id,
            replace_existing=True,
        )

    def _fire_reminder(self, rem: StoredReminder) -> None:
        if not rem.is_recurring:
            self.db.mark_reminder_status(rem.id, "fired")
        with contextlib.suppress(Exception):
            show_windows_notification("یادآور ماین‌ویس", rem.text)
        if self.event_bus is not None:
            self.event_bus.emit(EventType.REMINDER_FIRED, id=rem.id, text=rem.text)
        if self.on_fire is not None:
            with contextlib.suppress(Exception):
                self.on_fire(rem)

    def add_reminder(
        self,
        when: str,
        message: str,
        *,
        now: datetime | None = None,
    ) -> StoredReminder:
        """Parse Persian time, persist to SQLite, and schedule APScheduler job."""
        parsed = parse_persian_datetime(when, now=now)
        rem_id = f"rem-{uuid.uuid4().hex[:8]}"
        ts = parsed.trigger_at.timestamp()
        self.db.upsert_reminder(
            rem_id,
            message.strip(),
            ts,
            cron_expr=parsed.cron_expr,
            is_recurring=parsed.is_recurring,
            status="pending",
        )
        rem = StoredReminder(
            id=rem_id,
            text=message.strip(),
            trigger_at=ts,
            cron_expr=parsed.cron_expr,
            is_recurring=parsed.is_recurring,
            status="pending",
            created_at=ts,
        )
        self._schedule_job(rem)
        return rem

    def cancel_reminder(self, reminder_id: str) -> bool:
        """Cancel a scheduled reminder."""
        if self._started:
            with contextlib.suppress(Exception):
                self._scheduler.remove_job(reminder_id)
        return self.db.mark_reminder_status(reminder_id, "cancelled")


_ACTIVE_REMINDER_MANAGER: ReminderManager | None = None


def set_reminder_manager(manager: ReminderManager | None) -> None:
    """Register the active ReminderManager instance."""
    global _ACTIVE_REMINDER_MANAGER
    _ACTIVE_REMINDER_MANAGER = manager


def _get_manager(ctx: ToolContext | None) -> ReminderManager:
    if _ACTIVE_REMINDER_MANAGER is not None:
        return _ACTIVE_REMINDER_MANAGER
    db = ctx.db if (ctx is not None and ctx.db is not None) else MineVoiceDB()
    return ReminderManager(db=db)


@tool(
    name="set_reminder",
    description_fa="ثبت یادآور با زمان‌های فارسی محاوره‌ای (مثل فردا ساعت ۹ یا هر روز ساعت ۸)",
    description_en="Schedule a one-shot or recurring reminder from a Persian time phrase.",
    risk="write",
    tags=("reminders",),
)
def set_reminder(when: str, message: str, ctx: ToolContext | None = None) -> ToolResult:
    """Create and persist a reminder from a colloquial Persian time phrase."""
    try:
        mgr = _get_manager(ctx)
        rem = mgr.add_reminder(when, message)
        dt_str = datetime.fromtimestamp(rem.trigger_at).strftime("%Y-%m-%d %H:%M")
        kind = "تکرارشونده" if rem.is_recurring else "یک‌باره"
        return ToolResult(
            ok=True,
            output=f"یادآور {kind} ثبت شد ({dt_str}): «{rem.text}» (شناسه: {rem.id})",
            data={"id": rem.id, "trigger_at": rem.trigger_at, "is_recurring": rem.is_recurring},
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="list_reminders",
    description_fa="نمایش یادآورهای فعال و در انتظار",
    description_en="List pending scheduled reminders.",
    risk="read",
    tags=("reminders",),
)
def list_reminders(ctx: ToolContext | None = None) -> ToolResult:
    """List pending reminders."""
    mgr = _get_manager(ctx)
    items = mgr.db.list_reminders(status="pending")
    if not items:
        return ToolResult(ok=True, output="یادآور فعالی ثبت نشده است.")
    lines = [
        f"- [{r.id}] {datetime.fromtimestamp(r.trigger_at).strftime('%Y-%m-%d %H:%M')}: {r.text}"
        for r in items
    ]
    return ToolResult(ok=True, output="\n".join(lines))


@tool(
    name="cancel_reminder",
    description_fa="لغو و حذف یک یادآور با شناسه‌ی آن",
    description_en="Cancel a scheduled reminder by its ID.",
    risk="write",
    tags=("reminders",),
)
def cancel_reminder(reminder_id: str, ctx: ToolContext | None = None) -> ToolResult:
    """Cancel a scheduled reminder by ID."""
    mgr = _get_manager(ctx)
    ok = mgr.cancel_reminder(reminder_id.strip())
    return ToolResult(
        ok=ok,
        output=f"یادآور {reminder_id} لغو شد." if ok else "یادآوری با این شناسه پیدا نشد.",
    )
