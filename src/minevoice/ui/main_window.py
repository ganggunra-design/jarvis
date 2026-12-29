"""Minimal floating circular VoiceOrb dock with expandable glass drawer and unified settings hub."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from minevoice.agent.fast_path import execute_fast_local_command
from minevoice.agent.gemini_live import GeminiLiveController
from minevoice.agent.llm import OpenAICompatibleLLM
from minevoice.agent.loop import AgentLoop
from minevoice.audio.capture import AudioCapturer
from minevoice.audio.stt import FasterWhisperSTT
from minevoice.audio.tts import SpeechSynthesizer
from minevoice.audio.vad import VoiceActivityDetector
from minevoice.audio.wake import GlobalHotkeyListener, WakeWordDetector
from minevoice.config import KeyringStore, Settings
from minevoice.events import AgentEvent, EventBus, EventType
from minevoice.i18n.fa import STRINGS
from minevoice.paths import AppPaths
from minevoice.safety import ConfirmationRequest, get_confirmation_coordinator
from minevoice.store.db import MineVoiceDB
from minevoice.tools.ask_user import get_ask_coordinator
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.computer import trigger_emergency_stop, type_text
from minevoice.tools.reminders import ReminderManager, set_reminder_manager
from minevoice.tools.system import record_external_foreground_hwnd
from minevoice.ui.bubbles import ChatTranscriptView
from minevoice.ui.confirm_dialog import ConfirmActionDialog
from minevoice.ui.orb import VoiceOrb
from minevoice.ui.settings_dialog import SettingsDialog
from minevoice.ui.tray import MineVoiceTray
from minevoice.updater import ReleaseInfo, check_latest_release, download_and_install_update

logger = logging.getLogger("minevoice.ui.main_window")

_CIRCLE_BTN_STYLE = """
QPushButton {
    background-color: rgba(15, 23, 42, 210);
    color: #e2e8f0;
    border: 1px solid rgba(148, 163, 184, 70);
    border-radius: 14px;
    font-size: 12px;
    padding: 0px;
}
QPushButton:hover {
    background-color: rgba(30, 41, 59, 240);
    border-color: rgba(56, 189, 248, 180);
    color: #ffffff;
}
"""


class _EventBridge(QObject):
    """Marshals background thread EventBus messages onto the Qt GUI thread."""

    event_received = Signal(object)
    voice_utterance_received = Signal(str)
    resume_listen_requested = Signal()
    confirm_dialog_requested = Signal(object, object, object)
    ask_dialog_requested = Signal(object, object, object)


class MineVoiceMainWindow(QWidget):
    """Floating minimal circular orb dock with optional expandable glass chat drawer."""

    COMPACT_WIDTH = 196
    COMPACT_HEIGHT = 184
    EXPANDED_WIDTH = 396
    EXPANDED_HEIGHT = 568

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(STRINGS["app_title"])
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._drag_origin: QPoint | None = None
        self._expanded = False
        self._hovered = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        # Expandable glassmorphic chat & text-input drawer (hidden on startup -> Orb-only view!)
        self.card = QFrame(self)
        self.card.setObjectName("MainCard")
        self.card.setStyleSheet(
            "#MainCard { background-color: rgba(11, 17, 32, 238); "
            "border: 1px solid rgba(56, 189, 248, 65); border-radius: 20px; color: #f8fafc; }"
        )
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        # Slim header inside expanded drawer
        header = QHBoxLayout()
        self.title_label = QLabel("ماین‌ویس", self.card)
        self.title_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        self.status_label = QLabel(STRINGS["state_idle"], self.card)
        self.status_label.setStyleSheet("font-size: 11.5px; color: #38bdf8;")

        self.activity_btn = QPushButton("گزارش", self.card)
        self.settings_btn = QPushButton("تنظیمات", self.card)
        self.collapse_btn = QPushButton("کوچک", self.card)
        self.hide_btn = QPushButton("—", self.card)
        for btn in (self.activity_btn, self.settings_btn, self.collapse_btn, self.hide_btn):
            btn.setStyleSheet(
                "QPushButton { background: rgba(30, 41, 59, 200); color: #e2e8f0; "
                "border: 1px solid rgba(148, 163, 184, 45); border-radius: 8px; "
                "padding: 4px 9px; font-size: 11.5px; }"
                "QPushButton:hover { background: #334155; color: #ffffff; }"
            )
        self.collapse_btn.clicked.connect(lambda: self.set_expanded(False))

        header.addWidget(self.title_label)
        header.addWidget(self.status_label)
        header.addStretch(1)
        header.addWidget(self.activity_btn)
        header.addWidget(self.settings_btn)
        header.addWidget(self.collapse_btn)
        header.addWidget(self.hide_btn)
        card_layout.addLayout(header)

        # Update banner (hidden unless a GitHub Release update is available)
        self.update_btn = QPushButton("", self.card)
        self.update_btn.setVisible(False)
        self.update_btn.setStyleSheet(
            "background: #0284c7; color: #ffffff; border-radius: 8px; padding: 6px 10px;"
        )
        card_layout.addWidget(self.update_btn)

        self.transcript = ChatTranscriptView(self.card)
        card_layout.addWidget(self.transcript, stretch=1)

        controls = QHBoxLayout()
        self.text_input = QLineEdit(self.card)
        self.text_input.setPlaceholderText(STRINGS["input_placeholder"])
        self.text_input.setStyleSheet(
            "background: rgba(30, 41, 59, 220); color: #f8fafc; "
            "border: 1px solid rgba(148, 163, 184, 60); border-radius: 11px; padding: 7px 11px;"
        )
        self.talk_btn = QPushButton("صحبت", self.card)
        self.stop_btn = QPushButton("توقف", self.card)
        self.talk_btn.setStyleSheet(
            "background: #0ea5e9; color: #ffffff; border-radius: 10px; "
            "padding: 7px 13px; font-weight: bold;"
        )
        self.stop_btn.setStyleSheet(
            "background: #dc2626; color: #ffffff; border-radius: 10px; padding: 7px 11px;"
        )
        controls.addWidget(self.text_input, stretch=1)
        controls.addWidget(self.talk_btn)
        controls.addWidget(self.stop_btn)
        card_layout.addLayout(controls)

        self.card.setVisible(False)
        outer.addWidget(self.card, stretch=1)

        # Pure floating Orb dock (always visible; sole element when collapsed)
        self.orb_dock = QWidget(self)
        self.orb_dock.setStyleSheet("background: transparent;")
        dock_layout = QVBoxLayout(self.orb_dock)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.setSpacing(2)

        self.partial_label = QLabel("", self.orb_dock)
        self.partial_label.setWordWrap(True)
        self.partial_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.partial_label.setStyleSheet(
            "background-color: rgba(11, 17, 32, 215); color: #e2e8f0; "
            "border: 1px solid rgba(56, 189, 248, 70); border-radius: 10px; "
            "padding: 3px 9px; font-size: 11px;"
        )
        self.partial_label.setVisible(False)
        dock_layout.addWidget(self.partial_label, alignment=Qt.AlignmentFlag.AlignCenter)

        orb_center = QHBoxLayout()
        orb_center.setContentsMargins(0, 0, 0, 0)
        orb_center.addStretch(1)
        self.orb = VoiceOrb(self.orb_dock, size=128)
        self.orb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        orb_center.addWidget(self.orb)
        orb_center.addStretch(1)
        dock_layout.addLayout(orb_center)

        # Minimal circular micro-controls (fade/appear smoothly on hover or active state)
        self.mini_bar = QWidget(self.orb_dock)
        mini_row = QHBoxLayout(self.mini_bar)
        mini_row.setContentsMargins(0, 0, 0, 0)
        mini_row.setSpacing(8)
        mini_row.addStretch(1)

        self.expand_btn = QPushButton("گفتگو", self.mini_bar)
        self.expand_btn.setToolTip("باز کردن پنل گفتگو و تایپ")
        self.expand_btn.setFixedSize(46, 26)
        self.expand_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.expand_btn.setStyleSheet(_CIRCLE_BTN_STYLE)
        self.expand_btn.clicked.connect(self.toggle_expanded)

        self.orb_settings_btn = QPushButton("تنظیمات", self.mini_bar)
        self.orb_settings_btn.setToolTip("باز کردن مرکز تنظیمات یکپارچه")
        self.orb_settings_btn.setFixedSize(54, 26)
        self.orb_settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.orb_settings_btn.setStyleSheet(_CIRCLE_BTN_STYLE)

        self.orb_stop_btn = QPushButton("توقف", self.mini_bar)
        self.orb_stop_btn.setToolTip("توقف فوری (Esc)")
        self.orb_stop_btn.setFixedSize(44, 26)
        self.orb_stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.orb_stop_btn.setStyleSheet(
            "QPushButton { background-color: rgba(220, 38, 38, 220); color: #ffffff; "
            "border: none; border-radius: 13px; font-size: 11px; }"
            "QPushButton:hover { background-color: #ef4444; }"
        )
        self.orb_stop_btn.setVisible(False)

        mini_row.addWidget(self.expand_btn)
        mini_row.addWidget(self.orb_settings_btn)
        mini_row.addWidget(self.orb_stop_btn)
        mini_row.addStretch(1)
        self.mini_bar.setVisible(False)
        dock_layout.addWidget(self.mini_bar)

        outer.addWidget(self.orb_dock)
        self.resize(self.COMPACT_WIDTH, self.COMPACT_HEIGHT)

    @property
    def is_expanded(self) -> bool:
        """Return True when the glass chat drawer is open alongside the orb."""
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        """Smoothly switch between Orb-only minimal mode and expanded chat drawer."""
        expanded = bool(expanded)
        if self._expanded == expanded:
            return
        old_bottom = self.y() + self.height()
        old_left = self.x()
        was_visible = self.isVisible()
        self._expanded = expanded
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, not expanded)
        if was_visible:
            self.show()
        self.card.setVisible(expanded)
        self.expand_btn.setText("بستن" if expanded else "گفتگو")

        target_w = self.EXPANDED_WIDTH if expanded else self.COMPACT_WIDTH
        target_h = self.EXPANDED_HEIGHT if expanded else self.COMPACT_HEIGHT
        self.resize(target_w, target_h)
        new_y = max(12, old_bottom - target_h)
        self.move(old_left, new_y)
        self._sync_mini_bar()

    def toggle_expanded(self) -> None:
        """Toggle between Orb-only mode and expanded glass drawer."""
        self.set_expanded(not self._expanded)

    def set_partial_caption(self, text: str) -> None:
        """Show slim floating live caption only while non-empty text is active."""
        cleaned = text.strip()
        self.partial_label.setText(cleaned)
        self.partial_label.setVisible(bool(cleaned))

    def set_state(self, state: str) -> None:
        """Update orb state, Persian status label, and floating stop micro-control."""
        self.orb.set_state(state)
        state_map = {
            "idle": STRINGS["state_idle"],
            "listening": STRINGS["state_listening"],
            "thinking": STRINGS["state_thinking"],
            "speaking": STRINGS["state_speaking"],
        }
        self.status_label.setText(state_map.get(state, STRINGS["state_idle"]))
        self.orb_stop_btn.setVisible(state != "idle")
        self._sync_mini_bar()

    def _sync_mini_bar(self) -> None:
        active = self.orb.state != "idle"
        self.mini_bar.setVisible((self._hovered or active) and not self._expanded)

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self._sync_mini_bar()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self._sync_mini_bar()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_origin = None
        super().mouseReleaseEvent(event)


class MineVoiceController:
    """Coordinates Qt UI, global hotkeys, voice STT/TTS/Gemini Live, AgentLoop, and updater."""

    def __init__(
        self,
        *,
        app: QApplication,
        paths: AppPaths,
        settings: Settings,
        keyring_store: KeyringStore,
        event_bus: EventBus,
        start_minimized: bool = False,
    ) -> None:
        self.app = app
        self.paths = paths
        self.settings = settings
        self.keyring_store = keyring_store
        self.event_bus = event_bus

        self.db = MineVoiceDB(paths=paths)
        self.registry = build_default_registry()
        self.llm = OpenAICompatibleLLM(settings, keyring_store)
        self.stt = FasterWhisperSTT(
            model_size=settings.stt_model_size,
            compute_type=settings.stt_compute_type,
            paths=paths,
            idle_unload_seconds=settings.stt_idle_unload_seconds,
        )
        self.tts = SpeechSynthesizer(
            engine=settings.tts_engine,
            piper_voice=settings.piper_voice,
            edge_voice=settings.edge_voice,
            speed=settings.tts_speed,
            paths=paths,
        )
        self.vad = VoiceActivityDetector(
            aggressiveness=settings.vad_aggressiveness,
            silence_ms=settings.vad_silence_ms,
        )
        self.agent_loop = AgentLoop(
            llm=self.llm,
            registry=self.registry,
            settings=settings,
            db=self.db,
            event_bus=event_bus,
            session_id=self.db.latest_session_id(),
        )
        self.gemini_live = GeminiLiveController(
            registry=self.registry,
            settings=settings,
            keyring_store=keyring_store,
            db=self.db,
            event_bus=event_bus,
            session_id=self.db.latest_session_id(),
            on_voice_utterance=self._handle_live_voice_utterance,
        )
        self.reminder_mgr = ReminderManager(
            db=self.db,
            event_bus=event_bus,
            on_fire=lambda rem: self._speak_async(f"یادآوری: {rem.text}"),
        )
        set_reminder_manager(self.reminder_mgr)

        self.window = MineVoiceMainWindow()
        self._active_settings_dialog: SettingsDialog | None = None
        self._active_confirm_dialog: ConfirmActionDialog | None = None
        self._active_ask_answer_cb: Any = None
        self._dictate_next = False
        self._latest_release: ReleaseInfo | None = None

        self._bridge = _EventBridge()
        self._bridge.event_received.connect(self._handle_ui_event)
        self._bridge.voice_utterance_received.connect(self._dispatch_voice_utterance_on_ui)
        self._bridge.resume_listen_requested.connect(self._schedule_resume_rest_listening)
        self._bridge.confirm_dialog_requested.connect(self._show_confirm_dialog_on_ui)
        self._bridge.ask_dialog_requested.connect(self._show_ask_dialog_on_ui)
        self.event_bus.subscribe(self._bridge.event_received.emit)

        coord = get_confirmation_coordinator()
        coord.set_safety_mode(settings.safety_mode)
        coord.set_handler(self._confirm_via_dialog)
        get_ask_coordinator().set_handler(self._ask_via_ui)

        # Wire floating Orb dock & drawer controls cleanly to the single unified hub
        self.window.orb.clicked.connect(self.toggle_listening)
        self.window.orb.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.window.orb.customContextMenuRequested.connect(self._show_orb_context_menu)
        self.window.orb_settings_btn.clicked.connect(lambda: self.open_settings("model"))
        self.window.orb_stop_btn.clicked.connect(self.stop_active_work)

        self.window.text_input.returnPressed.connect(self._on_submit_text)
        self.window.talk_btn.clicked.connect(self.toggle_listening)
        self.window.stop_btn.clicked.connect(self.stop_active_work)
        self.window.hide_btn.clicked.connect(self.window.hide)
        self.window.settings_btn.clicked.connect(lambda: self.open_settings("model"))
        self.window.activity_btn.clicked.connect(self.open_activity)
        self.window.update_btn.clicked.connect(self._install_pending_update)

        self.tray = MineVoiceTray(
            icon_path=paths.icon_file,
            on_chat=self.show_main_window,
            on_settings=lambda: self.open_settings("model"),
            on_activity=self.open_activity,
            on_stop=self.stop_active_work,
            on_exit=self.shutdown,
            parent=self.window,
        )
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

        self.hotkeys = GlobalHotkeyListener(
            ptt_hotkey=settings.ptt_hotkey,
            stop_hotkey="Esc",
            type_hotkey=settings.type_hotkey,
            dictate_hotkey=settings.dictate_hotkey,
            on_ptt=self.toggle_listening,
            on_stop=self.stop_active_work,
            on_type_mode=self.focus_text_input,
            on_dictate=self.start_dictation,
        )
        self.hotkeys.start()
        self.reminder_mgr.start()

        # Idle STT memory cleanup timer
        self._idle_timer = QTimer(self.window)
        self._idle_timer.timeout.connect(self.stt.unload_if_idle)
        self._idle_timer.start(30_000)

        # Track last external active OS window continuously so clicking Orb never steals context
        self._fg_tracker_timer = QTimer(self.window)
        self._fg_tracker_timer.timeout.connect(record_external_foreground_hwnd)
        self._fg_tracker_timer.start(700)

        self._capturer: AudioCapturer | None = None
        self._listen_thread: threading.Thread | None = None
        self._listening = False
        self._manual_stop_requested = False
        self._wake_detector: WakeWordDetector | None = None

        if not start_minimized:
            self.position_on_active_screen()
            self.window.show()

        if not settings.first_run_completed and not start_minimized:
            QTimer.singleShot(200, lambda: self.open_settings("model", first_run_mode=True))

        if settings.check_updates_on_startup:
            threading.Thread(target=self._check_updates_bg, daemon=True).start()

        QTimer.singleShot(350, self._prewarm_runtime_async)

    def _prewarm_runtime_async(self) -> None:
        """Silently warm up Gemini Live, Piper TTS, local STT, and CPU baseline in background."""

        def _warm() -> None:
            with contextlib.suppress(Exception):
                import psutil

                psutil.cpu_percent(interval=None)
            with contextlib.suppress(Exception):
                self.tts.prewarm()
            if self.settings.is_live_audio_mode():
                with contextlib.suppress(Exception):
                    self.gemini_live.warm_connect_async()
            elif self.settings.stt_mode == "local":
                local_dir = self.paths.models_dir / f"faster-whisper-{self.settings.stt_model_size}"
                if (local_dir / "model.bin").exists():
                    with contextlib.suppress(Exception):
                        self.stt.ensure_loaded()

        threading.Thread(target=_warm, daemon=True, name="MineVoicePrewarm").start()

    def _show_orb_context_menu(self, pos: QPoint) -> None:
        menu = QMenu(self.window)
        menu.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        menu.setStyleSheet(
            "QMenu { background-color: #0f172a; color: #f8fafc; "
            "border: 1px solid #334155; border-radius: 10px; padding: 6px; }"
            "QMenu::item { padding: 7px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background-color: #0284c7; }"
        )
        talk_act = QAction("شروع / توقف صحبت", menu)
        talk_act.triggered.connect(self.toggle_listening)
        drawer_act = QAction(
            "بستن پنل گفتگو" if self.window.is_expanded else "باز کردن پنل گفتگو و تایپ",
            menu,
        )
        drawer_act.triggered.connect(self.window.toggle_expanded)
        settings_act = QAction("تنظیمات و گزارش فعالیت", menu)
        settings_act.triggered.connect(lambda: self.open_settings("model"))
        hide_act = QAction("مخفی در سینی سیستم", menu)
        hide_act.triggered.connect(self.window.hide)
        exit_act = QAction("خروج", menu)
        exit_act.triggered.connect(self.shutdown)

        for act in (talk_act, drawer_act, settings_act, hide_act, exit_act):
            menu.addAction(act)
        menu.exec(self.window.orb.mapToGlobal(pos))

    def position_on_active_screen(self) -> None:
        """Position the minimal floating orb neatly near the bottom-left screen edge."""
        screen = self.app.screenAt(self.window.pos()) or self.app.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.left() + 24
            y = geo.bottom() - self.window.height() - 24
            self.window.move(max(geo.left(), x), max(geo.top(), y))

    def show_main_window(self) -> None:
        """Show and focus the floating orb on the active display."""
        self.position_on_active_screen()
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def focus_text_input(self) -> None:
        """Expand the glass drawer and focus text entry (Ctrl+Shift+Space)."""
        self.show_main_window()
        self.window.set_expanded(True)
        self.window.text_input.setFocus()

    def start_dictation(self) -> None:
        """Start listening to dictate directly into the active external window (Ctrl+Alt+Space)."""
        self._dictate_next = True
        self.toggle_listening()

    def _reload_runtime_from_settings(self) -> None:
        """Apply updated settings immediately to STT, TTS, VAD, Gemini Live, and REST LLM."""
        self.stt.model_size = self.settings.stt_model_size
        self.stt.compute_type = self.settings.stt_compute_type
        self.stt.idle_unload_seconds = self.settings.stt_idle_unload_seconds
        self.stt.unload()
        self.tts = SpeechSynthesizer(
            engine=self.settings.tts_engine,
            piper_voice=self.settings.piper_voice,
            edge_voice=self.settings.edge_voice,
            speed=self.settings.tts_speed,
            paths=self.paths,
        )
        self.vad = VoiceActivityDetector(
            aggressiveness=self.settings.vad_aggressiveness,
            silence_ms=self.settings.vad_silence_ms,
        )
        self.llm = OpenAICompatibleLLM(self.settings, self.keyring_store)
        self.agent_loop.llm = self.llm
        self.agent_loop.settings = self.settings
        get_confirmation_coordinator().set_safety_mode(self.settings.safety_mode)
        self.gemini_live.stop_all()
        self.gemini_live.settings = self.settings
        self._prewarm_runtime_async()

    def open_settings(self, section: str = "model", *, first_run_mode: bool = False) -> None:
        """Open the single unified minimal control hub (switching section if already open)."""
        if self._active_settings_dialog is not None and self._active_settings_dialog.isVisible():
            self._active_settings_dialog.open_section(section)
            self._active_settings_dialog.raise_()
            self._active_settings_dialog.activateWindow()
            return

        dlg = SettingsDialog(
            settings=self.settings,
            keyring_store=self.keyring_store,
            paths=self.paths,
            db=self.db,
            initial_section=section,
            first_run_mode=first_run_mode,
            parent=self.window,
        )
        self._active_settings_dialog = dlg
        try:
            if dlg.exec() == SettingsDialog.DialogCode.Accepted:
                self._reload_runtime_from_settings()
        finally:
            self._active_settings_dialog = None

    def open_activity(self) -> None:
        """Open the unified control hub directly on the embedded Activity & Audit Log section."""
        self.open_settings(section="activity")

    def open_wizard(self) -> None:
        """Open first-run setup directly inside the unified modern Settings hub."""
        self.open_settings(section="model", first_run_mode=True)

    def _on_submit_text(self) -> None:
        text = self.window.text_input.text().strip()
        if not text:
            return
        self.window.text_input.clear()
        self.submit_user_text(text)

    def submit_user_text(self, text: str) -> None:
        """Dispatch user text (typed or spoken) to confirmation dialog, Gemini Live, or AgentLoop."""
        if (
            self._active_confirm_dialog is not None
            and self._active_confirm_dialog.handle_voice_utterance(text) is not None
        ):
            return
        if any(w in text.strip() for w in ("توقف", "قطع کن", "بس کن")) and len(text.split()) <= 3:
            self.stop_active_work()
            return
        if self._dictate_next:
            self._dictate_next = False
            threading.Thread(target=lambda: type_text(text), daemon=True).start()
            return
        if not self.settings.is_live_audio_mode():
            threading.Thread(
                target=self._run_fast_or_agent_turn_bg, args=(text,), daemon=True
            ).start()
            return
        self.gemini_live.send_text(text)

    def _run_fast_or_agent_turn_bg(self, text: str) -> None:
        from minevoice.tools.registry import ToolContext

        ctx = ToolContext(
            cancel_event=self.agent_loop._cancel_event,
            on_progress=lambda msg: self.event_bus.emit(EventType.TOOL_PROGRESS, message=msg),
            settings=self.settings,
            db=self.db,
            llm=self.llm,
        )
        fast = execute_fast_local_command(text, registry=self.registry, ctx=ctx)
        if fast is not None:
            match, result = fast
            self.event_bus.emit(EventType.USER_MESSAGE, text=text.strip())
            self.event_bus.emit(
                EventType.TOOL_START,
                name=match.tool_name,
                args=str(match.arguments),
                risk="read",
            )
            reply = result.output or "انجام شد."
            self.db.add_message(self.agent_loop.session_id, "user", text.strip())
            self.db.add_message(self.agent_loop.session_id, "assistant", reply)
            self.db.log_audit(
                tool_name=match.tool_name,
                args=match.arguments,
                risk="read",
                approved=True,
                status="ok",
                output_summary=reply,
            )
            self.event_bus.emit(EventType.TOOL_END, name=match.tool_name, ok=True, summary=reply)
            self.event_bus.emit(EventType.AGENT_RESPONSE, text=reply)
            self.event_bus.emit(EventType.STATE_CHANGED, state="idle")
            self._speak_async(reply)
            return
        self._run_agent_turn_bg(text)

    def _handle_live_voice_utterance(self, utterance: str) -> bool:
        """Route live spoken transcript fragments safely to the Qt GUI thread."""
        cleaned = utterance.strip()
        if not cleaned:
            return False
        has_confirm = self._active_confirm_dialog is not None
        has_ask = self._active_ask_answer_cb is not None
        has_stop = any(w in cleaned for w in ("توقف کامل", "قطع کن", "بس کن")) and (
            len(cleaned.split()) <= 3
        )
        if has_confirm or has_ask or has_stop:
            self._bridge.voice_utterance_received.emit(cleaned)
            return True
        return False

    def _dispatch_voice_utterance_on_ui(self, cleaned: str) -> None:
        if self._active_confirm_dialog is not None:
            self._active_confirm_dialog.handle_voice_utterance(cleaned)
            return
        if self._active_ask_answer_cb is not None:
            self._active_ask_answer_cb(cleaned)
            return
        if (
            any(w in cleaned for w in ("توقف کامل", "قطع کن", "بس کن"))
            and len(cleaned.split()) <= 3
        ):
            self.stop_active_work()

    def _run_agent_turn_bg(self, text: str) -> None:
        reply = self.agent_loop.run_turn(text)
        if reply:
            self._speak_async(reply)
        elif self.settings.always_listen and not self._manual_stop_requested:
            self._bridge.resume_listen_requested.emit()

    def _speak_async(self, text: str) -> None:
        if self.settings.is_live_audio_mode():
            return

        def _run() -> None:
            self.event_bus.emit(EventType.STATE_CHANGED, state="speaking")
            try:
                self.tts.speak(text)
            except Exception as exc:
                logger.debug("TTS playback skipped/failed: %s", exc)
            finally:
                self.event_bus.emit(EventType.STATE_CHANGED, state="idle")
                if self.settings.always_listen and not self._manual_stop_requested:
                    self._bridge.resume_listen_requested.emit()

        threading.Thread(target=_run, daemon=True).start()

    def _schedule_resume_rest_listening(self) -> None:
        QTimer.singleShot(60, self._resume_rest_listening_if_needed)

    def _resume_rest_listening_if_needed(self) -> None:
        if (
            self.settings.always_listen
            and not self.settings.is_live_audio_mode()
            and not self._listening
            and not self._manual_stop_requested
            and self._active_confirm_dialog is None
        ):
            self.toggle_listening()

    def toggle_listening(self) -> None:
        """Toggle microphone listening on/off (native audio stream for Gemini Live, STT otherwise)."""
        if self.settings.is_live_audio_mode():
            if self.tts.is_speaking:
                self.tts.stop()
            now_streaming = self.gemini_live.toggle_mic_stream()
            self.window.talk_btn.setText("توقف صحبت زنده" if now_streaming else "صحبت")
            return

        if self.tts.is_speaking:
            self.tts.stop()
        if self._listening:
            # Flush and transcribe recorded speech instead of discarding it
            self._manual_stop_requested = True
            self._listening = False
            self.window.talk_btn.setText("صحبت")
            return

        self._manual_stop_requested = False
        self._listening = True
        self.window.talk_btn.setText("توقف ضبط")
        self.event_bus.emit(EventType.STATE_CHANGED, state="listening")
        self._listen_thread = threading.Thread(target=self._listen_worker, daemon=True)
        self._listen_thread.start()

    def _listen_worker(self) -> None:
        from minevoice.audio.capture import SAMPLE_RATE, compute_rms_level

        capturer = AudioCapturer(
            device_name=self.settings.input_device,
            on_level=lambda lvl: self.event_bus.emit(EventType.AUDIO_LEVEL, level=lvl),
        )
        self._capturer = capturer
        self.vad.reset()
        raw_frames: list[bytes] = []
        dispatched = False
        try:
            capturer.start()
            while self._listening:
                frame = capturer.read_frame(timeout=0.1)
                if frame is None:
                    continue
                raw_frames.append(frame)
                res = self.vad.feed_frame(frame)
                if res.speech_started and self.tts.is_speaking:
                    self.tts.stop()
                if res.speech_ended and res.segment_pcm:
                    self._listening = False
                    dispatched = True
                    self._transcribe_and_dispatch(res.segment_pcm)
                    break

            if not dispatched and self._manual_stop_requested:
                flushed = self.vad.flush()
                if flushed:
                    self._transcribe_and_dispatch(flushed)
                elif raw_frames:
                    combined = b"".join(raw_frames)
                    min_bytes = int(SAMPLE_RATE * 0.25) * 2
                    if len(combined) >= min_bytes and compute_rms_level(combined) > 0.002:
                        self._transcribe_and_dispatch(combined)
        except Exception as exc:
            logger.warning("Microphone capture/STT error: %s", exc)
            self.event_bus.emit(
                EventType.ERROR,
                message=f"خطا در ضبط یا تبدیل گفتار: {exc}",
            )
        finally:
            capturer.stop()
            self._listening = False
            self._manual_stop_requested = False
            self.event_bus.emit(EventType.STATE_CHANGED, state="idle")

    def _transcribe_and_dispatch(self, pcm: bytes) -> None:
        will_try_cloud = self.settings.stt_mode in ("auto", "cloud") and bool(
            self.keyring_store.get_api_key("gemini")
            or self.keyring_store.get_api_key("gemini_live")
            or self.keyring_store.get_api_key("openai")
        )
        if not will_try_cloud and not self.stt.is_loaded():
            self.event_bus.emit(
                EventType.STT_PARTIAL,
                text="در حال بارگذاری مدل گفتار محلی…",
            )
        else:
            self.event_bus.emit(EventType.STT_PARTIAL, text="در حال تبدیل گفتار به متن…")

        final_text = ""
        for chunk in self.stt.transcribe_stream(
            pcm,
            settings=self.settings,
            keyring_store=self.keyring_store,
        ):
            if chunk.is_final:
                final_text = chunk.text
                self.event_bus.emit(EventType.STT_FINAL, text=final_text)
            else:
                self.event_bus.emit(EventType.STT_PARTIAL, text=chunk.text)
        if final_text:
            self.submit_user_text(final_text)
        else:
            self.event_bus.emit(
                EventType.ERROR,
                message="صدای واضحی تشخیص داده نشد؛ دوباره تلاش کنید.",
            )

    def stop_active_work(self) -> None:
        """Stop TTS playback, listening, Gemini Live, agent loop, and computer-use immediately."""
        self._listening = False
        self._manual_stop_requested = False
        if self._capturer is not None:
            self._capturer.stop()
        if self._active_confirm_dialog is not None:
            with contextlib.suppress(Exception):
                self._active_confirm_dialog.reject()
        self.tts.stop()
        self.agent_loop.cancel()
        self.gemini_live.stop_all()
        trigger_emergency_stop()
        self.window.talk_btn.setText("صحبت")
        self.window.set_partial_caption("")
        self.window.set_state("idle")

    def _confirm_via_dialog(self, req: ConfirmationRequest) -> bool:
        result_box: list[bool] = [False]
        done = threading.Event()
        self._bridge.confirm_dialog_requested.emit(req, result_box, done)
        done.wait(timeout=req.timeout_sec + 5)
        return result_box[0]

    def _show_confirm_dialog_on_ui(
        self, req: ConfirmationRequest, result_box: list[bool], done: threading.Event
    ) -> None:
        dlg = ConfirmActionDialog(
            action=req.action,
            details=req.details,
            risk=req.risk,
            timeout_sec=int(req.timeout_sec),
            parent=self.window,
        )
        self._active_confirm_dialog = dlg
        self._speak_async(f"آیا تأیید می‌کنید: {req.action}؟ بگویید بله یا لغو.")
        accepted = dlg.exec() == ConfirmActionDialog.DialogCode.Accepted
        self._active_confirm_dialog = None
        result_box[0] = accepted
        done.set()

    def _ask_via_ui(self, req: object) -> str:
        from minevoice.tools.ask_user import AskUserRequest

        assert isinstance(req, AskUserRequest)
        self.event_bus.emit(EventType.USER_MESSAGE, text=f"[پرسش] {req.question}")
        result_box: list[str] = [""]
        done = threading.Event()
        self._bridge.ask_dialog_requested.emit(req, result_box, done)
        done.wait(timeout=req.timeout_sec + 5)
        return result_box[0] or "پاسخی دریافت نشد."

    def _show_ask_dialog_on_ui(
        self, req: object, result_box: list[str], done: threading.Event
    ) -> None:
        from minevoice.tools.ask_user import AskUserRequest

        assert isinstance(req, AskUserRequest)
        dlg = QDialog(self.window)
        dlg.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        dlg.setWindowTitle("پرسش ماین‌ویس")
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dlg.setStyleSheet(
            "QDialog { background-color: #0b1120; color: #f8fafc; }"
            "QLabel { color: #e2e8f0; }"
            "QLineEdit { background-color: #0f172a; color: #f8fafc; border: 1px solid #334155; border-radius: 8px; padding: 7px; }"
            "QPushButton { background-color: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 8px; padding: 7px 12px; }"
            "QPushButton:hover { background-color: #0284c7; }"
        )
        layout = QVBoxLayout(dlg)
        lbl = QLabel(req.question, dlg)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 13.5px; font-weight: bold;")
        layout.addWidget(lbl)

        if req.options:
            opt_row = QHBoxLayout()
            for opt in req.options[:5]:
                btn = QPushButton(opt, dlg)

                def _pick(_checked: bool = False, val: str = opt) -> None:
                    result_box[0] = val
                    dlg.accept()

                btn.clicked.connect(_pick)
                opt_row.addWidget(btn)
            layout.addLayout(opt_row)

        entry = QLineEdit(dlg)
        entry.setPlaceholderText("پاسخ خود را بنویسید یا با صدا بگویید…")
        layout.addWidget(entry)

        ok_btn = QPushButton("ارسال پاسخ", dlg)
        ok_btn.clicked.connect(
            lambda: (result_box.__setitem__(0, entry.text().strip()), dlg.accept())
        )
        entry.returnPressed.connect(ok_btn.click)
        layout.addWidget(ok_btn)

        def _on_voice(txt: str) -> None:
            result_box[0] = txt
            dlg.accept()

        self._active_ask_answer_cb = _on_voice
        self._speak_async(req.question)
        dlg.exec()
        self._active_ask_answer_cb = None
        done.set()

    def _handle_ui_event(self, event: AgentEvent) -> None:
        etype = event.type
        data = event.data
        if etype == EventType.STATE_CHANGED:
            state = str(data.get("state", "idle"))
            self.window.set_state(state)
            if self.settings.is_live_audio_mode() and self.gemini_live.is_mic_streaming:
                self.window.talk_btn.setText("توقف صحبت زنده")
            elif state == "idle":
                self.window.talk_btn.setText("صحبت")
        elif etype == EventType.AUDIO_LEVEL:
            self.window.orb.set_audio_level(float(data.get("level", 0.0)))
        elif etype == EventType.STT_PARTIAL:
            self.window.set_partial_caption(str(data.get("text", "")))
        elif etype == EventType.STT_FINAL:
            self.window.set_partial_caption("")
        elif etype == EventType.USER_MESSAGE:
            self.window.transcript.add_message("user", str(data.get("text", "")))
        elif etype == EventType.AGENT_DELTA:
            self.window.transcript.append_assistant_delta(str(data.get("delta", "")))
        elif etype == EventType.AGENT_RESPONSE:
            self.window.transcript.finalize_assistant_message(str(data.get("text", "")))
        elif etype == EventType.TOOL_START:
            self.window.transcript.add_message("tool", f"در حال اجرا: {data.get('name', '')}")
        elif etype == EventType.ERROR:
            err_text = str(data.get("message", "خطای نامشخص"))
            self.window.set_partial_caption(f"خطا: {err_text}")
            self.window.transcript.add_message("tool", f"خطا: {err_text}")
            QTimer.singleShot(5000, lambda: self.window.set_partial_caption(""))
        elif etype == EventType.COMPUTER_USE_STEP and self._active_settings_dialog is not None:
            self._active_settings_dialog.append_live_step(
                str(data.get("action", "")),
                str(data.get("detail", "")),
                ok=bool(data.get("ok", True)),
            )
        elif etype == EventType.UPDATE_AVAILABLE:
            rel: ReleaseInfo = data["release"]
            self._latest_release = rel
            self.window.update_btn.setText(f"نسخه‌ی جدید {rel.version} آماده است — دانلود و نصب")
            self.window.update_btn.setVisible(True)
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray.showMessage(
                    STRINGS["app_title"],
                    f"نسخه‌ی جدید {rel.version} منتشر شد.",
                    QSystemTrayIcon.MessageIcon.Information,
                    5000,
                )

    def _check_updates_bg(self) -> None:
        time.sleep(2.0)
        rel = check_latest_release(self.settings.github_repo)
        if rel is not None:
            self.event_bus.emit(EventType.UPDATE_AVAILABLE, release=rel)

    def _install_pending_update(self) -> None:
        if self._latest_release is None:
            return
        rel = self._latest_release
        self.window.update_btn.setEnabled(False)
        self.window.update_btn.setText("در حال دانلود به‌روزرسانی…")
        threading.Thread(
            target=lambda: download_and_install_update(rel, paths=self.paths),
            daemon=True,
        ).start()

    def shutdown(self) -> None:
        """Stop background workers, hotkeys, reminders, and exit Qt cleanly."""
        self.stop_active_work()
        with contextlib.suppress(Exception):
            self.hotkeys.stop()
        with contextlib.suppress(Exception):
            self.reminder_mgr.stop()
        with contextlib.suppress(Exception):
            self.db.close()
        self.app.quit()


# Keep QColor imported cleanly for external theme extensions
_ACCENT_COLOR = QColor("#0ea5e9")
