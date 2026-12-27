"""Stage 13 tests: Multi-turn Gemini Live continuity, Vision adapter, live laptop context & tabs."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minevoice.agent.gemini_live import GeminiLiveController, GeminiVisionAdapter
from minevoice.agent.loop import AgentLoop
from minevoice.agent.prompts import build_system_prompt, format_desktop_snapshot
from minevoice.config import KeyringStore, Settings
from minevoice.events import EventBus, EventType
from minevoice.safety import ConfirmationCoordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.registry import ToolContext, ToolRegistry, ToolResult, tool
from minevoice.tools.system import (
    browser_tab_control,
    close_active_tab,
    collect_live_desktop_snapshot,
    get_desktop_context,
)


def test_gemini_live_multi_turn_does_not_disconnect_after_first_turn(tmp_path: Path) -> None:
    """Reproduce real google-genai AsyncSession.receive() stopping at every turn_complete=True."""
    reg = ToolRegistry()
    utterances: list[str] = []

    class _TurnScopedLiveSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()
            self.turn_counter = 0

        async def send_client_content(self, **kwargs: Any) -> None:
            self.turn_counter += 1
            turns_obj = kwargs.get("turns")
            user_txt = ""
            if turns_obj and getattr(turns_obj, "parts", None):
                user_txt = str(getattr(turns_obj.parts[0], "text", "") or "")

            await self._queue.put(
                SimpleNamespace(
                    tool_call=None,
                    server_content=SimpleNamespace(
                        interrupted=False,
                        input_transcription=SimpleNamespace(text=user_txt),
                        output_transcription=SimpleNamespace(
                            text=f"پاسخ نوبت {self.turn_counter}: {user_txt}"
                        ),
                        model_turn=None,
                        turn_complete=True,
                        generation_complete=True,
                    ),
                )
            )

        async def receive(self) -> Any:
            # Mirror google.genai.live.AsyncSession.receive(): exit generator on turn_complete!
            while True:
                msg = await self._queue.get()
                yield msg
                sc = getattr(msg, "server_content", None)
                if sc is not None and getattr(sc, "turn_complete", False):
                    break

    class _ConnectCM:
        def __init__(self, session: _TurnScopedLiveSession) -> None:
            self._session = session

        async def __aenter__(self) -> _TurnScopedLiveSession:
            return self._session

        async def __aexit__(self, *_args: Any) -> None:
            return None

    fake_session = _TurnScopedLiveSession()
    connect_calls = 0

    def _connect(**_kw: Any) -> _ConnectCM:
        nonlocal connect_calls
        connect_calls += 1
        return _ConnectCM(fake_session)

    fake_client = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect)))

    kr = KeyringStore(service_name="MineVoiceTestMultiTurnLive")
    kr.set_api_key("gemini_live", "AIzaFakeLiveMultiTurnKey")
    db = MineVoiceDB(tmp_path / "minevoice.db")
    bus = EventBus()
    responses: list[str] = []
    bus.subscribe(
        lambda ev: (
            responses.append(str(ev.data.get("text", "")))
            if ev.type == EventType.AGENT_RESPONSE
            else None
        )
    )

    ctrl = GeminiLiveController(
        registry=reg,
        settings=Settings(provider="gemini_live", model_name="gemini-4-live"),
        keyring_store=kr,
        db=db,
        event_bus=bus,
        client_factory=lambda _key: fake_client,  # type: ignore[arg-type]
        on_voice_utterance=lambda u: utterances.append(u) or False,
    )
    try:
        ctrl.send_text("اول وضعیت باتری را بگو")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(responses) < 1:
            time.sleep(0.05)
        assert len(responses) == 1
        assert "نوبت 1" in responses[0]
        assert ctrl.is_connected is True

        # Second consecutive command on the SAME persistent WebSocket without clicking reconnect!
        ctrl.send_text("حالا تب فعلی را ببند")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(responses) < 2:
            time.sleep(0.05)
        assert len(responses) == 2
        assert "نوبت 2" in responses[1]
        assert connect_calls == 1
        assert len(utterances) >= 2
    finally:
        ctrl.stop_all()
        db.close()


def test_gemini_live_provides_vision_llm_context_and_non_image_tool_data(tmp_path: Path) -> None:
    """Ensure Live tool calls receive a working Vision adapter in ctx.llm and structured data."""
    reg = ToolRegistry()

    @tool(
        name="inspect_mock_screen",
        description_fa="بررسی تصویر صفحه در تست",
        description_en="Check screen adapter",
        risk="read",
    )
    def inspect_mock_screen(ctx: ToolContext | None = None) -> ToolResult:
        assert ctx is not None and ctx.llm is not None
        desc = ctx.llm.describe_image("AAAA", "چه می‌بینی؟")
        return ToolResult(
            ok=True,
            output=desc,
            data={"url": "https://code.visualstudio.com", "image_base64": "XYZ"},
        )

    reg.register(inspect_mock_screen)
    sent_tool_responses: list[Any] = []

    class _FakeSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()

        async def send_client_content(self, **_kw: Any) -> None:
            await self._queue.put(
                SimpleNamespace(
                    server_content=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(id="vis_1", name="inspect_mock_screen", args={})
                        ]
                    ),
                )
            )

        async def send_tool_response(self, *, function_responses: list[Any]) -> None:
            sent_tool_responses.extend(function_responses)
            await self._queue.put(
                SimpleNamespace(
                    tool_call=None,
                    server_content=SimpleNamespace(
                        interrupted=False,
                        input_transcription=None,
                        output_transcription=SimpleNamespace(text="صفحه بررسی شد."),
                        model_turn=None,
                        turn_complete=True,
                        generation_complete=True,
                    ),
                )
            )

        async def receive(self) -> Any:
            while True:
                msg = await self._queue.get()
                yield msg
                sc = getattr(msg, "server_content", None)
                if sc is not None and getattr(sc, "turn_complete", False):
                    break

    class _ConnectCM:
        def __init__(self, session: _FakeSession) -> None:
            self._session = session

        async def __aenter__(self) -> _FakeSession:
            return self._session

        async def __aexit__(self, *_args: Any) -> None:
            return None

    fake_session = _FakeSession()
    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=lambda **_kw: SimpleNamespace(text="پنجره‌ی دانلود وی‌اس‌کد دیده می‌شود.")
        ),
        aio=SimpleNamespace(live=SimpleNamespace(connect=lambda **_kw: _ConnectCM(fake_session))),
    )

    kr = KeyringStore(service_name="MineVoiceTestLiveVision")
    kr.set_api_key("gemini_live", "AIzaFakeVisionKey")
    db = MineVoiceDB(tmp_path / "minevoice.db")
    bus = EventBus()
    ctrl = GeminiLiveController(
        registry=reg,
        settings=Settings(provider="gemini_live", model_name="gemini-4-live"),
        keyring_store=kr,
        db=db,
        event_bus=bus,
        confirmation=ConfirmationCoordinator(handler=lambda _r: True),
        client_factory=lambda _key: fake_client,  # type: ignore[arg-type]
    )
    try:
        adapter = GeminiVisionAdapter(
            settings=Settings(provider="gemini_live", model_name="gemini-4-live"),
            keyring_store=kr,
            client_factory=lambda _k: fake_client,  # type: ignore[arg-type]
        )
        assert "وی‌اس‌کد" in adapter.describe_image("AAAA", "توضیح بده")

        ctrl.send_text("روی صفحه چیه")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not sent_tool_responses:
            time.sleep(0.05)

        assert len(sent_tool_responses) == 1
        resp_payload = sent_tool_responses[0].response
        assert "وی‌اس‌کد" in resp_payload["result"]
        assert resp_payload["data"]["url"] == "https://code.visualstudio.com"
        assert "image_base64" not in resp_payload["data"]
    finally:
        ctrl.stop_all()
        db.close()


def test_desktop_context_prompt_injection_and_tab_control_tools(monkeypatch: Any) -> None:
    """Verify catalog tools, live desktop snapshot, prompt guidance, and tab close controls."""
    reg = build_default_registry()
    assert reg.get("get_desktop_context") is not None
    assert reg.get("browser_tab_control") is not None
    assert reg.get("close_active_tab") is not None

    snap = collect_live_desktop_snapshot()
    assert "active_window" in snap and "system" in snap

    res_ctx = get_desktop_context()
    assert res_ctx.ok is True
    assert "وضعیت سیستم" in res_ctx.output or "پنجره‌ی فعال" in res_ctx.output

    prompt = build_system_prompt(
        desktop_context={
            "active_window": {"title": "GitHub — Google Chrome", "process": "chrome.exe"},
            "managed_browser": {
                "title": "Download VS Code",
                "url": "https://code.visualstudio.com",
            },
            "open_windows": [{"title": "Notepad", "process": "notepad.exe"}],
            "system": "CPU 12% | RAM 45% | باتری 88% (برق)",
        }
    )
    assert "GitHub — Google Chrome" in prompt
    assert "https://code.visualstudio.com" in prompt
    assert "get_desktop_context" in prompt
    assert "close_active_tab" in prompt
    assert format_desktop_snapshot(None) == ""

    # Managed browser close_active_tab path (works cleanly even when a non-browser
    # window like WindowsTerminal.exe is focused on Windows CI)
    fake_mgr = SimpleNamespace(
        peek_active_page_info=lambda: {"title": "VS Code", "url": "https://code.visualstudio.com"},
        close_active_tab=lambda: {
            "closed": "VS Code",
            "remaining_url": "about:blank",
            "remaining_title": "",
        },
    )
    monkeypatch.setattr("minevoice.tools.browser.get_browser_manager", lambda: fake_mgr)
    monkeypatch.setattr(
        "minevoice.tools.system._describe_hwnd",
        lambda _hwnd: {
            "hwnd": 123,
            "title": "C:\\ProgramData\\GitHub\\HostedComputeAgent",
            "process": "WindowsTerminal.exe",
        },
    )
    tab_res = close_active_tab()
    assert tab_res.ok is True
    assert "VS Code" in tab_res.output

    invalid_res = browser_tab_control(action="invalid_op")
    assert invalid_res.ok is False

    # Verify AgentLoop supports long multi-step workflows (default max_turns >= 20)
    assert (
        AgentLoop(
            llm=SimpleNamespace(), registry=reg, settings=Settings(), db=SimpleNamespace()
        ).max_turns
        >= 20
    )
