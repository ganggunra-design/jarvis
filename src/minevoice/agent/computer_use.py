"""General See -> Decide -> Act -> Verify computer-use loop (UIA + shortcuts + Vision)."""

from __future__ import annotations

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
from minevoice.tools.ui_automation import uia_click_element, uia_inspect_window, uia_type_text

logger = logging.getLogger("minevoice.agent.computer_use")

_COMPUTER_USE_SYSTEM = """تو بخش کنترل مستقیم دسکتاپ «ماین‌ویس» هستی. در هر گام تصویر صفحه و (در صورت وجود) درخت عناصر پنجره را می‌بینی.
اولویت انتخاب عمل:
1) اگر عنصر با UIA پیدا می‌شود، از uia_click یا uia_type استفاده کن (دقیق‌تر از مختصات است).
2) اگر میان‌بر صفحه‌کلید هست (مثل win، win+r، alt+tab، ctrl+l، ctrl+s، enter) از press_keys استفاده کن.
3) در غیر این صورت با mouse_move / mouse_click / mouse_scroll / type_text عمل کن.
اگر به رمز عبور، کد یک‌بارمصرف، پنجره‌ی UAC یا کپچا رسیدی، فوراً action="pause_for_user" بفرست و توضیح فارسی بده.

فقط یک JSON معتبر با ساختار زیر برگردان (بدون متن اضافه):
{"thought": "توضیح کوتاه فارسی", "action": "done|pause_for_user|uia_click|uia_type|press_keys|mouse_click|mouse_move|mouse_scroll|type_text|wait", "args": {...}, "summary": "نتیجه وقتی done یا pause_for_user است"}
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
    """Executes up to max_steps of See -> Decide -> Act -> Verify Again."""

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
        res = uia_inspect_window(window_title, max_depth=3, max_items=40)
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
        llm: Any,
    ) -> dict[str, Any]:
        history_text = "\n".join(
            f"گام {r.step}: {r.action} -> {'موفق' if r.ok else 'خطا'} ({r.detail})"
            for r in history[-6:]
        )
        prompt = (
            f"{_COMPUTER_USE_SYSTEM}\n\n"
            f"هدف کاربر: {goal}\n"
            f"تاریخچه‌ی گام‌ها:\n{history_text or 'هنوز گامی اجرا نشده.'}\n"
            f"عناصر UIA پنجره‌ی فعال:\n{uia_tree[:2500] or 'در دسترس نیست'}\n"
        )

        if self._vision_decide_fn is not None:
            raw = self._vision_decide_fn(image_b64, prompt, goal)
        elif llm is not None and image_b64 and self.settings.resolved_vision_model():
            raw = llm.describe_image(image_b64, prompt)
        elif llm is not None and uia_tree:
            # No vision model available: fall back to UIA + keyboard-only LLM planning
            resp = llm.complete(
                [
                    {"role": "system", "content": _COMPUTER_USE_SYSTEM},
                    {"role": "user", "content": prompt},
                ]
            )
            raw = resp.content
        else:
            raise RuntimeError(
                "نه مدل بینایی در دسترس است و نه درخت رابط کاربری ویندوز (UIA) برای ادامه وجود دارد."
            )

        return self._parse_decision_json(raw)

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
        if act == "press_keys":
            return press_keys(str(args.get("combo", "")))
        if act == "mouse_move":
            return mouse_move(int(args.get("x", 0)), int(args.get("y", 0)))
        if act == "mouse_click":
            x = int(args.get("x", 0))
            y = int(args.get("y", 0))
            # Safety precision check: move cursor first when performing coordinate click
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
        """Run the iterative See -> Decide -> Act -> Verify loop up to max_steps."""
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

                image_b64 = ""
                try:
                    cap = self._screenshot_fn()
                    image_b64 = str(cap.get("image_base64", ""))
                except Exception as exc:
                    logger.debug("Screenshot skipped or failed: %s", exc)

                uia_tree = self._uia_inspect_fn(window_title)
                try:
                    decision = self._decide_next(goal, history, image_b64, uia_tree, llm)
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
    description_fa="اجرای خودکار یک هدف روی دسکتاپ یا هر برنامه‌ی دلخواه با دیدن صفحه، UIA، کیبورد و موس",
    description_en="Execute a multi-step desktop UI task iteratively using UIA, shortcuts, vision, and mouse/keyboard.",
    risk="write",
    tags=("computer", "agent"),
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
