"""Stage 7 tests: pytest-qt offscreen smoke tests for all RTL widgets and updater semver."""

from __future__ import annotations

import pytest
from tests.conftest import qt_available

from minevoice.config import KeyringStore, Settings
from minevoice.paths import AppPaths
from minevoice.store.db import MineVoiceDB
from minevoice.updater import is_newer_version, parse_semver


def test_updater_semver_comparison() -> None:
    assert parse_semver("v1.2.3") == (1, 2, 3)
    assert is_newer_version("v1.1.0", "1.0.0") is True
    assert is_newer_version("v1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False


@pytest.mark.skipif(not qt_available(), reason="Qt display/EGL shared library unavailable")
def test_qt_widgets_and_voice_flows_offscreen(
    request: pytest.FixtureRequest,
    isolated_paths: AppPaths,
) -> None:
    from PySide6.QtCore import Qt

    from minevoice.ui.activity import ActivityWindow
    from minevoice.ui.bubbles import ChatTranscriptView
    from minevoice.ui.confirm_dialog import ConfirmActionDialog
    from minevoice.ui.main_window import MineVoiceMainWindow
    from minevoice.ui.orb import VoiceOrb
    from minevoice.ui.settings_dialog import SettingsDialog
    from minevoice.ui.wizard import FirstRunWizard

    qtbot = request.getfixturevalue("qtbot")

    # 1) Orb & MainWindow compact orb-first state transitions
    win = MineVoiceMainWindow()
    qtbot.addWidget(win)
    assert win.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert win.is_expanded is False
    assert win.card.isVisible() is False
    win.set_expanded(True)
    assert win.is_expanded is True
    win.set_expanded(False)
    for state in ("idle", "listening", "thinking", "speaking"):
        win.set_state(state)
        assert win.orb.state == state

    orb = VoiceOrb()
    qtbot.addWidget(orb)
    orb.set_audio_level(0.75)
    assert orb.state == "idle"

    # 2) Chat bubbles streaming
    chat = ChatTranscriptView()
    qtbot.addWidget(chat)
    chat.add_message("user", "سلام")
    chat.append_assistant_delta("در حال ")
    chat.finalize_assistant_message("در حال انجام است.")
    assert chat.bubble_count() == 2

    # 3) Voice confirmation dialog
    dlg = ConfirmActionDialog(action="نصب برنامه", details="winget install", risk="danger")
    qtbot.addWidget(dlg)
    assert dlg.handle_voice_utterance("بله تأیید") is True

    # 4) Unified Settings hub (Model, Audio, Embedded Activity, Behavior) & Voice Wizard
    db = MineVoiceDB(paths=isolated_paths)
    try:
        act = ActivityWindow(db=db)
        qtbot.addWidget(act)
        act.append_live_step("mouse_click", "کلیک آزمایشی")
        assert act.table.rowCount() >= 1

        kr = KeyringStore(service_name="MineVoiceTestQt")
        settings = Settings()
        sdlg = SettingsDialog(settings=settings, keyring_store=kr, paths=isolated_paths, db=db)
        qtbot.addWidget(sdlg)
        assert sdlg.model_combo.isEditable() is True
        assert sdlg.model_combo.count() >= 1
        sdlg.open_section("activity")
        sdlg.append_live_step("open_app", "تست یکپارچه")
        assert sdlg.activity_table.rowCount() >= 1

        wiz = FirstRunWizard(settings=settings, keyring_store=kr, paths=isolated_paths)
        qtbot.addWidget(wiz)
        assert wiz.model_combo.isEditable() is True
        wiz.process_voice_command("بعدی")  # -> step 1
        wiz.process_voice_command("کوچک بعدی")  # -> step 2 with small STT
        wiz.process_voice_command("گنجی بعدی")  # -> step 3
        wiz.process_voice_command("اولاما بعدی")  # -> step 4 with Ollama
        assert wiz.model_combo.currentText() == "qwen2.5:7b"
        wiz.process_voice_command("تمام")  # finishes wizard with zero typing
        assert settings.first_run_completed is True
        assert settings.provider == "ollama"
        assert settings.stt_model_size == "small"
    finally:
        db.close()
