"""General See -> Decide -> Act -> Verify computer-use loop (Zero-Vision UIA/DOM first + Vision fallback)."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from minevoice.config import Settings
from minevoice.events import EventBus, EventType
from minevoice.tools.computer import (
    capture_screen_png_base64,
    clear_emergency_stop,
    dictate,
    is_emergency_stopped,
    mouse_click,
    mouse_move,
    mouse_scroll,
    press_keys,
    release_all_held_keys,
    trigger_emergency_stop,
    type_text,
    wait_ms,
)
from minevoice.tools.registry import ToolContext, ToolResult, tool
from minevoice.tools.screen import build_zero_vision_screen_report
from minevoice.tools.system import collect_live_desktop_snapshot
from minevoice.tools.ui_automation import uia_click_element, uia_inspect_window, uia_type_text

logger = logging.getLogger("minevoice.agent.computer_use")

_COMPUTER_USE_SYSTEM = """تو بخش کنترل مستقیم و خودمختار صفحه‌ی «ماین‌ویس» هستی که حتی روی صفحات و برنامه‌های کاملاً ناشناخته و بدون نیاز به مدل تشخیص تصویر (Vision API) کار می‌کند.
در هر گام نقشه‌ی ساختاری صفحه (المان‌های `@w1, @w2...` ویندو یا `@e1, @e2...` مرورگر و مختصات و مقادیرشان) به تو داده می‌شود.
اولویت انتخاب عمل:
1) اگر صفحه‌ی وب است و شناسه‌های `@eN` هست: از `browser_click` یا `browser_fill` با `@eN` استفاده کن.
2) اگر پنجره‌ی ویندوزی است و شناسه‌های `@wN` یا نام کنترل هست: از `uia_click` یا `uia_type` استفاده کن (خودش در صورت نیاز از مختصات `@(cx,cy)` هم کمک می‌گیرد).
3) اگر میان‌بر صفحه‌کلید هست (مثل win، win+r، alt+tab، tab، enter، ctrl+l، ctrl+s، ctrl+f) از `press_keys` و برای تایپ متن طولانی از `dictate` استفاده کن.
4) فقط وقتی هیچ شناسه‌ای نیست از `mouse_move` / `mouse_click` / `mouse_scroll` / `type_text` استفاده کن.
اگر به رمز عبور (`[PASSWORD]`)، کد یک‌بارمصرف، پنجره‌ی UAC یا کپچا رسیدی، فوراً action="pause_for_user" بفرست و توضیح فارسی بده.

