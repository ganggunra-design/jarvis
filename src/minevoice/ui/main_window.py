"""Frameless always-on-top RTL main window, voice pipeline wiring, and tray controller."""

from __future__ import annotations

import contextlib
import logging
import threading
import time

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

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
from minevoice.ui.activity import ActivityWindow
from minevoice.ui.bubbles import ChatTranscriptView
from minevoice.ui.confirm_dialog import ConfirmActionDialog
from minevoice.ui.orb import VoiceOrb
from minevoice.ui.settings_dialog import SettingsDialog
from minevoice.ui.tray import MineVoiceTray
from minevoice.ui.wizard import FirstRunWizard
from minevoice.updater import ReleaseInfo, check_latest_release, download_and_install_update

logger = logging.getLogger("minevoice.ui.main_window")


class _EventBridge(QObject):
    """Marshals background thread EventBus messages onto the Qt GUI thread."""

    event_received = Signal(object)


class MineVoiceMainWindow(QWidget):
    """Frameless, always-on-top dark RTL floating assistant window."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(STRINGS["app_title"])
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(430, 620)

        self._drag_origin: QPoint | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)

        self.card = QFrame(self)
        self.card.setObjectName("MainCard")
        self.card.setStyleSheet(
            "#MainCard { background-color: rgba(15, 23, 42, 242); "
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 18px; color: #f8fafc; }"
        )
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # Header row
        header = QHBoxLayout()
        self.title_label = QLabel("ماین‌ویس", self.card)
        self.title_label.setStyleSheet("font-size: 15px; font-weight: bold; color: #f8fafc;")
        self.status_label = QLabel(STRINGS["state_idle"], self.card)
        self.status_label.setStyleSheet("font-size: 12px; color: #94a3b8;")

        self.activity_btn = QPushButton("گزارش", self.card)
        self.settings_btn = QPushButton("تنظیمات", self.card)
        self.hide_btn = QPushButton("—", self.card)
        for btn in (self.activity_btn, self.settings_btn, self.hide_btn):
            btn.setStyleSheet(
                "QPushButton { background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 4px 10px; }"
                "QPushButton:hover { background: #334155; }"
            )

        header.addWidget(self.title_label)
        header.addWidget(self.status_label)
        header.addStretch(1)
        header.addWidget(self.activity_btn)
        header.addWidget(self.settings_btn)
        header.addWidget(self.hide_btn)
        layout.addLayout(header)

        # Update banner (hidden unless a GitHub Release update is available)
        self.update_btn = QPushButton("", self.card)
        self.update_btn.setVisible(False)
        self.update_btn.setStyleSheet(
            "background: #0284c7; color: #ffffff; border-radius: 8px; padding: 6px 10px;"
        )
        layout.addWidget(self.update_btn)

        # Orb + partial transcript caption
        orb_row = QHBoxLayout()
        self.orb = VoiceOrb(self.card)
        self.partial_label = QLabel("", self.card)
        self.partial_label.setWordWrap(True)
        self.partial_label.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        orb_row.addWidget(self.orb)
        orb_row.addWidget(self.partial_label, stretch=1)
        layout.addLayout(orb_row)

        # Chat transcript
        self.transcript = ChatTranscriptView(self.card)
        layout.addWidget(self.transcript, stretch=1)

        # Input + Talk/Stop controls
        controls = QHBoxLayout()
        self.text_input = QLineEdit(self.card)
        self.text_input.setPlaceholderText(STRINGS["input_placeholder"])
        self.text_input.setStyleSheet(
            "background: #1e293b; color: #f8fafc; border: 1px solid #334155; "
            "border-radius: 10px; padding: 8px 10px;"
        )
        self.talk_btn = QPushButton("صحبت", self.card)
        self.stop_btn = QPushButton("توقف", self.card)
        self.talk_btn.setStyleSheet(
            "background: #0ea5e9; color: #ffffff; border-radius: 10px; padding: 8px 14px; font-weight: bold;"
        )
        self.stop_btn.setStyleSheet(
            "background: #dc2626; color: #ffffff; border-radius: 10px; padding: 8px 12px;"
        )
        controls.addWidget(self.text_input, stretch=1)
        controls.addWidget(self.talk_btn)
        controls.addWidget(self.stop_btn)
        layout.addLayout(controls)

    def set_state(self, state: str) -> None:
        """Update orb state and Persian status text."""
        self.orb.set_state(state)
        state_map = {
            "idle": STRINGS["state_idle"],
            "listening": STRINGS["state_listening"],
            "thinking": STRINGS["state_thinking"],
            "speaking": STRINGS["state_speaking"],
        }
        self.status_label.setText(state_map.get(state, STRINGS["state_idle"]))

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
    """Coordinates Qt UI, global hotkeys, voice STT/TTS, AgentLoop, reminders, and updater."""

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
        )
        self.reminder_mgr = ReminderManager(
            db=self.db,
            event_bus=event_bus,
            on_fire=lambda rem: self._speak_async(f"یادآوری: {rem.text}"),
        )
        set_reminder_manager(self.reminder_mgr)

        self.window = MineVoiceMainWindow()
        self.activity_window: ActivityWindow | None = None
        self._active_confirm_dialog: ConfirmActionDialog | None = None
        self._dictate_next = False
        self._latest_release: ReleaseInfo | None = None

        self._bridge = _EventBridge()
        self._bridge.event_received.connect(self._handle_ui_event)
        self.event_bus.subscribe(self._bridge.event_received.emit)

        get_confirmation_coordinator().set_handler(self._confirm_via_dialog)
        get_ask_coordinator().set_handler(self._ask_via_ui)

        # Wire window buttons
        self.window.text_input.returnPressed.connect(self._on_submit_text)
        self.window.talk_btn.clicked.connect(self.toggle_listening)
        self.window.stop_btn.clicked.connect(self.stop_active_work)
        self.window.hide_btn.clicked.connect(self.window.hide)
        self.window.settings_btn.clicked.connect(self.open_settings)
        self.window.activity_btn.clicked.connect(self.open_activity)
        self.window.update_btn.clicked.connect(self._install_pending_update)

        self.tray = MineVoiceTray(
            icon_path=paths.icon_file,
            on_chat=self.show_main_window,
            on_settings=self.open_settings,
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

        self._capturer: AudioCapturer | None = None
        self._listen_thread: threading.Thread | None = None
        self._listening = False
        self._manual_stop_requested = False
        self._wake_detector: WakeWordDetector | None = None

        if not settings.first_run_completed and not start_minimized:
            self.open_wizard()

        if not start_minimized:
            self.position_on_active_screen()
            self.window.show()

        if settings.check_updates_on_startup:
            threading.Thread(target=self._check_updates_bg, daemon=True).start()

    def position_on_active_screen(self) -> None:
        """Position the floating window cleanly on the bottom-left of the active display."""
        screen = self.app.screenAt(self.window.pos()) or self.app.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.left() + 24
            y = geo.bottom() - self.window.height() - 24
            self.window.move(max(geo.left(), x), max(geo.top(), y))

    def show_main_window(self) -> None:
        """Show and focus the main floating window on the active display."""
        self.position_on_active_screen()
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def focus_text_input(self) -> None:
        """Show main window and focus text entry (Ctrl+Shift+Space)."""
        self.show_main_window()
        self.window.text_input.setFocus()

    def start_dictation(self) -> None:
        """Start listening to dictate directly into the active external window (Ctrl+Alt+Space)."""
        self._dictate_next = True
        self.toggle_listening()

    def _reload_runtime_from_settings(self) -> None:
        """Apply updated settings immediately to STT, TTS, VAD, and LLM backends."""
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
        self.gemini_live.stop_all()
        self.gemini_live.settings = self.settings

    def open_settings(self) -> None:
        """Open the tabbed RTL settings dialog."""
        dlg = SettingsDialog(
            settings=self.settings,
            keyring_store=self.keyring_store,
            paths=self.paths,
            db=self.db,
            parent=self.window,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            self._reload_runtime_from_settings()

    def open_activity(self) -> None:
        """Show the tool activity and audit log window."""
        if self.activity_window is None:
            self.activity_window = ActivityWindow(db=self.db, parent=self.window)
        else:
            self.activity_window.reload_audit()
        self.activity_window.show()
        self.activity_window.raise_()

    def open_wizard(self) -> None:
        """Open the voice-guided first-run setup wizard."""
        wiz = FirstRunWizard(
            settings=self.settings,
            keyring_store=self.keyring_store,
            paths=self.paths,
            speak_fn=self._speak_async,
            parent=self.window,
        )
        if wiz.exec() == FirstRunWizard.DialogCode.Accepted:
            self._reload_runtime_from_settings()

    def _on_submit_text(self) -> None:
        text = self.window.text_input.text().strip()
        if not text:
            return
        self.window.text_input.clear()
        self.submit_user_text(text)

    def submit_user_text(self, text: str) -> None:
        """Dispatch user text (typed or spoken) to confirmation dialog or AgentLoop."""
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
        if self.settings.is_live_audio_mode():
            self.gemini_live.send_text(text)
            return
        threading.Thread(target=self._run_agent_turn_bg, args=(text,), daemon=True).start()

    def _run_agent_turn_bg(self, text: str) -> None:
        reply = self.agent_loop.run_turn(text)
        if reply:
            self._speak_async(reply)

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

        threading.Thread(target=_run, daemon=True).start()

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
        if not self.stt.is_loaded():
            self.event_bus.emit(
                EventType.STT_PARTIAL,
                text="در حال بارگذاری مدل گفتار (بار اول ممکن است دانلود شود)…",
            )
        else:
            self.event_bus.emit(EventType.STT_PARTIAL, text="در حال تبدیل گفتار به متن…")

        final_text = ""
        for chunk in self.stt.transcribe_stream(pcm):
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
        """Stop TTS playback, listening, agent loop, and computer-use immediately."""
        self._listening = False
        self._manual_stop_requested = False
        if self._capturer is not None:
            self._capturer.stop()
        self.tts.stop()
        self.agent_loop.cancel()
        self.gemini_live.stop_all()
        trigger_emergency_stop()
        self.window.talk_btn.setText("صحبت")
        self.window.set_state("idle")

    def _confirm_via_dialog(self, req: ConfirmationRequest) -> bool:
        result_box: list[bool] = [False]
        done = threading.Event()

        def _show() -> None:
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

        QTimer.singleShot(0, _show)
        done.wait(timeout=req.timeout_sec + 5)
        return result_box[0]

    def _ask_via_ui(self, req: object) -> str:
        from minevoice.tools.ask_user import AskUserRequest

        assert isinstance(req, AskUserRequest)
        self.event_bus.emit(EventType.USER_MESSAGE, text=f"[پرسش] {req.question}")
        self._speak_async(req.question)
        return "تایید"

    def _handle_ui_event(self, event: AgentEvent) -> None:
        etype = event.type
        data = event.data
        if etype == EventType.STATE_CHANGED:
            state = str(data.get("state", "idle"))
            self.window.set_state(state)
            if state == "idle":
                self.window.talk_btn.setText("صحبت")
        elif etype == EventType.AUDIO_LEVEL:
            self.window.orb.set_audio_level(float(data.get("level", 0.0)))
        elif etype == EventType.STT_PARTIAL:
            self.window.partial_label.setText(str(data.get("text", "")))
        elif etype == EventType.STT_FINAL:
            self.window.partial_label.setText("")
        elif etype == EventType.USER_MESSAGE:
            self.window.transcript.add_message("user", str(data.get("text", "")))
        elif etype == EventType.AGENT_DELTA:
            self.window.transcript.append_assistant_delta(str(data.get("delta", "")))
        elif etype == EventType.AGENT_RESPONSE:
            self.window.transcript.finalize_assistant_message(str(data.get("text", "")))
        elif etype == EventType.TOOL_START:
            self.window.transcript.add_message("tool", f"در حال اجرا: {data.get('name', '')}")
        elif etype == EventType.ERROR:
            self.window.partial_label.setText("")
            err_text = str(data.get("message", "خطای نامشخص"))
            self.window.transcript.add_message("tool", f"خطا: {err_text}")
        elif etype == EventType.COMPUTER_USE_STEP and self.activity_window is not None:
            self.activity_window.append_live_step(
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
