"""Voice-guided first-run onboarding wizard with model discovery and connection testing."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from minevoice.agent.gemini_live import resolve_gemini_api_key
from minevoice.agent.llm import test_connection_and_list_models
from minevoice.audio.capture import list_input_devices
from minevoice.audio.stt import download_stt_model
from minevoice.audio.tts import fetch_piper_voice
from minevoice.config import PROVIDERS, KeyringStore, ProviderId, Settings, save_settings
from minevoice.i18n.fa import to_ascii_digits
from minevoice.logging_setup import register_secret_for_redaction
from minevoice.paths import AppPaths


class _ModelDownloadThread(QThread):
    progress_text = Signal(str)
    finished_ok = Signal(bool, str)

    def __init__(self, model_size: str, voice_id: str, paths: AppPaths) -> None:
        super().__init__()
        self.model_size = model_size
        self.voice_id = voice_id
        self.paths = paths

    def run(self) -> None:
        try:
            download_stt_model(
                self.model_size,
                paths=self.paths,
                on_progress=self.progress_text.emit,
            )
            fetch_piper_voice(
                self.voice_id,
                self.paths.voices_dir,
                on_progress=self.progress_text.emit,
            )
            self.finished_ok.emit(True, "مدل گفتار و صدای فارسی آماده شد.")
        except Exception as exc:
            self.finished_ok.emit(False, f"خطا در دانلود مدل: {exc}")


class _ConnectionTestThread(QThread):
    completed = Signal(bool, list, str)

    def __init__(self, provider: ProviderId, base_url: str, api_key: str | None) -> None:
        super().__init__()
        self.provider = provider
        self.base_url = base_url
        self.api_key = api_key

    def run(self) -> None:
        ok, models, msg = test_connection_and_list_models(
            provider=self.provider,
            base_url=self.base_url,
            api_key=self.api_key,
        )
        self.completed.emit(ok, models, msg)


class FirstRunWizard(QDialog):
    """5-step voice-guided first-run wizard supporting zero-typing Ollama or cloud API setup."""

    STEP_PROMPTS = [
        "گام اول: میکروفون پیش‌فرض را انتخاب کنید یا بگویید بعدی.",
        "گام دوم: اندازه‌ی مدل گفتار را انتخاب کنید؛ یک برای دقیق (large-v3-turbo) یا دو برای سریع (small).",
        "گام سوم: صدای فارسی دستیار را انتخاب کنید؛ امیر، گنجی یا گیرو.",
        "گام چهارم: سرویس‌دهنده، کلید API و مدل هوش مصنوعی را انتخاب و تست کنید.",
        "گام پنجم: میان‌بر صحبت Ctrl+Space است. برای پایان بگویید تمام یا تأیید.",
    ]

    def __init__(
        self,
        *,
        settings: Settings,
        keyring_store: KeyringStore,
        paths: AppPaths,
        speak_fn: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keyring_store = keyring_store
        self.paths = paths
        self._speak_fn = speak_fn
        self._dl_thread: _ModelDownloadThread | None = None
        self._conn_thread: _ConnectionTestThread | None = None

        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("راه‌اندازی اولیه‌ی ماین‌ویس")
        self.resize(560, 420)

        root = QVBoxLayout(self)
        self.prompt_label = QLabel(self.STEP_PROMPTS[0], self)
        self.prompt_label.setWordWrap(True)
        self.prompt_label.setStyleSheet("font-size: 14px; font-weight: bold;")
        root.addWidget(self.prompt_label)

        self.stack = QStackedWidget(self)
        root.addWidget(self.stack)

        # Page 0: Mic
        p0 = QWidget(self)
        l0 = QVBoxLayout(p0)
        self.mic_combo = QComboBox(p0)
        self.mic_combo.addItem("پیش‌فرض سیستم", "")
        for dev in list_input_devices():
            self.mic_combo.addItem(dev.name, dev.name)
        l0.addWidget(QLabel("میکروفون ورودی:", p0))
        l0.addWidget(self.mic_combo)
        self.stack.addWidget(p0)

        # Page 1: STT size + download progress
        p1 = QWidget(self)
        l1 = QVBoxLayout(p1)
        self.stt_combo = QComboBox(p1)
        self.stt_combo.addItem("دقیق — large-v3-turbo (~1.6 GB)", "large-v3-turbo")
        self.stt_combo.addItem("سبک و سریع — small (~500 MB)", "small")
        self.stt_combo.addItem("متوسط — medium (~1.5 GB)", "medium")
        self.stt_combo.addItem("خیلی سبک — base (~150 MB)", "base")
        self.download_btn = QPushButton("دانلود مدل گفتار و صدا", p1)
        self.download_btn.clicked.connect(self.start_model_download)
        self.dl_progress = QProgressBar(p1)
        self.dl_status = QLabel("آماده برای دریافت", p1)
        self.dl_status.setWordWrap(True)
        live_note = QLabel(
            "نکته: اگر در گام ۴ «جمینی لایو صوتی (Gemini Live)» را انتخاب کنید، نیازی به دانلود این مدل‌ها نیست و صدا مستقیماً پردازش می‌شود.",
            p1,
        )
        live_note.setWordWrap(True)
        l1.addWidget(self.stt_combo)
        l1.addWidget(live_note)
        l1.addWidget(self.download_btn)
        l1.addWidget(self.dl_progress)
        l1.addWidget(self.dl_status)
        self.stack.addWidget(p1)

        # Page 2: TTS voice
        p2 = QWidget(self)
        l2 = QVBoxLayout(p2)
        self.voice_combo = QComboBox(p2)
        self.voice_combo.addItem("امیر (fa_IR-amir-medium)", "fa_IR-amir-medium")
        self.voice_combo.addItem("گنجی (fa_IR-ganji-medium)", "fa_IR-ganji-medium")
        self.voice_combo.addItem("گیرو (fa_IR-gyro-medium)", "fa_IR-gyro-medium")
        l2.addWidget(QLabel("صدای فارسی Piper:", p2))
        l2.addWidget(self.voice_combo)
        self.stack.addWidget(p2)

        # Page 3: Provider + base_url + API Key + editable Model selector + Test Connection
        p3 = QWidget(self)
        l3 = QFormLayout(p3)
        self.provider_combo = QComboBox(p3)
        for pid, spec in PROVIDERS.items():
            self.provider_combo.addItem(spec.label_fa, pid)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self.base_url_edit = QLineEdit(p3)
        self.api_key_edit = QLineEdit(p3)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("کلید API (برای Ollama نیازی نیست)")

        model_row = QHBoxLayout()
        self.model_combo = QComboBox(p3)
        self.model_combo.setEditable(True)
        self.test_conn_btn = QPushButton("تست و دریافت مدل‌ها", p3)
        self.test_conn_btn.clicked.connect(self._test_connection)
        model_row.addWidget(self.model_combo, stretch=1)
        model_row.addWidget(self.test_conn_btn)

        self.conn_status_label = QLabel(
            "برای مشاهده‌ی مدل‌های واقعی روی «تست و دریافت مدل‌ها» بزنید.",
            p3,
        )
        self.conn_status_label.setWordWrap(True)

        l3.addRow("سرویس‌دهنده:", self.provider_combo)
        l3.addRow("نشانی API (base_url):", self.base_url_edit)
        l3.addRow("کلید API:", self.api_key_edit)
        l3.addRow("انتخاب مدل:", model_row)
        l3.addRow("وضعیت اتصال:", self.conn_status_label)
        self.stack.addWidget(p3)

        # Page 4: Hotkey & finish
        p4 = QWidget(self)
        l4 = QVBoxLayout(p4)
        self.hotkey_edit = QLineEdit(self.settings.ptt_hotkey, p4)
        l4.addWidget(QLabel("میان‌بر فشار-و-صحبت:", p4))
        l4.addWidget(self.hotkey_edit)
        self.stack.addWidget(p4)

        nav = QHBoxLayout()
        self.prev_btn = QPushButton("قبلی", self)
        self.next_btn = QPushButton("بعدی", self)
        self.finish_btn = QPushButton("پایان و شروع", self)
        self.prev_btn.clicked.connect(self.prev_step)
        self.next_btn.clicked.connect(self.next_step)
        self.finish_btn.clicked.connect(self.finish_wizard)
        nav.addWidget(self.prev_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)
        nav.addWidget(self.finish_btn)
        root.addLayout(nav)

        self._on_provider_changed()
        self._sync_step_ui()

    def _on_provider_changed(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        spec = PROVIDERS[pid]
        self.base_url_edit.setText(spec.default_base_url)
        self._populate_models(list(spec.recommended_models), preferred=spec.default_model)

    def _populate_models(self, models: list[str], *, preferred: str = "") -> None:
        current = preferred or self.model_combo.currentText().strip()
        self.model_combo.clear()
        seen: set[str] = set()
        for m in models:
            if m and m not in seen:
                self.model_combo.addItem(m)
                seen.add(m)
        if current and current not in seen:
            self.model_combo.insertItem(0, current)
        if current:
            self.model_combo.setCurrentText(current)

    def _test_connection(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        base_url = self.base_url_edit.text().strip() or PROVIDERS[pid].default_base_url
        raw_key = (
            self.api_key_edit.text().strip()
            or self.keyring_store.get_api_key(pid)
            or resolve_gemini_api_key(self.keyring_store, pid)
        )
        self.test_conn_btn.setEnabled(False)
        self.conn_status_label.setText("در حال بررسی اتصال و دریافت فهرست مدل‌ها…")
        self._conn_thread = _ConnectionTestThread(pid, base_url, raw_key)
        self._conn_thread.completed.connect(self._on_connection_tested)
        self._conn_thread.start()

    def _on_connection_tested(self, ok: bool, models: list[str], message: str) -> None:
        self.test_conn_btn.setEnabled(True)
        color = "#15803d" if ok else "#b91c1c"
        self.conn_status_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        self.conn_status_label.setText(message)
        if models:
            self._populate_models(models)

    def _sync_step_ui(self) -> None:
        idx = self.stack.currentIndex()
        self.prompt_label.setText(self.STEP_PROMPTS[idx])
        self.prev_btn.setEnabled(idx > 0)
        self.next_btn.setVisible(idx < self.stack.count() - 1)
        self.finish_btn.setVisible(idx == self.stack.count() - 1)
        if self._speak_fn is not None:
            self._speak_fn(self.STEP_PROMPTS[idx])

    def next_step(self) -> None:
        """Advance to the next wizard step."""
        idx = self.stack.currentIndex()
        if idx < self.stack.count() - 1:
            self.stack.setCurrentIndex(idx + 1)
            self._sync_step_ui()

    def prev_step(self) -> None:
        """Return to the previous wizard step."""
        idx = self.stack.currentIndex()
        if idx > 0:
            self.stack.setCurrentIndex(idx - 1)
            self._sync_step_ui()

    def start_model_download(self) -> None:
        """Download selected STT & Piper voice models asynchronously."""
        self.download_btn.setEnabled(False)
        self.dl_progress.setRange(0, 0)
        model_size = str(self.stt_combo.currentData())
        voice_id = str(self.voice_combo.currentData())
        self._dl_thread = _ModelDownloadThread(model_size, voice_id, self.paths)
        self._dl_thread.progress_text.connect(self.dl_status.setText)
        self._dl_thread.finished_ok.connect(self._on_download_finished)
        self._dl_thread.start()

    def _on_download_finished(self, ok: bool, message: str) -> None:
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(100 if ok else 0)
        self.dl_status.setText(message)
        self.download_btn.setEnabled(True)

    def process_voice_command(self, utterance: str) -> bool:
        """Drive the wizard hands-free via voice commands ('بعدی', 'قبلی', 'اولاما', 'تمام', etc.)."""
        text = to_ascii_digits(utterance.strip().lower())
        if not text:
            return False

        step = self.stack.currentIndex()
        if any(w in text for w in ("قبلی", "بازگشت", "back")):
            self.prev_step()
            return True

        if step == 1:
            if any(w in text for w in ("2", "سبک", "small", "کوچک")):
                self.stt_combo.setCurrentIndex(1)
            elif any(w in text for w in ("1", "بزرگ", "دقیق", "turbo")):
                self.stt_combo.setCurrentIndex(0)
            if "دانلود" in text:
                self.start_model_download()
                return True
        elif step == 2:
            if "گنجی" in text or "2" in text:
                self.voice_combo.setCurrentIndex(1)
            elif "گیرو" in text or "3" in text:
                self.voice_combo.setCurrentIndex(2)
            elif "امیر" in text or "1" in text:
                self.voice_combo.setCurrentIndex(0)
        elif step == 3:
            for i in range(self.provider_combo.count()):
                pid = str(self.provider_combo.itemData(i))
                if (
                    pid in text
                    or ("اولاما" in text and pid == "ollama")
                    or ("آفلاین" in text and pid == "ollama")
                    or ("لایو" in text and pid == "gemini_live")
                    or ("جمینی" in text and "لایو" not in text and pid == "gemini")
                    or ("اوپن" in text and pid == "openai")
                ):
                    self.provider_combo.setCurrentIndex(i)
                    break

        if any(w in text for w in ("تمام", "پایان", "شروع", "تایید", "تأیید", "بله")):
            if step == self.stack.count() - 1:
                self.finish_wizard()
            else:
                self.next_step()
            return True
        if any(w in text for w in ("بعدی", "ادامه", "next")):
            self.next_step()
            return True
        return False

    def finish_wizard(self) -> None:
        """Persist wizard selections cleanly (zero typing required for Ollama)."""
        pid: ProviderId = self.provider_combo.currentData()
        spec = PROVIDERS[pid]
        self.settings.input_device = self.mic_combo.currentData() or None
        self.settings.stt_model_size = self.stt_combo.currentData()
        self.settings.piper_voice = self.voice_combo.currentData()
        self.settings.provider = pid
        self.settings.base_url = self.base_url_edit.text().strip() or spec.default_base_url
        self.settings.model_name = self.model_combo.currentText().strip() or spec.default_model
        self.settings.ptt_hotkey = self.hotkey_edit.text().strip() or "Ctrl+Space"
        self.settings.first_run_completed = True

        key_val = self.api_key_edit.text().strip()
        if key_val:
            self.keyring_store.set_api_key(pid, key_val)
            register_secret_for_redaction(key_val)

        save_settings(self.settings, self.paths)
        self.accept()
