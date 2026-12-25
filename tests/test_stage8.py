"""Stage 8 tests: 10 Persian datetime parser cases, FTS5 memory, one-shot/recurring reminders."""

from __future__ import annotations

from datetime import datetime, timedelta

from minevoice.paths import AppPaths
from minevoice.safety import get_confirmation_coordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.memory import forget_fact, recall_facts, remember_fact
from minevoice.tools.registry import ToolContext
from minevoice.tools.reminders import ReminderManager, parse_persian_datetime


def test_parse_persian_datetime_ten_colloquial_cases() -> None:
    # Wednesday 2026-12-23 10:00 (weekday() == 2)
    ref = datetime(2026, 12, 23, 10, 0, 0)

    # 1. Tomorrow at 9
    p1 = parse_persian_datetime("فردا ساعت ۹", now=ref)
    assert p1.trigger_at == datetime(2026, 12, 24, 9, 0, 0)
    assert p1.is_recurring is False

    # 2. Next Tuesday morning (from Wednesday -> +6 days = Dec 29 at 09:00)
    p2 = parse_persian_datetime("سه‌شنبه صبح", now=ref)
    assert p2.trigger_at.weekday() == 1
    assert p2.trigger_at.hour == 9

    # 3. 20 minutes from now
    p3 = parse_persian_datetime("۲۰ دقیقه‌ی دیگه", now=ref)
    assert p3.trigger_at == ref + timedelta(minutes=20)

    # 4. Daily recurring at 8
    p4 = parse_persian_datetime("هر روز ساعت ۸", now=ref)
    assert p4.is_recurring is True
    assert p4.cron_expr == "0 8 * * *"

    # 5. Half an hour from now
    p5 = parse_persian_datetime("نیم ساعت دیگه", now=ref)
    assert p5.trigger_at == ref + timedelta(minutes=30)

    # 6. 2 hours from now
    p6 = parse_persian_datetime("۲ ساعت دیگه", now=ref)
    assert p6.trigger_at == ref + timedelta(hours=2)

    # 7. Today 5pm
    p7 = parse_persian_datetime("امروز ساعت ۵ عصر", now=ref)
    assert p7.trigger_at == datetime(2026, 12, 23, 17, 0, 0)

    # 8. Day after tomorrow night
    p8 = parse_persian_datetime("پس‌فردا شب", now=ref)
    assert p8.trigger_at == datetime(2026, 12, 25, 21, 0, 0)

    # 9. Recurring every night at 22:30
    p9 = parse_persian_datetime("هر شب ساعت ۲۲:۳۰", now=ref)
    assert p9.is_recurring is True
    assert p9.cron_expr == "30 22 * * *"

    # 10. Explicit time today
    p10 = parse_persian_datetime("ساعت ۱۴:۱۵", now=ref)
    assert p10.trigger_at == datetime(2026, 12, 23, 14, 15, 0)


def test_memory_tools_roundtrip_and_confirmed_delete(isolated_paths: AppPaths) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    ctx = ToolContext(db=db)

    res = remember_fact("قهوه‌ی اسپرسو دوست دارد", tags="preference", ctx=ctx)
    assert res.ok
    fact_id = int(res.data["id"])

    found = recall_facts("اسپرسو", ctx=ctx)
    assert "اسپرسو" in found.output

    coord = get_confirmation_coordinator()
    coord.set_handler(lambda _req: True)
    try:
        deleted = forget_fact(fact_id, ctx=ctx)
        assert deleted.ok
    finally:
        coord.set_handler(None)
    db.close()


def test_reminders_persistence_oneshot_and_recurring(isolated_paths: AppPaths) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    fired: list[str] = []
    mgr = ReminderManager(db=db, on_fire=lambda rem: fired.append(rem.text))
    mgr.start()
    try:
        ref = datetime(2026, 12, 23, 10, 0, 0)
        one = mgr.add_reminder("فردا ساعت ۹", "به پروژه سر بزن", now=ref)
        rec = mgr.add_reminder("هر روز ساعت ۸", "مرور کارها", now=ref)
        assert one.is_recurring is False
        assert rec.is_recurring is True
        assert len(db.list_reminders(status="pending")) == 2

        # Simulate firing an overdue one-shot reminder on restart
        past_id = "rem-overdue"
        db.upsert_reminder(past_id, "یادآور گذشته", datetime(2020, 1, 1).timestamp())
        mgr.reload_pending()
        assert "یادآور گذشته" in fired
        assert mgr.cancel_reminder(one.id) is True
    finally:
        mgr.stop()
        db.close()
