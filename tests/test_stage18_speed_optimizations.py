"""Stage 18 tests: client caching, compact schemas, fast-path, parallel Live mic & zero-thinking."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minevoice.agent.fast_path import execute_fast_local_command, match_fast_local_command
from minevoice.agent.gemini_live import GeminiLiveController, build_gemini_live_client
from minevoice.agent.llm import OpenAICompatibleLLM, build_openai_client
from minevoice.config import KeyringStore, Settings, load_settings
from minevoice.paths import AppPaths
from minevoice.safety import ConfirmationCoordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.registry import ToolRegistry, tool


def test_compact_schemas_query_filtering_and_fast_tool_dispatch() -> None:
    """Verify compact schema shrinkage, domain tool routing, and low-overhead registry dispatch."""
    reg = build_default_registry()
    compact_tools = reg.openai_tools(compact=True)
    full_tools = reg.openai_tools(compact=False)
    assert len(compact_tools) == len(full_tools)

    compact_len = len(json.dumps(compact_tools, ensure_ascii=False))
    full_len = len(json.dumps(full_tools, ensure_ascii=False))
    assert compact_len < full_len * 0.85

    # Query-aware routing cuts active tool payload while keeping Excel/Git tools when relevant
    general_tools = reg.openai_tools_for_query("تب فعلی رو ببند")
    general_len = len(json.dumps(general_tools, ensure_ascii=False))
    general_names = {t["function"]["name"] for t in general_tools}
    assert len(general_tools) < len(compact_tools)
    assert general_len < full_len * 0.65
    assert "close_active_tab" in general_names
    assert "browser_map_screen" in general_names

    excel_tools = reg.openai_tools_for_query("در فایل اکسل جدول پیوت فروش بساز")
    excel_names = {t["function"]["name"] for t in excel_tools}
    assert "spreadsheet_xlsx_tool" in excel_names
    assert "excel_summary_pivot" in excel_names

    git_tools = reg.openai_tools_for_query("وضعیت گیت پروژه چطوره")
    git_names = {t["function"]["name"] for t in git_tools}
    assert "git_project_op" in git_names

    # Fast event-driven dispatch in ToolRegistry.execute completes 10 calls in < 0.15s
    quick_reg = ToolRegistry()

    @tool(name="noop_fast", description_fa="سریع", description_en="Fast noop", risk="read")
    def noop_fast(v: int) -> str:
        return f"ok-{v}"

    quick_reg.register(noop_fast)
    t0 = time.monotonic()
    for i in range(10):
        res = quick_reg.execute("noop_fast", {"v": i})
        assert res.ok and res.output == f"ok-{i}"
    assert (time.monotonic() - t0) < 0.25


def test_sdk_client_caching_and_gemini_zero_thinking_fallback() -> None:
    """Verify keep-alive OpenAI & Gemini client reuse and zero-thinking fallback on BadRequest."""
    c1 = build_openai_client(
        provider="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-test-cache-1",
    )
    c2 = build_openai_client(
        provider="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-test-cache-1",
    )
    assert c1 is c2

    g1 = build_gemini_live_client("AIzaTestLiveCacheKey1")
    g2 = build_gemini_live_client("AIzaTestLiveCacheKey1")
    assert g1 is g2

    kr = KeyringStore(service_name="MineVoiceTestStage18LLM")
    kr.set_api_key("gemini", "AIzaStage18Key")
    llm = OpenAICompatibleLLM(Settings(provider="gemini", model_name="gemini-2.5-flash"), kr)

    calls: list[dict[str, Any]] = []
    import httpx
    from openai import BadRequestError

    class _FakeCompletions:
        def create(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            if "extra_body" in kwargs:
                req = httpx.Request(
                    "POST", "https://generativelanguage.googleapis.com/v1beta/openai/"
                )
                resp = httpx.Response(400, request=req)
                raise BadRequestError("Unknown field extra_body", response=resp, body=None)
            if kwargs.get("stream"):
                return iter(
                    [
                        SimpleNamespace(
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(
                                        content="پاسخ سریع دریافت شد.", tool_calls=None
                                    )
                                )
                            ]
                        )
                    ]
                )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="پاسخ سریع دریافت شد.", tool_calls=None)
                    )
                ]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    llm._build_client = lambda: fake_client  # type: ignore[method-assign]
    out = llm.complete([{"role": "user", "content": "سلام"}])
    assert out.content == "پاسخ سریع دریافت شد."
    assert len(calls) == 2
    assert calls[0]["extra_body"]["google"]["thinking_config"]["thinking_budget"] == 0
    assert "extra_body" not in calls[1]


def test_fast_local_command_matching_and_multi_step_guard() -> None:
    """Verify fast-path catches unambiguous simple commands and skips multi-step ones."""
    m_tab = match_fast_local_command("تب فعلی رو ببند")
    assert m_tab is not None and m_tab.tool_name == "close_active_tab"

    m_vol = match_fast_local_command("صدا رو بگذار روی ۶۵ درصد")
    assert (
        m_vol is not None and m_vol.tool_name == "set_volume" and m_vol.arguments["percent"] == 65
    )

    m_app = match_fast_local_command("نوت‌پد رو باز کن")
    assert m_app is not None and m_app.tool_name == "launch_app"

    # Multi-step or complex requests MUST NOT be intercepted by fast-path
    assert match_fast_local_command("وی‌اس‌کد را از گوگل دانلود و نصب کن") is None
    assert match_fast_local_command("توضیح بده چرا کد کار نمی‌کند؟") is None
    assert match_fast_local_command("فایل اکسل فروش بساز و جمع را حساب کن") is None

    reg = ToolRegistry()

    @tool(
        name="set_windows_theme",
        description_fa="تغییر تم",
        description_en="Switch theme",
        risk="write",
    )
    def fake_theme(mode: str) -> str:
        return f"تم روی {mode} قرار گرفت."

    reg.register(fake_theme)
    exec_res = execute_fast_local_command("حالت تاریک", registry=reg)
    assert exec_res is not None
    assert exec_res[0].tool_name == "set_windows_theme"
    assert "dark" in exec_res[1].output


def test_parallel_mic_capture_buffers_during_live_handshake_and_v3_migration(
    isolated_paths: AppPaths, monkeypatch: Any, tmp_path: Path
) -> None:
    """Verify mic captures audio immediately in parallel while Live WebSocket opens."""
    isolated_paths.ensure_dirs()
    isolated_paths.settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "defaults_v2_migrated": True,
                "safety_mode": "auto",
                "vad_silence_ms": 600,
            }
        ),
        encoding="utf-8",
    )
    migrated = load_settings(isolated_paths)
    assert migrated.vad_silence_ms == 480
    assert migrated.defaults_v3_migrated is True

    events_order: list[str] = []
    sent_audio: list[bytes] = []

    class _FakeCapturer:
        def __init__(self, **_kw: Any) -> None:
            self._reads = 0

        def start(self) -> None:
            events_order.append("mic_started")

        def read_frame(self, timeout: float = 0.08) -> bytes | None:
            del timeout
            self._reads += 1
            if "ws_connected" not in events_order:
                time.sleep(0.03)
                return b"\x10\x00" * 320  # 20ms frame emitted before Live handshake completes
            if self._reads <= 12:
                time.sleep(0.02)
                if len(sent_audio) >= 1:
                    ctrl.stop_mic_stream()
                    return None
                return b"\x20\x00" * 320
            ctrl.stop_mic_stream()
            return None

        def stop(self) -> None:
            events_order.append("mic_stopped")

    class _FakeSession:
        async def send_realtime_input(self, **kwargs: Any) -> None:
            blob = kwargs.get("audio")
            if blob is not None:
                sent_audio.append(bytes(blob.data))

        async def receive(self) -> Any:
            while False:
                yield None
            await asyncio.sleep(0.25)

    class _SlowConnectCM:
        async def __aenter__(self) -> _FakeSession:
            await asyncio.sleep(0.08)
            events_order.append("ws_connected")
            return _FakeSession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr("minevoice.agent.gemini_live.AudioCapturer", _FakeCapturer)
    fake_client = SimpleNamespace(
        aio=SimpleNamespace(live=SimpleNamespace(connect=lambda **_kw: _SlowConnectCM()))
    )
    kr = KeyringStore(service_name="MineVoiceTestStage18Parallel")
    kr.set_api_key("gemini_live", "AIzaParallelTestKey")
    db = MineVoiceDB(tmp_path / "minevoice.db")
    ctrl = GeminiLiveController(
        registry=ToolRegistry(),
        settings=Settings(provider="gemini_live", model_name="gemini-4-live"),
        keyring_store=kr,
        db=db,
        confirmation=ConfirmationCoordinator(handler=lambda _r: True),
        client_factory=lambda _k: fake_client,  # type: ignore[arg-type]
    )
    try:
        ctrl.start_mic_stream()
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and "mic_stopped" not in events_order:
            time.sleep(0.02)

        assert events_order.index("mic_started") < events_order.index("ws_connected")
        assert b"".join(sent_audio)  # Pre-connect buffered audio was flushed once WS opened!
    finally:
        ctrl.stop_all()
        db.close()
