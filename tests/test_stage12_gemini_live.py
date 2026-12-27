"""Stage 12 tests: Gemini Live native audio mode, v1beta client, schemas, safety & tools."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from google.genai import types

from minevoice.agent.gemini_live import (
    GeminiLiveController,
    build_gemini_function_declarations,
    build_gemini_live_client,
    list_gemini_live_models,
    resolve_gemini_api_key,
)
from minevoice.agent.llm import (
    test_connection_and_list_models as _probe_connection_and_list_models,
)
from minevoice.config import KeyringStore, Settings
from minevoice.events import EventBus, EventType
from minevoice.safety import ConfirmationCoordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.registry import ToolRegistry, tool


def test_settings_live_audio_mode_detection() -> None:
    assert Settings(provider="gemini_live", model_name="gemini-4-live").is_live_audio_mode() is True
    assert Settings(provider="gemini", model_name="gemini-4-live").is_live_audio_mode() is True
    assert (
        Settings(
            provider="gemini",
            model_name="gemini-2.5-flash-native-audio-preview-12-2025",
        ).is_live_audio_mode()
        is True
    )
    assert Settings(provider="gemini", model_name="gemini-2.5-flash").is_live_audio_mode() is False
    assert Settings(provider="openai", model_name="gpt-4o-mini").is_live_audio_mode() is False


def test_resolve_gemini_api_key_cross_slot_fallback() -> None:
    kr = KeyringStore(service_name="MineVoiceTestLiveKeyFallback")
    kr.set_api_key("gemini", "AIzaCrossSlotKey123")
    assert resolve_gemini_api_key(kr, "gemini_live") == "AIzaCrossSlotKey123"
    kr.set_api_key("gemini_live", "AIzaLiveSpecific456")
    assert resolve_gemini_api_key(kr, "gemini_live") == "AIzaLiveSpecific456"


def test_build_gemini_function_declarations_covers_full_catalog() -> None:
    registry = build_default_registry()
    declarations = build_gemini_function_declarations(registry)
    assert len(declarations) == len(registry.list_tools())
    assert len(declarations) >= 60
    for decl in declarations:
        assert isinstance(decl, types.FunctionDeclaration)
        assert decl.name
        assert decl.description
        if decl.parameters is not None:
            assert decl.parameters.type == types.Type.OBJECT


def test_gemini_live_client_uses_v1beta_and_model_listing(monkeypatch: Any) -> None:
    client = build_gemini_live_client("AIzaFakeKeyForV1BetaCheck123")
    assert client is not None

    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [
                SimpleNamespace(name="models/gemini-2.5-flash"),
                SimpleNamespace(name="models/gemini-2.5-flash-native-audio-preview-12-2025"),
                SimpleNamespace(name="models/gemini-4-live"),
            ]
        )
    )
    monkeypatch.setattr(
        "minevoice.agent.gemini_live.build_gemini_live_client",
        lambda _key: fake_client,
    )
    live_models = list_gemini_live_models("AIzaFake")
    assert "gemini-4-live" in live_models
    assert "gemini-2.5-flash-native-audio-preview-12-2025" in live_models
    assert "gemini-2.5-flash" not in live_models

    ok, ui_models, msg = _probe_connection_and_list_models(
        provider="gemini_live",
        base_url="https://generativelanguage.googleapis.com",
        api_key="AIzaFake",
    )
    assert ok is True
    assert "gemini-4-live" in ui_models
    assert "Gemini Live" in msg


def test_gemini_live_controller_audio_tools_and_safety(tmp_path: Path) -> None:
    reg = ToolRegistry()

    @tool(
        name="echo_status",
        description_fa="وضعیت نمونه را برمی‌گرداند",
        description_en="Return test status string",
        risk="read",
    )
    def echo_status(label: str) -> str:
        return f"وضعیت {label}: عالی"

    @tool(
        name="danger_wipe",
        description_fa="عملیات خطرناک آزمایشی",
        description_en="Dangerous action requiring confirmation",
        risk="danger",
    )
    def danger_wipe(target: str) -> str:
        return f"wiped {target}"

    reg.register(echo_status)
    reg.register(danger_wipe)

    sent_tool_responses: list[Any] = []
    sent_client_contents: list[Any] = []
    received_audio_chunks: list[bytes] = []

    class _FakeAsyncLiveSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()
            self._tool_round_done = False

        async def send_client_content(self, **kwargs: Any) -> None:
            sent_client_contents.append(kwargs)
            await self._queue.put(
                SimpleNamespace(
                    server_content=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="tc_1",
                                name="echo_status",
                                args={"label": "شبکه"},
                            ),
                            SimpleNamespace(
                                id="tc_2",
                                name="danger_wipe",
                                args={"target": "format c: /q"},
                            ),
                            SimpleNamespace(
                                id="tc_3",
                                name="danger_wipe",
                                args={"target": "cache"},
                            ),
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
                        output_transcription=SimpleNamespace(text="بررسی انجام شد."),
                        model_turn=SimpleNamespace(
                            parts=[
                                SimpleNamespace(
                                    thought=False,
                                    inline_data=SimpleNamespace(data=b"\x01\x02\x03\x04" * 20),
                                    text=None,
                                )
                            ]
                        ),
                        turn_complete=True,
                        generation_complete=True,
                    ),
                )
            )

        async def send_realtime_input(self, **_kwargs: Any) -> None:
            return None

        async def receive(self) -> Any:
            while True:
                msg = await self._queue.get()
                yield msg

    class _FakeConnectCM:
        def __init__(self, session: _FakeAsyncLiveSession) -> None:
            self._session = session

        async def __aenter__(self) -> _FakeAsyncLiveSession:
            return self._session

        async def __aexit__(self, *_args: Any) -> None:
            return None

    fake_session = _FakeAsyncLiveSession()
    fake_client = SimpleNamespace(
        aio=SimpleNamespace(
            live=SimpleNamespace(connect=lambda **_kw: _FakeConnectCM(fake_session))
        )
    )

    kr = KeyringStore(service_name="MineVoiceTestLiveSession")
    kr.set_api_key("gemini_live", "AIzaTestLiveKey12345")
    db = MineVoiceDB(tmp_path / "minevoice.db")
    bus = EventBus()
    events: list[tuple[EventType, dict[str, Any]]] = []
    bus.subscribe(lambda ev: events.append((ev.type, ev.data)))

    confirm = ConfirmationCoordinator(handler=lambda _req: False)
    ctrl = GeminiLiveController(
        registry=reg,
        settings=Settings(
            provider="gemini_live", model_name="gemini-4-live", safety_mode="danger_only"
        ),
        keyring_store=kr,
        db=db,
        event_bus=bus,
        confirmation=confirm,
        client_factory=lambda _key: fake_client,  # type: ignore[arg-type]
        on_audio_chunk=received_audio_chunks.append,
    )

    try:
        ctrl.send_text("سلام شبکه را چک کن")
        import time

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if any(ev_type == EventType.AGENT_RESPONSE for ev_type, _ in events):
                break
            time.sleep(0.05)

        assert len(sent_client_contents) == 1
        assert len(sent_tool_responses) == 3
        assert "عالی" in str(sent_tool_responses[0].response)
        assert "error" in sent_tool_responses[1].response  # blacklisted 'format c:' blocked
        assert "تأیید" in str(sent_tool_responses[2].response)  # confirmation denied
        assert len(received_audio_chunks) >= 1
        assert any(
            ev_type == EventType.AGENT_RESPONSE and "بررسی انجام شد" in str(data.get("text"))
            for ev_type, data in events
        )
        audit = db.list_audit(limit=10)
        statuses = {row.status for row in audit}
        assert "ok" in statuses
        assert "blocked" in statuses
        assert "rejected" in statuses
    finally:
        ctrl.stop_all()
        db.close()
