"""Interactive ask_user tool for voice/UI choices and clarifying questions."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from minevoice.events import EventBus, EventType
from minevoice.tools.registry import ToolResult, tool


@dataclass(slots=True)
class AskUserRequest:
    """Question presented to the user via voice and on-screen buttons."""

    request_id: str
    question: str
    options: list[str]
    timeout_sec: float = 45.0


AskUserCallback = Callable[[AskUserRequest], str]


class AskUserCoordinator:
    """Bridges ask_user tool calls to GUI/voice or CLI input."""

    def __init__(self, event_bus: EventBus | None = None) -> None:
        self.event_bus = event_bus
        self._handler: AskUserCallback | None = None
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[threading.Event, list[str]]] = {}

    def set_handler(self, handler: AskUserCallback | None) -> None:
        """Register a UI or test callback for ask_user prompts."""
        self._handler = handler

    def resolve(self, request_id: str, answer: str) -> bool:
        """Provide the user's answer for a pending ask_user prompt."""
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return False
            ev, box = entry
            box.append(answer.strip())
            ev.set()
            if self.event_bus is not None:
                self.event_bus.emit(
                    EventType.ASK_USER_RESULT,
                    request_id=request_id,
                    answer=answer.strip(),
                )
            return True

    def ask(
        self,
        question: str,
        options: list[str] | None = None,
        *,
        timeout_sec: float = 45.0,
    ) -> str:
        """Ask the user a question via handler, EventBus, or CLI fallback."""
        opts = options or []
        req_id = f"ask-{int(time.time() * 1000)}"
        req = AskUserRequest(
            request_id=req_id,
            question=question,
            options=opts,
            timeout_sec=timeout_sec,
        )
        if self._handler is not None:
            return self._handler(req)

        if self.event_bus is not None:
            ev = threading.Event()
            box: list[str] = []
            with self._lock:
                self._pending[req_id] = (ev, box)
            self.event_bus.emit(
                EventType.ASK_USER_REQUEST,
                request_id=req_id,
                question=question,
                options=opts,
                timeout_sec=timeout_sec,
            )
            try:
                if ev.wait(timeout=timeout_sec) and box:
                    return box[0]
                return "پاسخی از کاربر دریافت نشد (زمان به پایان رسید)."
            finally:
                with self._lock:
                    self._pending.pop(req_id, None)

        try:
            suffix = f" ({' / '.join(opts)})" if opts else ""
            return input(f"\n[پرسش] {question}{suffix}: ").strip()
        except Exception:
            return ""


_ASK_COORDINATOR = AskUserCoordinator()


def get_ask_coordinator() -> AskUserCoordinator:
    """Return the process-wide ask_user coordinator."""
    return _ASK_COORDINATOR


@tool(
    name="ask_user",
    description_fa="پرسیدن سؤال یا گرفتن انتخاب/اطلاعات از کاربر به‌صورت صوتی و روی صفحه",
    description_en="Ask the user a clarifying question or offer choices via voice and UI.",
    risk="read",
    tags=("interaction",),
    timeout_sec=60.0,
)
def ask_user(question: str, options: list[str] | None = None) -> ToolResult:
    """Ask the user a question and return their voice or clicked response."""
    answer = _ASK_COORDINATOR.ask(question, options=options)
    if not answer:
        return ToolResult(ok=False, output="کاربر پاسخی نداد.", error="no_response")
    return ToolResult(ok=True, output=answer, data={"answer": answer})