فقط یک JSON معتبر با ساختار زیر برگردان (بدون متن اضافه):
{"thought": "توضیح کوتاه فارسی", "action": "done|pause_for_user|uia_click|uia_type|browser_click|browser_fill|press_keys|dictate|mouse_click|mouse_move|mouse_scroll|type_text|wait", "args": {...}, "summary": "نتیجه وقتی done یا pause_for_user است"}
"""


@dataclass(slots=True)
class ComputerStepRecord:
    """Single executed step inside the computer-use loop."""

    step: int
    thought: str
    action: str
    ok: bool
    detail: str


class ComputerUseRunner:
    """Executes up to max_steps of Zero-Vision-first See -> Decide -> Act -> Verify."""

    def __init__(
        self,
        *,
        settings: Settings,
        event_bus: EventBus | None = None,
        max_steps: int = 15,
        screenshot_fn: Callable[[], dict[str, Any]] | None = None,
        uia_inspect_fn: Callable[[str], str] | None = None,
        vision_decide_fn: Callable[[str, str, str], str] | None = None,
    ) -> None:
        self.settings = settings
        self.event_bus = event_bus
        self.max_steps = max_steps
        self._screenshot_fn = screenshot_fn or (lambda: capture_screen_png_base64())
        self._uia_inspect_fn = uia_inspect_fn or self._default_uia_inspect
        self._vision_decide_fn = vision_decide_fn

    @staticmethod
    def _default_uia_inspect(window_title: str) -> str:
        if sys.platform != "win32":
            return ""
        res = uia_inspect_window(window_title, max_depth=5, max_items=70)
        return res.output if res.ok else ""

    def _emit_step(self, record: ComputerStepRecord) -> None:
        if self.event_bus is not None:
            self.event_bus.emit(
                EventType.COMPUTER_USE_STEP,
                step=record.step,
                thought=record.thought,
                action=record.action,
                ok=record.ok,
                detail=record.detail,
            )

    def _decide_next(
        self,
        goal: str,
        history: list[ComputerStepRecord],
        image_b64: str,
        uia_tree: str,
        structure_ctx: str,
        llm: Any,
    ) -> dict[str, Any]:
        history_text = "\n".join(
            f"گام {r.step}: {r.action} -> {'موفق' if r.ok else 'خطا'} ({r.detail})"
            for r in history[-6:]
        )
        stuck_hint = ""
        if (
            len(history) >= 2
            and history[-1].action == history[-2].action
            and (not history[-1].ok or history[-1].detail == history[-2].detail)
        ):
            stuck_hint = (
                "\n⚠ هشدار تکرار: دو گام قبلی مشابه بودند و پیشرفتی نداشتند؛ لطفاً روش جایگزین "
                "(کلیک روی شناسه‌ی دیگر `@wN`/`@eN`، اسکرول، `Tab`، `Alt` یا میان‌بر کیبورد) را انتخاب کن."
            )

        prompt = (
            f"{_COMPUTER_USE_SYSTEM}\n\n"
            f"هدف کاربر: {goal}\n"
            f"تاریخچه‌ی گام‌ها:\n{history_text or 'هنوز گامی اجرا نشده.'}{stuck_hint}\n\n"
            f"نقشه‌ی ساختاری صفحه و پنجره‌ها:\n{(structure_ctx or uia_tree or 'فقط کلیدهای میان‌بر در دسترس است')[:5000]}\n"
        )

        if self._vision_decide_fn is not None:
            raw = self._vision_decide_fn(image_b64, prompt, goal)
            return self._parse_decision_json(raw)

        if llm is None:
            raise RuntimeError("مدل زبانی برای تصمیم‌گیری در دسترس نیست.")

        # Zero-Vision First: whenever UIA/DOM/desktop structural context exists, decide without Vision API!
        has_rich_structure = bool(uia_tree.strip() or len(structure_ctx.strip()) > 30)
        if not has_rich_structure and image_b64 and self.settings.resolved_vision_model():
            with contextlib.suppress(Exception):
                raw = llm.describe_image(image_b64, prompt)
                return self._parse_decision_json(raw)

        resp = llm.complete(
            [
                {"role": "system", "content": _COMPUTER_USE_SYSTEM},
                {"role": "user", "content": prompt},
            ]
        )
        return self._parse_decision_json(resp.content)

    @staticmethod
    def _parse_decision_json(raw: str) -> dict[str, Any]:
        cleaned = raw.strip()
        if "```" in cleaned:
            parts = cleaned.split("```")
            for chunk in parts:
                chunk_s = chunk.strip()
                if chunk_s.startswith("json"):
                    chunk_s = chunk_s[4:].strip()
                if chunk_s.startswith("{"):
                    cleaned = chunk_s
                    break
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start : end + 1]
        data = json.loads(cleaned)
        if not isinstance(data, dict) or "action" not in data:
            raise ValueError("پاسخ مدل ساختار معتبر ندارد.")
        return data

    def _execute_action(self, action: str, args: dict[str, Any]) -> ToolResult:
        act = action.strip().lower()
        if act == "uia_click":
            return uia_click_element(
                window_title=str(args.get("window_title", "")),
                element_name_or_id=str(args.get("element", "")),
            )
        if act == "uia_type":
            return uia_type_text(
                window_title=str(args.get("window_title", "")),
                element_name_or_id=str(args.get("element", "")),
                text=str(args.get("text", "")),
            )
        if act == "browser_click":
            from minevoice.tools.browser import browser_click

            return browser_click(str(args.get("target", args.get("element", ""))))
        if act == "browser_fill":
            from minevoice.tools.browser import browser_fill

            return browser_fill(
                str(args.get("target", args.get("element", ""))),
                str(args.get("text", "")),
                submit=bool(args.get("submit", False)),
            )
        if act == "press_keys":
            return press_keys(str(args.get("combo", "")))
        if act == "dictate":
            return dictate(
                str(args.get("text", "")),
                clear_first=bool(args.get("clear_first", False)),
                press_enter=bool(args.get("press_enter", False)),
            )
        if act == "mouse_move":
            return mouse_move(int(args.get("x", 0)), int(args.get("y", 0)))
        if act == "mouse_click":
            x = int(args.get("x", 0))
            y = int(args.get("y", 0))
            mouse_move(x, y)
            return mouse_click(x, y, button=str(args.get("button", "left")))
        if act == "mouse_scroll":
            return mouse_scroll(
                int(args.get("x", 0)),
                int(args.get("y", 0)),
                amount=int(args.get("amount", -360)),
            )
        if act == "type_text":
            return type_text(str(args.get("text", "")))
        if act == "wait":
            return wait_ms(int(args.get("ms", 500)))
        return ToolResult(ok=False, output="", error=f"عمل ناشناخته: {action}")

    def run(
        self,
        goal: str,
        *,
        llm: Any = None,
        cancel_event: threading.Event | None = None,
        window_title: str = "",
    ) -> ToolResult:
        """Run the iterative Zero-Vision-first See -> Decide -> Act -> Verify loop up to max_steps."""
        clear_emergency_stop()
        history: list[ComputerStepRecord] = []

        try:
            for step in range(1, self.max_steps + 1):
                if (cancel_event is not None and cancel_event.is_set()) or is_emergency_stopped():
                    trigger_emergency_stop()
                    return ToolResult(
                        ok=False,
                        output="کنترل صفحه توسط کاربر متوقف شد.",
                        error="cancelled",
                        data={"steps": [asdict(r) for r in history]},
                    )

                uia_tree = self._uia_inspect_fn(window_title)
                snap = collect_live_desktop_snapshot()
                structure_ctx = build_zero_vision_screen_report(snapshot=snap, uia_map=uia_tree)

                image_b64 = ""
                needs_screenshot = self._vision_decide_fn is not None or (
                    not uia_tree.strip() and bool(self.settings.resolved_vision_model())
                )
                if needs_screenshot:
                    try:
                        cap = self._screenshot_fn()
                        image_b64 = str(cap.get("image_base64", ""))
                    except Exception as exc:
                        logger.debug("Screenshot skipped or failed: %s", exc)

                try:
                    decision = self._decide_next(
                        goal,
                        history,
                        image_b64,
                        uia_tree,
                        structure_ctx,
                        llm,
                    )
                except Exception as exc:
                    return ToolResult(
                        ok=False,
                        output="",
                        error=f"امکان تصمیم‌گیری خودکار روی صفحه وجود نداشت: {exc}",
                        data={"steps": [asdict(r) for r in history]},
                    )

                thought = str(decision.get("thought", ""))
                action = str(decision.get("action", "")).strip()
                args = decision.get("args") or {}
                summary = str(decision.get("summary", ""))

                if action == "done":
                    rec = ComputerStepRecord(
                        step=step,
                        thought=thought,
                        action="done",
                        ok=True,
                        detail=summary or "هدف انجام شد.",
                    )
                    history.append(rec)
                    self._emit_step(rec)
                    return ToolResult(
                        ok=True,
                        output=summary or "کار روی صفحه با موفقیت انجام شد.",
                        data={"steps": [asdict(r) for r in history]},
                    )

                if action == "pause_for_user":
                    rec = ComputerStepRecord(
                        step=step,
                        thought=thought,
                        action="pause_for_user",
                        ok=True,
                        detail=summary,
                    )
                    history.append(rec)
                    self._emit_step(rec)
                    return ToolResult(
                        ok=True,
                        output=summary
                        or "لطفاً این بخش (رمز عبور، UAC یا کپچا) را خودتان انجام دهید و بگویید ادامه بدهم.",
                        data={"paused_for_user": True, "steps": [asdict(r) for r in history]},
                    )

                res = self._execute_action(action, args if isinstance(args, dict) else {})
                rec = ComputerStepRecord(
                    step=step,
                    thought=thought,
                    action=action,
                    ok=res.ok,
                    detail=res.output if res.ok else (res.error or ""),
                )
                history.append(rec)
                self._emit_step(rec)

            return ToolResult(
                ok=False,
                output="",
                error=f"پس از {self.max_steps} گام هدف به‌طور کامل پایان نیافت.",
                data={"steps": [asdict(r) for r in history]},
            )
        finally:
            release_all_held_keys()


@tool(
    name="run_computer_task",
    description_fa="اجرای خودکار یک هدف روی دسکتاپ یا هر برنامه‌ی کاملاً ناشناخته با نقشه‌برداری UIA/DOM بدون نیاز به API بینایی",
    description_en="Execute a multi-step desktop/web UI task on any unfamiliar screen using zero-vision UIA/DOM mapping, shortcuts, and optional vision.",
    risk="write",
    tags=("computer", "agent", "zero-vision"),
    timeout_sec=120.0,
)
def run_computer_task(
    goal: str,
    window_title: str = "",
    ctx: ToolContext | None = None,
) -> ToolResult:
    """Delegate an arbitrary desktop GUI task to the iterative ComputerUseRunner."""
    settings = ctx.settings if ctx and ctx.settings else Settings()
    runner = ComputerUseRunner(settings=settings)
    return runner.run(
        goal,
        llm=ctx.llm if ctx else None,
        cancel_event=ctx.cancel_event if ctx else None,
        window_title=window_title,
    )
