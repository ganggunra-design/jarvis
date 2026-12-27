"""Stage 11 hardening tests: full catalog schemas, crash resilience, idle unload, and LLM backoff."""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from openai import APIConnectionError

from minevoice.agent.llm import LLMResponse, OpenAICompatibleLLM
from minevoice.agent.loop import AgentLoop
from minevoice.app import install_global_excepthook
from minevoice.audio.stt import FasterWhisperSTT
from minevoice.config import KeyringStore, Settings
from minevoice.events import EventBus, EventType
from minevoice.logging_setup import register_secret_for_redaction, setup_logging
from minevoice.paths import AppPaths
from minevoice.store.db import MineVoiceDB
from minevoice.tools.catalog import build_default_registry


class _FailingLLM:
    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Any = None,
    ) -> LLMResponse:
        raise RuntimeError("سرویس‌دهنده موقتاً در دسترس نیست")

    def describe_image(self, image_base64_png: str, prompt: str) -> str:
        return ""


def test_full_catalog_has_valid_schemas_and_bilingual_descriptions() -> None:
    """Every tool in build_default_registry has valid OpenAI JSON schema and Persian+English docs."""
    registry = build_default_registry()
    assert len(registry.list_tools()) >= 60
    assert registry.validate_all_schemas() == []
    for spec in registry.list_tools():
        assert spec.description_fa.strip()
        assert spec.description_en.strip()
        assert spec.risk in {"read", "write", "danger"}


def test_agent_loop_handles_llm_exception_without_crashing(tmp_path: Path) -> None:
    """AgentLoop catches LLM errors cleanly, emits ERROR, and returns state to idle."""
    db = MineVoiceDB(tmp_path / "minevoice.db")
    bus = EventBus()
    seen: list[tuple[EventType, dict[str, Any]]] = []
    bus.subscribe(lambda ev: seen.append((ev.type, ev.data)))

    loop = AgentLoop(
        llm=_FailingLLM(),
        registry=build_default_registry(),
        settings=Settings(safety_mode="danger_only"),
        db=db,
        event_bus=bus,
    )
    reply = loop.run_turn("سلام وضعیت سیستم چطوره")
    assert "خطا" in reply
    assert any(ev_type == EventType.ERROR for ev_type, _ in seen)
    states = [data["state"] for ev_type, data in seen if ev_type == EventType.STATE_CHANGED]
    assert states[-1] == "idle"
    db.close()


def test_global_excepthook_logs_redacted_fatal_errors(tmp_path: Path, capsys: Any) -> None:
    """Global excepthook records fatal tracebacks to log file with secrets redacted."""
    original_hook = sys.excepthook
    try:
        paths = AppPaths(data_dir=tmp_path, assets_dir=tmp_path / "assets")
        log_file = setup_logging(debug=False, paths=paths)
        secret_val = "sk-test-secret-key-9876543210"
        register_secret_for_redaction(secret_val)
        install_global_excepthook(log_file)

        try:
            raise RuntimeError(f"boom with {secret_val}")
        except RuntimeError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)

        for handler in logging.getLogger("minevoice").handlers:
            handler.flush()

        captured = capsys.readouterr()
        assert str(log_file) in captured.err
        log_text = log_file.read_text(encoding="utf-8")
        assert "Unhandled fatal exception" in log_text
        assert secret_val not in log_text
        assert "[REDACTED]" in log_text
    finally:
        sys.excepthook = original_hook


def test_stt_idle_unload_releases_model(tmp_path: Path) -> None:
    """FasterWhisperSTT releases model when idle longer than idle_unload_seconds."""
    stt = FasterWhisperSTT(
        model_size="small",
        paths=AppPaths(data_dir=tmp_path, assets_dir=tmp_path / "assets"),
        idle_unload_seconds=1,
    )
    stt._model = object()
    stt._last_used = time.monotonic() - 5.0
    assert stt.is_loaded() is True
    assert stt.unload_if_idle() is True
    assert stt.is_loaded() is False
    assert stt.unload_if_idle() is False


def test_llm_backoff_retries_transient_connection_errors(monkeypatch: Any) -> None:
    """OpenAICompatibleLLM._with_backoff retries APIConnectionError and succeeds on recovery."""
    monkeypatch.setattr("time.sleep", lambda _sec: None)
    llm = OpenAICompatibleLLM(Settings(), KeyringStore(), max_retries=3)
    attempts = 0
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")

    def _flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise APIConnectionError(request=req)
        return "ok"

    assert llm._with_backoff(_flaky) == "ok"
    assert attempts == 3


def test_smoke_ps1_present_and_non_interactive() -> None:
    """scripts/smoke.ps1 exists and performs non-interactive CLI & schema verification."""
    repo_root = Path(__file__).resolve().parents[1]
    smoke = (repo_root / "scripts" / "smoke.ps1").read_text(encoding="utf-8")
    assert "--version" in smoke
    assert "--no-ui" in smoke
    assert "validate_all_schemas" in smoke


def test_tool_schemas_strip_titles_and_anyof_null_for_gemini_compat() -> None:
    """Tool JSON schemas strip title/$defs and flatten nullable anyOf branches cleanly."""
    import json

    registry = build_default_registry()
    for schema in registry.openai_tools():
        dumped = json.dumps(schema)
        assert '"$defs"' not in dumped
        assert '"anyOf"' not in dumped


def test_gemini_prefers_non_streaming_for_tools_and_lists_clean_models(monkeypatch: Any) -> None:
    """Gemini OpenAI-compat endpoint avoids streaming tool drops and strips models/ prefix."""
    from types import SimpleNamespace

    from minevoice.agent.llm import test_connection_and_list_models

    llm = OpenAICompatibleLLM(
        Settings(
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            model_name="gemini-2.5-flash",
        ),
        KeyringStore(),
    )
    assert llm._prefer_non_streaming([{"type": "function"}]) is True
    assert llm._prefer_non_streaming(None) is False

    class _FakeModelsClient:
        class models:
            @staticmethod
            def list() -> Any:
                return SimpleNamespace(
                    data=[
                        SimpleNamespace(id="models/gemini-2.5-flash"),
                        SimpleNamespace(id="models/gemini-2.5-pro"),
                    ]
                )

    monkeypatch.setattr(
        "minevoice.agent.llm.build_openai_client",
        lambda **_kw: _FakeModelsClient(),
    )
    ok, models, _msg = test_connection_and_list_models(
        provider="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key="AIzaFakeKeyForTest1234567890",
    )
    assert ok is True
    assert models == ["gemini-2.5-flash", "gemini-2.5-pro"]
