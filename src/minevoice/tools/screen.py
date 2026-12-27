"""Screen inspection tool that works 100% even WITHOUT a Vision API via UIA + DOM + desktop context."""

from __future__ import annotations

import contextlib
from typing import Any

from minevoice.tools.browser import browser_map_screen, get_browser_manager
from minevoice.tools.computer import capture_screen_png_base64
from minevoice.tools.registry import ToolContext, ToolResult, tool
from minevoice.tools.system import collect_live_desktop_snapshot
from minevoice.tools.ui_automation import collect_zero_vision_window_map


def build_zero_vision_screen_report(
    *,
    snapshot: dict[str, Any] | None = None,
    uia_map: str = "",
    browser_map: str = "",
) -> str:
    """Assemble a rich structured screen description without requiring any Vision LLM API."""
    snap = snapshot if snapshot is not None else collect_live_desktop_snapshot()
    sections: list[str] = []

    active = snap.get("active_window") or {}
    if isinstance(active, dict) and active.get("title"):
        sections.append(f"پنجره‌ی فعال: {active['title']} ({active.get('process', '')})")
    else:
        sections.append("پنجره‌ی فعال: مشخص نشد (محیط دسکتاپ/مرورگر بررسی شد)")

    wins = snap.get("open_windows") or []
    if isinstance(wins, list) and wins:
        titles = " | ".join(
            f"{w.get('title', '')} ({w.get('process', '')})"
            for w in wins[:10]
            if isinstance(w, dict) and w.get("title")
        )
        if titles:
            sections.append(f"پنجره‌های باز: {titles}")

    b_text = browser_map
    if not b_text:
        mb = snap.get("managed_browser")
        if isinstance(mb, dict) and mb.get("url"):
            with contextlib.suppress(Exception):
                bm_res = browser_map_screen(max_items=60)
                if bm_res.ok and bm_res.output:
                    b_text = bm_res.output
            if not b_text:
                b_text = f"صفحه‌ی مرورگر هوشمند: {mb.get('title', '')} — {mb.get('url', '')}"
    if b_text:
        sections.append("نقشه‌ی صفحه‌ی مرورگر (بدون نیاز به مدل تصویر):\n" + b_text[:4000])

    u_text = uia_map or collect_zero_vision_window_map(
        str(active.get("title", "")) if isinstance(active, dict) else "",
        max_items=60,
    )
    if u_text:
        sections.append(
            "عناصر تعاملی پنجره‌ی فعال (UIA / بدون نیاز به مدل تصویر):\n" + u_text[:3500]
        )

    if snap.get("system"):
        sections.append(f"وضعیت سیستم: {snap['system']}")

    return "\n\n".join(sections).strip()


@tool(
    name="describe_screen",
    description_fa="تحلیل کامل صفحه یا برنامه‌ی فعال (هم با ساختار UIA/مرورگر بدون نیاز به Vision API و هم در صورت وجود با مدل بینایی)",
    description_en="Inspect the current screen/window using zero-vision UIA+DOM structural mapping, plus optional Vision LLM enhancement.",
    risk="read",
    tags=("screen", "vision", "zero-vision"),
    timeout_sec=45.0,
)
def describe_screen(
    question: str = "روی صفحه چه چیزی دیده می‌شود؟ به فارسی کوتاه و دقیق توضیح بده.",
    display: int | None = None,
    active_window_only: bool = False,
    mode: str = "auto",
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Analyze screen cleanly: works fully offline/text-only via UIA+DOM structure even when Vision API is unavailable."""
    chosen_mode = mode.strip().lower() or "auto"
    snap = collect_live_desktop_snapshot()
    mb = get_browser_manager().peek_active_page_info()
    if mb and not snap.get("managed_browser"):
        snap["managed_browser"] = mb
    structure_report = build_zero_vision_screen_report(snapshot=snap)

    has_vision = bool(
        ctx is not None
        and ctx.llm is not None
        and (
            ctx.settings is None
            or not hasattr(ctx.settings, "resolved_vision_model")
            or ctx.settings.resolved_vision_model()
        )
    )

    if chosen_mode == "vision" and not has_vision:
        return ToolResult(
            ok=False,
            output="",
            error="مدل فعلی از بینایی (Vision) پشتیبانی نمی‌کند. لطفاً از حالت خودکار/ساختاری استفاده کنید یا مدل دارای بینایی انتخاب کنید.",
        )

    if chosen_mode == "structure" or not has_vision:
        return ToolResult(
            ok=True,
            output=structure_report or "اطلاعات ساختاری صفحه در دسترس نیست.",
            data={"mode": "zero_vision_structure", "snapshot": snap},
        )

    try:
        capture = capture_screen_png_base64(display=display, active_window_only=active_window_only)
        enriched_question = question
        if structure_report:
            enriched_question = (
                f"{question}\n\nاطلاعات ساختاری فعلی صفحه:\n{structure_report[:2000]}"
            )
        assert ctx is not None and ctx.llm is not None
        answer = ctx.llm.describe_image(capture["image_base64"], enriched_question)
        combined = f"{answer}\n\n---\n{structure_report}" if structure_report else answer
        return ToolResult(
            ok=True,
            output=combined,
            data={
                "mode": "vision_plus_structure",
                "display": capture["display"],
                "width": capture["width"],
                "height": capture["height"],
            },
        )
    except Exception:
        # Seamless fallback: NEVER fail on missing/blocked Vision API when structural map exists!
        return ToolResult(
            ok=True,
            output=structure_report
            or "صفحه در حالت بدون مدل تصویر بررسی شد، اما عنصر متنی دیده نشد.",
            data={"mode": "zero_vision_fallback", "snapshot": snap},
        )
