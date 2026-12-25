"""Screen inspection tool capturing displays/windows and asking the configured vision LLM."""

from __future__ import annotations

from minevoice.tools.computer import capture_screen_png_base64
from minevoice.tools.registry import ToolContext, ToolResult, tool


@tool(
    name="describe_screen",
    description_fa="گرفتن اسکرین‌شات از صفحه یا پنجره‌ی فعال و توضیح دادن آنچه روی صفحه است",
    description_en="Capture a screenshot of a monitor or active window and describe it using the vision model.",
    risk="read",
    tags=("screen", "vision"),
    timeout_sec=45.0,
)
def describe_screen(
    question: str = "روی صفحه چه چیزی دیده می‌شود؟ به فارسی کوتاه و دقیق توضیح بده.",
    display: int | None = None,
    active_window_only: bool = False,
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Capture screen and ask the vision model to analyze what is visible."""
    if ctx is None or ctx.llm is None:
        return ToolResult(ok=False, output="", error="مدل بینایی در دسترس نیست.")

    if (
        ctx.settings is not None
        and hasattr(ctx.settings, "resolved_vision_model")
        and not ctx.settings.resolved_vision_model()
    ):
        return ToolResult(
            ok=False,
            output="",
            error="مدل فعلی از بینایی (Vision) پشتیبانی نمی‌کند. لطفاً در تنظیمات مدل دارای بینایی انتخاب کنید.",
        )

    try:
        capture = capture_screen_png_base64(display=display, active_window_only=active_window_only)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در گرفتن اسکرین‌شات: {exc}")

    try:
        answer = ctx.llm.describe_image(capture["image_base64"], question)
        return ToolResult(
            ok=True,
            output=answer,
            data={
                "display": capture["display"],
                "width": capture["width"],
                "height": capture["height"],
            },
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"تحلیل تصویر صفحه ناموفق بود: {exc}")
