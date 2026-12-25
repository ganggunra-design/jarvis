"""Stage 0 tests: paths, config atomic save, keyring, log redaction, DPI/hotkey helpers, CLI."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from tests.conftest import qt_available

from minevoice.app import run_application
from minevoice.config import KeyringStore, Settings, load_settings, save_settings
from minevoice.desktop.winapi import (
    MOD_ALT,
    MOD_CONTROL,
    DisplayGeometry,
    image_point_to_virtual_screen,
    parse_hotkey,
    virtual_to_absolute_sendinput,
)
from minevoice.events import EventBus, EventType
from minevoice.i18n.fa import to_ascii_digits, to_persian_digits
from minevoice.logging_setup import register_secret_for_redaction, setup_logging
from minevoice.paths import AppPaths


def test_settings_atomic_roundtrip(isolated_paths: AppPaths) -> None:
    cfg = Settings(provider="ollama", model_name="qwen2.5:7b", vad_silence_ms=1100)
    saved_path = save_settings(cfg, isolated_paths)
    assert saved_path.exists()
    loaded = load_settings(isolated_paths)
    assert loaded.provider == "ollama"
    assert loaded.model_name == "qwen2.5:7b"
    assert loaded.vad_silence_ms == 1100
    assert loaded.schema_version == 1


def test_keyring_store_handles_missing_backend_gracefully() -> None:
    store = KeyringStore(service_name="MineVoiceTest")
    store.set_api_key("openai", "sk-test-1234567890abcdef")
    assert store.has_api_key("openai")
    assert store.get_api_key("openai") == "sk-test-1234567890abcdef"
    store.delete_api_key("openai")
    assert not store.has_api_key("openai")


def test_logging_redacts_secrets(isolated_paths: AppPaths) -> None:
    secret = "custom-secret-token-987654321"
    register_secret_for_redaction(secret)
    log_file = setup_logging(debug=True, paths=isolated_paths)

    logger = logging.getLogger("minevoice.test")
    logger.info("Using Bearer sk-abc1234567890xyz and %s", secret)
    for handler in logging.getLogger("minevoice").handlers:
        handler.flush()

    content = log_file.read_text(encoding="utf-8")
    assert "sk-abc1234567890xyz" not in content
    assert secret not in content
    assert "[REDACTED]" in content


def test_parse_hotkey_and_coordinate_conversion() -> None:
    mods, vk = parse_hotkey("Ctrl+Alt+Space")
    assert mods == (MOD_CONTROL | MOD_ALT)
    assert vk == 0x20

    display = DisplayGeometry(index=2, left=1920, top=0, width=2560, height=1440, scale=1.5)
    vx, vy = image_point_to_virtual_screen(
        640, 360, image_width=1280, image_height=720, display=display
    )
    assert (vx, vy) == (1920 + 1280, 720)

    ax, ay = virtual_to_absolute_sendinput(
        vx, vy, virtual_left=0, virtual_top=0, virtual_width=4480, virtual_height=1440
    )
    assert 0 <= ax <= 65535
    assert 0 <= ay <= 65535


def test_persian_digits_and_event_bus() -> None:
    assert to_persian_digits("ساعت 9:30") == "ساعت ۹:۳۰"
    assert to_ascii_digits("ساعت ۹:۳۰") == "ساعت 9:30"

    bus = EventBus()
    received: list[str] = []
    unsub = bus.subscribe(lambda ev: received.append(str(ev.data["msg"])), EventType.STATE_CHANGED)
    bus.emit(EventType.STATE_CHANGED, msg="listening")
    unsub()
    bus.emit(EventType.STATE_CHANGED, msg="ignored")
    assert received == ["listening"]


def test_cli_no_ui_bootstraps_cleanly(isolated_paths: AppPaths) -> None:
    assert run_application(["--no-ui", "--debug"]) == 0
    assert (isolated_paths.logs_dir / "minevoice.log").exists()


def test_vazirmatn_fonts_bundled_and_have_persian_glyphs() -> None:
    from fontTools.ttLib import TTFont

    fonts = sorted(
        (Path(__file__).resolve().parents[1] / "assets" / "fonts").glob("Vazirmatn-*.ttf")
    )
    assert len(fonts) >= 1
    for font_path in fonts:
        cmap = TTFont(font_path).getBestCmap()
        for ch in "آابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی\u200c۰۱۲۳۴۵۶۷۸۹":
            assert ord(ch) in cmap


@pytest.mark.skipif(not qt_available(), reason="Qt display/EGL shared library unavailable")
def test_qt_main_window_offscreen(request: pytest.FixtureRequest, isolated_paths: AppPaths) -> None:
    from PySide6.QtCore import Qt

    from minevoice.ui.main_window import MineVoiceMainWindow

    qtbot = request.getfixturevalue("qtbot")
    win = MineVoiceMainWindow()
    qtbot.addWidget(win)
    assert win.layoutDirection() == Qt.LayoutDirection.RightToLeft
