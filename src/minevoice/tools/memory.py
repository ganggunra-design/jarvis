"""Long-term FTS5 user memory tools and conversation continuity."""

from __future__ import annotations

from minevoice.safety import request_confirmation
from minevoice.store.db import MineVoiceDB
from minevoice.tools.registry import ToolContext, ToolResult, tool


def _get_db(ctx: ToolContext | None) -> MineVoiceDB:
    if ctx is not None and ctx.db is not None:
        return ctx.db
    return MineVoiceDB()


@tool(
    name="remember_fact",
    description_fa="ذخیره‌ی یک نکته یا علاقه‌ی کاربر در حافظه‌ی بلندمدت برای گفتگوهای آینده",
    description_en="Save a long-term fact about the user into persistent FTS5 memory.",
    risk="write",
    tags=("memory",),
)
def remember_fact(fact: str, tags: str = "", ctx: ToolContext | None = None) -> ToolResult:
    """Store a user fact in SQLite FTS5 memory."""
    cleaned = fact.strip()
    if not cleaned:
        return ToolResult(ok=False, output="", error="متن حافظه نمی‌تواند خالی باشد.")
    db = _get_db(ctx)
    fact_id = db.add_fact(cleaned, tags=tags)
    return ToolResult(
        ok=True,
        output=f"در حافظه ذخیره شد (شناسه {fact_id}): {cleaned}",
        data={"id": fact_id, "fact": cleaned},
    )


@tool(
    name="recall_facts",
    description_fa="جستجو در حافظه‌ی بلندمدت کاربر برای یادآوری نکته‌های قبلی",
    description_en="Search stored long-term facts using FTS5.",
    risk="read",
    tags=("memory",),
)
def recall_facts(query: str = "", limit: int = 5, ctx: ToolContext | None = None) -> ToolResult:
    """Search stored facts in memory."""
    db = _get_db(ctx)
    hits = db.search_facts(query, limit=max(1, min(20, int(limit))))
    if not hits:
        return ToolResult(ok=True, output="موردی در حافظه پیدا نشد.", data={"facts": []})
    lines = [f"- [{f.id}] {f.fact}" for f in hits]
    return ToolResult(
        ok=True,
        output="\n".join(lines),
        data={"facts": [{"id": f.id, "fact": f.fact, "tags": f.tags} for f in hits]},
    )


@tool(
    name="forget_fact",
    description_fa="حذف یک مورد از حافظه‌ی بلندمدت با تأیید کاربر",
    description_en="Delete a stored fact from long-term memory after confirmation.",
    risk="danger",
    tags=("memory",),
)
def forget_fact(fact_id: int, ctx: ToolContext | None = None) -> ToolResult:
    """Delete a stored fact by id after user confirmation."""
    db = _get_db(ctx)
    if not request_confirmation("حذف مورد از حافظه", f"حذف حافظه‌ی شماره {fact_id}", "danger"):
        return ToolResult(ok=False, output="", error="حذف از حافظه لغو شد.")
    deleted = db.delete_fact(int(fact_id))
    if not deleted:
        return ToolResult(ok=False, output="", error=f"موردی با شناسه {fact_id} پیدا نشد.")
    return ToolResult(ok=True, output=f"مورد شماره {fact_id} از حافظه پاک شد.")


@tool(
    name="continue_previous_conversation",
    description_fa="بازیابی خلاصه و پیام‌های پایانی آخرین گفتگوی قبلی کاربر",
    description_en="Retrieve recent turns from the latest stored conversation session.",
    risk="read",
    tags=("memory",),
)
def continue_previous_conversation(ctx: ToolContext | None = None) -> ToolResult:
    """Fetch the latest stored conversation turns for continuity."""
    db = _get_db(ctx)
    sid = db.latest_session_id()
    if not sid:
        return ToolResult(ok=True, output="گفتگوی قبلی ثبت نشده است.")
    msgs = db.get_messages(sid, limit=10)
    lines = [f"{m.role}: {m.content[:220]}" for m in msgs if m.content]
    return ToolResult(ok=True, output="\n".join(lines) or "گفتگوی قبلی خالی است.")
