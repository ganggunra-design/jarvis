"""Tabbed RTL settings dialog: Model & Key (keyring + live model fetch), Audio, Behavior."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from minevoice.agent.gemini_live import resolve_gemini_api_key
from minevoice.agent.llm import test_connection_and_list_models
from minevoice.audio.capture import list_input_devices, measure_microphone_level
from minevoice.config import (
    PROVIDERS,
    KeyringStore,
    ProviderId,
    Settings,
    save_settings,
)
from minevoice.desktop.winapi import set_windows_autostart
from minevoice.i18n.fa import STRINGS
from minevoice.logging_setup import register_secret_for_redaction
from minevoice.paths import AppPaths
from minevoice.store.db import MineVoiceDB


class _SettingsConnTestThread(QThread):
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


class SettingsDialog(QDialog):
    """Tabbed RTL settings dialog persisting to settings.json and Windows Credential Manager."""

    def __init__(
        self,
        *,
        settings: Settings,
        keyring_store: KeyringStore,
        paths: AppPaths,
        db: MineVoiceDB,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keyring_store = keyring_store
        self.paths = paths
        self.db = db
        self._conn_thread: _SettingsConnTestThread | None = None

        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("تنظیمات ماین‌ویس")
        self.resize(580, 500)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs)

        self._build_model_tab()
        self._build_audio_tab()
        self._build_behavior_tab()

        btn_row = QHBoxLayout()
        self.save_btn = QPushButton("ذخیره", self)
        self.cancel_btn = QPushButton("انصراف", self)
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        self._load_values()

    def _build_model_tab(self) -> None:
        tab = QWidget(self)
        form = QFormLayout(tab)

        self.provider_combo = QComboBox(tab)
        for pid, spec in PROVIDERS.items():
            self.provider_combo.addItem(spec.label_fa, pid)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self.base_url_edit = QLineEdit(tab)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox(tab)
        self.model_combo.setEditable(True)
        self.test_conn_btn = QPushButton("تست اتصال و دریافت مدل‌ها", tab)
        self.test_conn_btn.clicked.connect(self._test_connection)
        model_row.addWidget(self.model_combo, stretch=1)
        model_row.addWidget(self.test_conn_btn)

        self.vision_model_combo = QComboBox(tab)
        self.vision_model_combo.setEditable(True)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit(tab)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("برای تغییر، کلید جدید وارد کنید…")
        self.key_status_label = QLabel(tab)
        key_row.addWidget(self.api_key_edit)
        key_row.addWidget(self.key_status_label)

        self.conn_status_label = QLabel("", tab)
        self.conn_status_label.setWordWrap(True)

        form.addRow("سرویس‌دهنده:", self.provider_combo)
        form.addRow("نشانی پایه (base_url):", self.base_url_edit)
        form.addRow("کلید API (در Credential Manager):", key_row)
        form.addRow("مدل اصلی:", model_row)
        form.addRow("مدل بینایی (اختیاری):", self.vision_model_combo)
        form.addRow("وضعیت اتصال:", self.conn_status_label)
        self.tabs.addTab(tab, "مدل و کلید")

    def _build_audio_tab(self) -> None:
        tab = QWidget(self)
        form = QFormLayout(tab)

        mic_row = QHBoxLayout()
        self.mic_combo = QComboBox(tab)
        self.mic_combo.addItem("پیش‌فرض سیستم", "")
        for dev in list_input_devices():
            self.mic_combo.addItem(dev.name, dev.name)
        self.mic_test_btn = QPushButton("تست میکروفون", tab)
        self.mic_test_btn.clicked.connect(self._test_mic)
        mic_row.addWidget(self.mic_combo)
        mic_row.addWidget(self.mic_test_btn)

        self.mic_level_bar = QProgressBar(tab)
        self.mic_level_bar.setRange(0, 100)

        self.stt_size_combo = QComboBox(tab)
        for sz in ("large-v3-turbo", "small", "medium", "base"):
            self.stt_size_combo.addItem(sz, sz)
        self.stt_hint_label = QLabel(
            "نکته: اگر زمان رونویسی روی CPU بیش از ۱ ثانیه شد، گزینه‌ی سبک‌تر «small» را انتخاب کنید.",
            tab,
        )
        self.stt_hint_label.setWordWrap(True)

        self.tts_engine_combo = QComboBox(tab)
        self.tts_engine_combo.addItem("Piper محلی (آفلاین)", "piper")
        self.tts_engine_combo.addItem("Edge TTS (آنلاین)", "edge")

        self.piper_voice_combo = QComboBox(tab)
        for vid in ("fa_IR-amir-medium", "fa_IR-ganji-medium", "fa_IR-gyro-medium"):
            self.piper_voice_combo.addItem(vid, vid)

        self.tts_speed_spin = QDoubleSpinBox(tab)
        self.tts_speed_spin.setRange(0.6, 1.8)
        self.tts_speed_spin.setSingleStep(0.1)

        form.addRow("میکروفون:", mic_row)
        form.addRow("سطح صدا:", self.mic_level_bar)
        form.addRow("اندازه‌ی مدل گفتار:", self.stt_size_combo)
        form.addRow("", self.stt_hint_label)
        form.addRow("موتور صحبت (TTS):", self.tts_engine_combo)
        form.addRow("صدای فارسی Piper:", self.piper_voice_combo)
        form.addRow("سرعت صحبت:", self.tts_speed_spin)
        self.tabs.addTab(tab, "صدا")

    def _build_behavior_tab(self) -> None:
        tab = QWidget(self)
        form = QFormLayout(tab)

        self.ptt_hotkey_edit = QLineEdit(tab)
        self.dictate_hotkey_edit = QLineEdit(tab)
        self.always_listen_chk = QCheckBox("حالت همیشه‌گوش (Wake Word)", tab)

        self.safety_combo = QComboBox(tab)
        self.safety_combo.addItem("فقط کارهای خطرناک (پیشنهادی)", "danger_only")
        self.safety_combo.addItem("همیشه بپرس", "always_ask")
        self.safety_combo.addItem("خودکار (فهرست سیاه همچنان مسدود است)", "auto")

        self.autostart_chk = QCheckBox("اجرای خودکار هنگام ورود به ویندوز", tab)
        self.minimized_chk = QCheckBox("شروع مخفی در سینی سیستم", tab)

        audit_row = QHBoxLayout()
        self.audit_path_label = QLabel(str(self.paths.db_file), tab)
        self.clear_audit_btn = QPushButton("پاک‌کردن گزارش فعالیت", tab)
        self.clear_audit_btn.clicked.connect(self._clear_audit)
        audit_row.addWidget(self.audit_path_label)
        audit_row.addWidget(self.clear_audit_btn)

        form.addRow("میان‌بر صحبت:", self.ptt_hotkey_edit)
        form.addRow("میان‌بر دیکته:", self.dictate_hotkey_edit)
        form.addRow("", self.always_listen_chk)
        form.addRow("سطح تأیید ایمنی:", self.safety_combo)
        form.addRow("", self.autostart_chk)
        form.addRow("", self.minimized_chk)
        form.addRow("گزارش فعالیت:", audit_row)
        self.tabs.addTab(tab, "رفتار و ایمنی")

    def _populate_models(
        self, models: list[str], *, preferred: str = "", vision_preferred: str | None = None
    ) -> None:
        cur_main = preferred or self.model_combo.currentText().strip()
        cur_vision = (
            vision_preferred
            if vision_preferred is not None
            else self.vision_model_combo.currentText().strip()
        )
        self.model_combo.clear()
        self.vision_model_combo.clear()
        self.vision_model_combo.addItem("")

        seen: set[str] = set()
        for m in models:
            if m and m not in seen:
                self.model_combo.addItem(m)
                self.vision_model_combo.addItem(m)
                seen.add(m)
        if cur_main and cur_main not in seen:
            self.model_combo.insertItem(0, cur_main)
        if cur_main:
            self.model_combo.setCurrentText(cur_main)
        if cur_vision and cur_vision not in seen:
            self.vision_model_combo.insertItem(1, cur_vision)
        self.vision_model_combo.setCurrentText(cur_vision)

    def _load_values(self) -> None:
        self.provider_combo.blockSignals(True)
        idx = self.provider_combo.findData(self.settings.provider)
        if idx >= 0:
            self.provider_combo.setCurrentIndex(idx)
        self.provider_combo.blockSignals(False)

        spec = PROVIDERS[self.settings.provider]
        self.base_url_edit.setText(self.settings.base_url or spec.default_base_url)
        self._populate_models(
            list(spec.recommended_models),
            preferred=self.settings.model_name or spec.default_model,
            vision_preferred=self.settings.vision_model_name,
        )
        self._refresh_key_status()

        mic_idx = self.mic_combo.findData(self.settings.input_device or "")
        if mic_idx >= 0:
            self.mic_combo.setCurrentIndex(mic_idx)
        stt_idx = self.stt_size_combo.findData(self.settings.stt_model_size)
        if stt_idx >= 0:
            self.stt_size_combo.setCurrentIndex(stt_idx)
        tts_idx = self.tts_engine_combo.findData(self.settings.tts_engine)
        if tts_idx >= 0:
            self.tts_engine_combo.setCurrentIndex(tts_idx)
        pv_idx = self.piper_voice_combo.findData(self.settings.piper_voice)
        if pv_idx >= 0:
            self.piper_voice_combo.setCurrentIndex(pv_idx)
        self.tts_speed_spin.setValue(self.settings.tts_speed)

        self.ptt_hotkey_edit.setText(self.settings.ptt_hotkey)
        self.dictate_hotkey_edit.setText(self.settings.dictate_hotkey)
        self.always_listen_chk.setChecked(self.settings.always_listen)
        saf_idx = self.safety_combo.findData(self.settings.safety_mode)
        if saf_idx >= 0:
            self.safety_combo.setCurrentIndex(saf_idx)
        self.autostart_chk.setChecked(self.settings.autostart_windows)
        self.minimized_chk.setChecked(self.settings.start_minimized)

    def _refresh_key_status(self) -> None:
        pid: ProviderId = self.provider_combo.currentData() or self.settings.provider
        has_key = bool(
            self.keyring_store.get_api_key(pid) or resolve_gemini_api_key(self.keyring_store, pid)
        )
        self.key_status_label.setText(STRINGS["key_saved"] if has_key else STRINGS["key_missing"])

    def _on_provider_changed(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        spec = PROVIDERS[pid]
        self.base_url_edit.setText(spec.default_base_url)
        self._populate_models(list(spec.recommended_models), preferred=spec.default_model)
        if pid == "gemini_live":
            self.conn_status_label.setStyleSheet("color: #0284c7;")
            self.conn_status_label.setText(
                "در حالت جمینی لایو صوتی، صدا مستقیماً ارسال و پخش می‌شود و نیازی به Whisper/Piper نیست."
            )
        else:
            self.conn_status_label.setStyleSheet("")
            self.conn_status_label.setText("")
        self._refresh_key_status()

    def _test_connection(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        base_url = self.base_url_edit.text().strip() or PROVIDERS[pid].default_base_url
        raw_key = (
            self.api_key_edit.text().strip()
            or self.keyring_store.get_api_key(pid)
            or resolve_gemini_api_key(self.keyring_store, pid)
        )
        self.test_conn_btn.setEnabled(False)
        self.conn_status_label.setStyleSheet("")
        self.conn_status_label.setText("در حال بررسی اتصال و دریافت فهرست مدل‌ها…")
        self._conn_thread = _SettingsConnTestThread(pid, base_url, raw_key)
        self._conn_thread.completed.connect(self._on_connection_tested)
        self._conn_thread.start()

    def _on_connection_tested(self, ok: bool, models: list[str], message: str) -> None:
        self.test_conn_btn.setEnabled(True)
        color = "#15803d" if ok else "#b91c1c"
        self.conn_status_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        self.conn_status_label.setText(message)
        if models:
            self._populate_models(models)

    def _test_mic(self) -> None:
        try:
            lvl = measure_microphone_level(
                device_name=self.mic_combo.currentData() or None, duration_sec=0.35
            )
            self.mic_level_bar.setValue(int(lvl * 100))
        except Exception:
            self.mic_level_bar.setValue(0)

    def _clear_audit(self) -> None:
        self.db.clear_audit()

    def _on_save(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        self.settings.provider = pid
        self.settings.base_url = (
            self.base_url_edit.text().strip() or PROVIDERS[pid].default_base_url
        )
        self.settings.model_name = (
            self.model_combo.currentText().strip() or PROVIDERS[pid].default_model
        )
        self.settings.vision_model_name = self.vision_model_combo.currentText().strip()

        new_key = self.api_key_edit.text().strip()
        if new_key:
            self.keyring_store.set_api_key(pid, new_key)
            register_secret_for_redaction(new_key)
            self.api_key_edit.clear()

        self.settings.input_device = self.mic_combo.currentData() or None
        self.settings.stt_model_size = self.stt_size_combo.currentData()
        self.settings.tts_engine = self.tts_engine_combo.currentData()
        self.settings.piper_voice = self.piper_voice_combo.currentData()
        self.settings.tts_speed = float(self.tts_speed_spin.value())

        self.settings.ptt_hotkey = self.ptt_hotkey_edit.text().strip() or "Ctrl+Space"
        self.settings.dictate_hotkey = self.dictate_hotkey_edit.text().strip() or "Ctrl+Alt+Space"
        self.settings.always_listen = self.always_listen_chk.isChecked()
        self.settings.safety_mode = self.safety_combo.currentData()
        self.settings.autostart_windows = self.autostart_chk.isChecked()
        self.settings.start_minimized = self.minimized_chk.isChecked()

        set_windows_autostart(self.settings.autostart_windows)
        save_settings(self.settings, self.paths)
        self.accept()
