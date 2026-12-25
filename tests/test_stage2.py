"""Stage 2 tests: ToolRegistry schemas, FakeLLM agent loop, cancel/error/safety, SQLite FTS5."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from minevoice.agent.llm import LLMResponse, LLMToolCall
from minevoice.agent.loop import AgentLoop
from minevoice.config import Settings
from minevoice.events import EventBus, EventType
from minevoice.paths import AppPaths
from minevoice.safety import ConfirmationCoordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.ask_user import ask_user, get_ask_coordinator
from minevoice.tools.registry import ToolRegistry, ToolResult, tool


class FakeLLM:
    """Deterministic scripted LLM backend for testing agent loops without network."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        if not self._responses:
            return LLMResponse(content="پایان.")
        resp = self._responses.pop(0)
        if resp.content and on_delta is not None:
            on_delta(resp.content)
        return resp

    def describe_image(self, image_base64_png: str, prompt: str) -> str:
        return "تصویر آزمایشی"


@tool(
    name="add_numbers",
    description_fa="جمع دو عدد",
    description_en="Add two integers.",
    risk="read",
)
def _add_numbers(a: int, b: int) -> ToolResult:
    """Add two integers and return sum."""
    return ToolResult(ok=True, output=str(a + b))


@tool(
    name="danger_op",
    description_fa="عملیات حساس آزمایشی",
    description_en="Dangerous test operation.",
    risk="danger",
)
def _danger_op(target: str) -> ToolResult:
    """Perform a mocked dangerous action."""
    return ToolResult(ok=True, output=f"executed:{target}")


def test_tool_registry_schema_and_validation() -> None:
    reg = ToolRegistry()
    reg.register_many([_add_numbers, _danger_op, ask_user])
    errors = reg.validate_all_schemas()
    assert errors == []

    bad = reg.execute("add_numbers", '{"a": "not_an_int", "b": 2}')
    assert not bad.ok
    assert "آرگومان نامعتبر" in (bad.error or "")

    missing = reg.execute("no_such_tool", "{}")
    assert not missing.ok
    assert "ناشناخته" in (missing.error or "")


def test_agent_loop_with_fake_llm_and_audit(isolated_paths: AppPaths) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    reg = ToolRegistry()
    reg.register_many([_add_numbers, _danger_op])

    fake_llm = FakeLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[LLMToolCall(id="c1", name="add_numbers", arguments='{"a": 4, "b": 7}')],
            ),
            LLMResponse(content="نتیجه ۱۱ شد."),
        ]
    )
    events: list[EventType] = []
    bus = EventBus()
    bus.subscribe(lambda ev: events.append(ev.type))

    loop = AgentLoop(
        llm=fake_llm,
        registry=reg,
        settings=Settings(),
        db=db,
        event_bus=bus,
        session_id="s1",
    )
    reply = loop.run_turn("۴ به علاوه‌ی ۷ چند می‌شه؟")
    assert reply == "نتیجه ۱۱ شد."
    assert EventType.TOOL_START in events
    assert EventType.TOOL_END in events

    audits = db.list_audit()
    assert len(audits) == 1
    assert audits[0].tool_name == "add_numbers"
    assert audits[0].output_summary == "11"
    db.close()


def test_agent_loop_handles_unknown_tool_bad_args_and_confirmation_deny(
    isolated_paths: AppPaths,
) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    reg = ToolRegistry()
    reg.register(_danger_op)

    confirm = ConfirmationCoordinator(handler=lambda _req: False)
    fake_llm = FakeLLM(
        [
            LLMResponse(tool_calls=[LLMToolCall(id="c1", name="ghost_tool", arguments="{}")]),
            LLMResponse(
                tool_calls=[LLMToolCall(id="c2", name="danger_op", arguments='{"target": "x"}')]
            ),
            LLMResponse(content="باشه، لغو شد."),
        ]
    )
    loop = AgentLoop(
        llm=fake_llm,
        registry=reg,
        settings=Settings(safety_mode="danger_only"),
        db=db,
        confirmation=confirm,
    )
    reply = loop.run_turn("کار خطرناک انجام بده")
    assert reply == "باشه، لغو شد."
    audits = db.list_audit()
    assert [a.status for a in audits] == ["rejected", "error"]
    db.close()


def test_agent_loop_cancel_and_ask_user(isolated_paths: AppPaths) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    reg = ToolRegistry()
    reg.register(ask_user)

    coord = get_ask_coordinator()
    coord.set_handler(lambda req: "گزینه‌ی اول")
    try:
        res = reg.execute("ask_user", '{"question": "کدام؟", "options": ["۱", "۲"]}')
        assert res.ok and res.output == "گزینه‌ی اول"
    finally:
        coord.set_handler(None)

    def _cancelling_tool_llm() -> FakeLLM:
        return FakeLLM(
            [
                LLMResponse(
                    tool_calls=[
                        LLMToolCall(id="c1", name="ask_user", arguments='{"question": "?"}')
                    ]
                ),
                LLMResponse(content="نباید برسد"),
            ]
        )

    loop = AgentLoop(
        llm=_cancelling_tool_llm(),
        registry=reg,
        settings=Settings(),
        db=db,
    )
    loop.cancel()
    # Cancelling before run_turn clears inside run_turn; test cancelling during execution:
    coord.set_handler(lambda _req: loop.cancel() or "لغو")
    try:
        reply = loop.run_turn("تست لغو")
        assert reply == "عملیات متوقف شد."
    finally:
        coord.set_handler(None)
    db.close()


def test_db_fts5_facts_and_compaction(isolated_paths: AppPaths) -> None:
    db = MineVoiceDB(paths=isolated_paths)
    db.add_fact("کاربر برنامه‌نویس پایتون و ساکن تهران است", tags="profile")
    hits = db.search_facts("پایتون")
    assert len(hits) == 1
    assert "پایتون" in hits[0].fact

    for i in range(20):
        db.add_message("long-s", "user", f"پیام {i}")
    compacted = db.compact_session("long-s", max_messages=15, keep_recent=5)
    assert compacted is True
    remaining = db.get_messages("long-s", limit=50)
    assert len(remaining) == 6
    db.close()
