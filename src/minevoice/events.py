"""Thread-safe event bus connecting audio, agent loop, tools, and UI."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventType(StrEnum):
    """Typed event kinds emitted across MineVoice subsystems."""

    STATE_CHANGED = "state_changed"
    AUDIO_LEVEL = "audio_level"
    STT_PARTIAL = "stt_partial"
    STT_FINAL = "stt_final"
    USER_MESSAGE = "user_message"
    AGENT_DELTA = "agent_delta"
    AGENT_RESPONSE = "agent_response"
    TOOL_START = "tool_start"
    TOOL_PROGRESS = "tool_progress"
    TOOL_END = "tool_end"
    CONFIRM_REQUEST = "confirm_request"
    CONFIRM_RESULT = "confirm_result"
    ASK_USER_REQUEST = "ask_user_request"
    ASK_USER_RESULT = "ask_user_result"
    COMPUTER_USE_STEP = "computer_use_step"
    REMINDER_FIRED = "reminder_fired"
    UPDATE_AVAILABLE = "update_available"
    ERROR = "error"


@dataclass(slots=True)
class AgentEvent:
    """Payload emitted on the EventBus."""

    type: EventType
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


EventListener = Callable[[AgentEvent], None]


class EventBus:
    """Simple synchronous + thread-safe publish/subscribe event dispatcher."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._listeners: dict[EventType | None, list[EventListener]] = {}

    def subscribe(
        self,
        listener: EventListener,
        event_type: EventType | None = None,
    ) -> Callable[[], None]:
        """Register a listener for a specific EventType or all events (None)."""
        with self._lock:
            self._listeners.setdefault(event_type, []).append(listener)

        def unsubscribe() -> None:
            with self._lock:
                items = self._listeners.get(event_type, [])
                if listener in items:
                    items.remove(listener)

        return unsubscribe

    def emit(self, event_type: EventType, **data: Any) -> AgentEvent:
        """Emit an event to matching subscribers."""
        event = AgentEvent(type=event_type, data=data)
        with self._lock:
            targets = list(self._listeners.get(event_type, []))
            targets.extend(self._listeners.get(None, []))
        for listener in targets:
            with contextlib.suppress(Exception):
                # UI or plugin subscriber errors must never crash core pipelines.
                listener(event)
        return event
