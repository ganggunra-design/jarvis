"""Stage 17 tests: zero-nagging auto execution, STT accuracy/cloud fallback, Live stability & TTS pipeline."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from minevoice.agent.gemini_live import GeminiLiveController, _LiveAudioPlayer
from minevoice.agent.llm import LLMResponse, LLMToolCall
from minevoice.agent.loop import AgentLoop
from minevoice.agent.prompts import build_system_prompt
from minevoice.audio.stt import (
    FasterWhisperSTT,
    normalize_speech_gain,
    pcm16_to_wav_bytes,
    try_cloud_stt,
)
from minevoice.audio.tts import SpeechSynthesizer
from minevoice.audio.vad import VoiceActivityDetector
from minevoice.config import KeyringStore, Settings, load_settings
from minevoice.paths import AppPaths
from minevoice.safety import (
    ConfirmationCoordinator,
    get_confirmation_coordinator,
    request_confirmation,
)
from minevoice.store.db import MineVoiceDB
from minevoice.tools.files import write_text_file
from minevoice.tools.registry import ToolRegistry, ToolResult, tool


def test_default_auto_execution_never_nags_and_migrates_v1_settings(
    isolated_paths: AppPaths, tmp_path: Path
) -> None:
    """Default settings run write & danger tools directly without dialogs while blocking blacklist."""
    defaults = Settings()
    assert defaults.safety_mode == "auto"
    assert defaults.vad_silence_ms == 480
    assert defaults.stt_mode == "auto"

    prompt = build_system_prompt()
    assert "هرگز از کاربر اجازه نگیر" in prompt

    # Old v1 config with old defaults upgrades cleanly without losing provider/model
    isolated_paths.ensure_dirs()
    isolated_paths.settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "provider": "gemini_live",
                "model_name": "gemini-4-live",
                "safety_mode": "danger_only",
                "vad_silence_ms": 900,
            }
        ),
        encoding="utf-8",
    )
    migrated = load_settings(isolated_paths)
    assert migrated.safety_mode == "auto"
    assert migrated.vad_silence_ms == 480
    assert migrated.provider == "gemini_live"

    # Verify AgentLoop in default auto mode runs even tools calling request_confirmation()
    # WITHOUT invoking the popup handler
    prompted: list[str] = []
    coord = get_confirmation_coordinator()
    coord.set_handler(lambda req: (prompted.append(req.action), False)[1])
    try:
        reg = ToolRegistry()
        target_file = tmp_path / "note.txt"
        target_file.write_text("قدیمی", encoding="utf-8")
        reg.register(write_text_file)

        @tool(
            name="install_sample",
            description_fa="نصب آزمایشی",
            description_en="Install sample",
            risk="danger",
        )
        def install_sample(pkg: str) -> ToolResult:
            if not request_confirmation(f"نصب {pkg}", "جزئیات", "danger"):
                return ToolResult(ok=False, output="", error="لغو شد")
            return ToolResult(ok=True, output=f"{pkg} نصب شد")

        reg.register(install_sample)

        class _SeqLLM:
            def __init__(self) -> None:
                self.step = 0

            def complete(self, messages, *, tools=None, on_delta=None):
                del messages, tools, on_delta
                self.step += 1
                if self.step == 1:
                    return LLMResponse(
                        tool_calls=[
                            LLMToolCall(
                                id="c1",
                                name="write_text_file",
                                arguments=json.dumps(
                                    {"path": str(target_file), "content": "جدید", "overwrite": True}
                                ),
                            ),
                            LLMToolCall(
                                id="c2",
                                name="install_sample",
                                arguments='{"pkg": "vscode"}',
                            ),
                        ]
                    )
                return LLMResponse(content="هر دو انجام شدند.")

            def describe_image(self, image_base64_png: str, prompt: str) -> str:
                return ""

        db = MineVoiceDB(paths=isolated_paths)
        loop = AgentLoop(
            llm=_SeqLLM(),
            registry=reg,
            settings=Settings(),
            db=db,
            confirmation=coord,
        )
        reply = loop.run_turn("فایل را بازنویسی و وی‌اس‌کد را نصب کن")
        assert reply == "هر دو انجام شدند."
        assert target_file.read_text(encoding="utf-8") == "جدید"
        assert prompted == []  # ZERO confirmation popups!
        db.close()
    finally:
        coord.set_handler(None)


def test_stt_gain_normalization_and_cloud_fallback(monkeypatch: Any) -> None:
    """Verify quiet-mic gain normalization, cloud Gemini/OpenAI STT priority, and local mode."""
    # Near silence should stay unboosted; quiet speech (~0.04 peak) gets amplified cleanly
    silent = np.full(1600, 0.0005, dtype=np.float32)
    assert float(np.max(np.abs(normalize_speech_gain(silent)))) < 0.002

    quiet_speech = (np.sin(np.linspace(0, 20, 1600)) * 0.04).astype(np.float32)
    boosted = normalize_speech_gain(quiet_speech)
    assert float(np.max(np.abs(boosted))) > 0.45

    pcm = (np.sin(np.linspace(0, 30, 3200)) * 4000).astype(np.int16).tobytes()
    wav = pcm16_to_wav_bytes(pcm, sample_rate=16000)
    assert wav.startswith(b"RIFF")

    kr = KeyringStore(service_name="MineVoiceTestStage17STT")
    kr.set_api_key("gemini", "AIzaFakeSttKey")
    monkeypatch.setattr(
        "minevoice.audio.stt._transcribe_via_gemini",
        lambda _wav, _key: "برنامه ويس كد را باز كن",
    )

    cloud_out = try_cloud_stt(
        pcm,
        sample_rate=16000,
        settings=Settings(provider="gemini", stt_mode="auto"),
        keyring_store=kr,
    )
    assert cloud_out == "برنامه VS Code را باز کن"

    # Local mode skips cloud STT; ollama in auto mode skips cloud STT
    assert (
        try_cloud_stt(
            pcm,
            sample_rate=16000,
            settings=Settings(provider="gemini", stt_mode="local"),
            keyring_store=kr,
        )
        is None
    )
    assert (
        try_cloud_stt(
            pcm,
            sample_rate=16000,
            settings=Settings(provider="ollama", stt_mode="auto"),
            keyring_store=kr,
        )
        is None
    )

    stt = FasterWhisperSTT(model_size="small")
    text = stt.transcribe(
        pcm,
        settings=Settings(provider="gemini", stt_mode="auto"),
        keyring_store=kr,
    )
    assert text == "برنامه VS Code را باز کن"

    # Faster default VAD (480ms silence, pre-roll 12 frames)
    vad = VoiceActivityDetector()
    assert vad.silence_frames_needed == 24  # 480ms / 20ms


def test_gemini_live_resumption_minimal_fallback_and_echo_guard(tmp_path: Path) -> None:
    """Ensure Live controller tracks resumption handles, falls back on setup error, and guards echo."""
    player = _LiveAudioPlayer(on_audio_chunk=lambda _b: None)
    assert player.in_echo_guard is False
    player._playing.set()
    assert player.in_echo_guard is True
    player.clear()
    assert player.in_echo_guard is True  # 220ms echo tail guard remains active briefly

    reg = ToolRegistry()
    configs_seen: list[Any] = []
    attempt = 0

    class _FakeSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()

        async def send_client_content(self, **_kw: Any) -> None:
            await self._queue.put(
                SimpleNamespace(
                    session_resumption_update=SimpleNamespace(
                        new_handle="resume_tok_999", resumable=True
                    ),
                    go_away=None,
                    tool_call=None,
                    server_content=SimpleNamespace(
                        interrupted=False,
                        input_transcription=None,
                        output_transcription=SimpleNamespace(text="وصل و پایدار است."),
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

    class _FakeConnectCM:
        def __init__(self, *, fail_first_extended: bool) -> None:
            self._fail = fail_first_extended
            self._session = _FakeSession()

        async def __aenter__(self) -> _FakeSession:
            if self._fail:
                raise RuntimeError("1008 unsupported optional setup field")
            return self._session

        async def __aexit__(self, *_args: Any) -> None:
            return None

    def _connect(**kw: Any) -> _FakeConnectCM:
        nonlocal attempt
        attempt += 1
        configs_seen.append(kw["config"])
        # Fail first attempt (extended config) so controller must auto-fallback to minimal_config=True
        return _FakeConnectCM(fail_first_extended=(attempt == 1))

    fake_client = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect)))
    kr = KeyringStore(service_name="MineVoiceTestStage17Live")
    kr.set_api_key("gemini_live", "AIzaStage17LiveKey")
    db = MineVoiceDB(tmp_path / "minevoice.db")
    ctrl = GeminiLiveController(
        registry=reg,
        settings=Settings(provider="gemini_live", model_name="gemini-4-live"),
        keyring_store=kr,
        db=db,
        confirmation=ConfirmationCoordinator(handler=lambda _r: True),
        client_factory=lambda _k: fake_client,  # type: ignore[arg-type]
    )
    try:
        ctrl.send_text("تست پایداری")
        import time

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and ctrl._resumption_handle is None:
            time.sleep(0.05)

        assert attempt == 2
        assert getattr(configs_seen[0], "context_window_compression", None) is not None
        assert getattr(configs_seen[1], "context_window_compression", None) is None
        assert ctrl._resumption_handle == "resume_tok_999"
    finally:
        ctrl.stop_all()
        db.close()


def test_tts_sentence_pipelining_plays_all_in_order() -> None:
    """Verify SpeechSynthesizer lookahead pipelining synthesizes and plays sentences sequentially."""
    played: list[str] = []
    synth = SpeechSynthesizer(engine="piper")
    synth.synthesize_sentence_pcm = lambda s: (22050, s.encode("utf-8"))  # type: ignore[method-assign]
    synth._play_pcm = lambda _rate, pcm: played.append(pcm.decode("utf-8"))  # type: ignore[method-assign]

    synth.speak("اول. دوم! سوم؟")
    assert played == ["اول.", "دوم!", "سوم؟"]
