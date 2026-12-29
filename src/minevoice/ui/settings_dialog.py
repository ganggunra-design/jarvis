"""Unified modern minimal RTL control hub: AI & Key, Audio & Downloads, Activity Log, Behavior."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from minevoice.agent.gemini_live import resolve_gemini_api_key
from minevoice.agent.llm import test_connection_and_list_models
from minevoice.audio.capture import list_input_devices, measure_microphone_level
from minevoice.audio.stt import download_stt_model
from minevoice.audio.tts import fetch_piper_voice
from minevoice.config import (
    PROFESSION_PROFILES,
    PROVIDERS,
    KeyringStore,
    ProfessionProfile,
    ProviderId,
    Settings,
    save_settings,
)
from minevoice.desktop.winapi import set_windows_autostart
from minevoice.i18n.fa import STRINGS
from minevoice.logging_setup import register_secret_for_redaction
from minevoice.paths import AppPaths
from minevoice.store.db import MineVoiceDB

_HUB_STYLESHEET = """
QDialog {
    background-color: #0b1120;
    color: #e2e8f0;
}
QLabel {
    color: #cbd5e1;
    font-size: 12.5px;
}
QListWidget#SidebarNav {
    background-color: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 14px;
    padding: 8px 6px;
    outline: none;
}
QListWidget#SidebarNav::item {
    color: #94a3b8;
    padding: 11px 12px;
    margin: 2px 0;
    border-radius: 10px;
    font-size: 13px;
}
QListWidget#SidebarNav::item:hover {
    background-color: #1e293b;
    color: #f8fafc;
}
QListWidget#SidebarNav::item:selected {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #2563eb);
    color: #ffffff;
    font-weight: bold;
}
QFrame#ContentCard {
    background-color: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 14px;
}
QLineEdit, QComboBox, QDoubleSpinBox {
    background-color: #1e293b;
    color: #f8fafc;
    border: 1px solid #334155;
    border-radius: 9px;
    padding: 7px 10px;
    min-height: 20px;
}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus {
    border-color: #38bdf8;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #0f172a;
    color: #f8fafc;
    border: 1px solid #334155;
    selection-background-color: #0284c7;
}
QPushButton {
    background-color: #1e293b;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 9px;
    padding: 7px 14px;
    font-size: 12.5px;
}
QPushButton:hover {
    background-color: #334155;
    border-color: #475569;
}
QPushButton#PrimaryBtn {
    background-color: #0ea5e9;
    color: #ffffff;
    border: none;
    font-weight: bold;
    padding: 8px 20px;
}
QPushButton#PrimaryBtn:hover {
    background-color: #0284c7;
}
QProgressBar {
    background-color: #1e293b;
    border: 1px solid #334155;
    border-radius: 6px;
    text-align: center;
    color: #f8fafc;
    height: 14px;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #14b8a6, stop:1 #0ea5e9);
    border-radius: 5px;
}
QTableWidget {
    background-color: #0b1120;
    color: #e2e8f0;
    border: 1px solid #1e293b;
    border-radius: 10px;
    gridline-color: #1e293b;
}
QHeaderView::section {
    background-color: #1e293b;
    color: #cbd5e1;
    border: none;
    padding: 6px;
    font-weight: bold;
}
QCheckBox {
    color: #cbd5e1;
    spacing: 8px;
}
"""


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


class _LocalAssetDownloadThread(QThread):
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


class SettingsDialog(QDialog):
    """Single unified modern RTL control center (Model/Key, Audio & Downloads, Activity, Safety)."""

    SECTION_INDEX = {
        "model": 0,
        "audio": 1,
        "activity": 2,
        "behavior": 3,
    }

    def __init__(
        self,
        *,
        settings: Settings,
        keyring_store: KeyringStore,
        paths: AppPaths,
        db: MineVoiceDB,
        initial_section: str = "model",
        first_run_mode: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keyring_store = keyring_store
        self.paths = paths
        self.db = db
        self._conn_thread: _SettingsConnTestThread | None = None
        self._dl_thread: _LocalAssetDownloadThread | None = None

        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("مرکز تنظیمات و کنترل ماین‌ویس")
        self.resize(740, 560)
        self.setStyleSheet(_HUB_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(12)

        # Header / optional first-run welcome strip
        header_row = QHBoxLayout()
        title_lbl = QLabel("ماین‌ویس — تنظیمات یکپارچه", self)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: bold; color: #f8fafc;")
        header_row.addWidget(title_lbl)
        header_row.addStretch(1)
        if first_run_mode or not settings.first_run_completed:
            welcome_lbl = QLabel("راه‌اندازی سریع: سرویس هوش مصنوعی و میکروفون را ذخیره کنید", self)
            welcome_lbl.setStyleSheet("color: #38bdf8; font-size: 12px;")
            header_row.addWidget(welcome_lbl)
        root.addLayout(header_row)

        # Body: slim RTL sidebar + modern content card
        body = QHBoxLayout()
        body.setSpacing(12)

        self.nav_list = QListWidget(self)
        self.nav_list.setObjectName("SidebarNav")
        self.nav_list.setFixedWidth(185)
        for label in (
            "هوش مصنوعی و مدل",
            "صدا و میکروفون",
            "گزارش فعالیت",
            "میان‌برها و ایمنی",
        ):
            self.nav_list.addItem(QListWidgetItem(label))

        content_card = QFrame(self)
        content_card.setObjectName("ContentCard")
        card_layout = QVBoxLayout(content_card)
        card_layout.setContentsMargins(18, 16, 18, 16)

        self.stack = QStackedWidget(content_card)
        card_layout.addWidget(self.stack)

        self._build_model_tab()
        self._build_audio_tab()
        self._build_activity_tab()
        self._build_behavior_tab()

        self.nav_list.currentRowChanged.connect(self._on_section_changed)

        body.addWidget(self.nav_list)
        body.addWidget(content_card, stretch=1)
        root.addLayout(body, stretch=1)

        # Footer action bar
        btn_row = QHBoxLayout()
        self.cancel_btn = QPushButton("بستن", self)
        self.save_btn = QPushButton(
            "ثبت و شروع"
            if (first_run_mode or not settings.first_run_completed)
            else "ذخیره تنظیمات",
            self,
        )
        self.save_btn.setObjectName("PrimaryBtn")
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

        self._load_values()
        self.open_section(initial_section)

    def open_section(self, name: str) -> None:
        """Switch directly to 'model', 'audio', 'activity', or 'behavior' section."""
        idx = self.SECTION_INDEX.get(name, 0)
        self.nav_list.setCurrentRow(idx)
        self.stack.setCurrentIndex(idx)

    def _on_section_changed(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
            if row == self.SECTION_INDEX["activity"]:
                self.reload_audit()

    def _build_model_tab(self) -> None:
        tab = QWidget(self.stack)
        form = QFormLayout(tab)
        form.setSpacing(11)

        self.provider_combo = QComboBox(tab)
        for pid, spec in PROVIDERS.items():
            self.provider_combo.addItem(spec.label_fa, pid)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self.base_url_edit = QLineEdit(tab)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox(tab)
        self.model_combo.setEditable(True)
        self.test_conn_btn = QPushButton("تست و دریافت مدل‌ها", tab)
        self.test_conn_btn.clicked.connect(self._test_connection)
        model_row.addWidget(self.model_combo, stretch=1)
        model_row.addWidget(self.test_conn_btn)

        self.vision_model_combo = QComboBox(tab)
        self.vision_model_combo.setEditable(True)

        self.live_voice_combo = QComboBox(tab)
        self.live_voice_combo.setEditable(True)
        for vname in ("Zephyr", "Puck", "Kore", "Fenrir", "Charon", "Aoede"):
            self.live_voice_combo.addItem(vname, vname)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit(tab)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("برای تغییر، کلید جدید وارد کنید…")
        self.toggle_key_btn = QPushButton("نمایش", tab)
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.toggled.connect(
            lambda checked: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        self.key_status_label = QLabel(tab)
        key_row.addWidget(self.api_key_edit, stretch=1)
        key_row.addWidget(self.toggle_key_btn)
        key_row.addWidget(self.key_status_label)

        self.conn_status_label = QLabel("", tab)
        self.conn_status_label.setWordWrap(True)

        form.addRow("سرویس‌دهنده:", self.provider_combo)
        form.addRow("نشانی API:", self.base_url_edit)
        form.addRow("کلید API:", key_row)
        form.addRow("مدل اصلی:", model_row)
        form.addRow("صدای Gemini Live:", self.live_voice_combo)
        form.addRow("مدل بینایی (اختیاری):", self.vision_model_combo)
        form.addRow("وضعیت اتصال:", self.conn_status_label)
        self.stack.addWidget(tab)

    def _build_audio_tab(self) -> None:
        tab = QWidget(self.stack)
        form = QFormLayout(tab)
        form.setSpacing(10)

        mic_row = QHBoxLayout()
        self.mic_combo = QComboBox(tab)
        self.mic_combo.addItem("پیش‌فرض سیستم", "")
        for dev in list_input_devices():
            self.mic_combo.addItem(dev.name, dev.name)
        self.mic_test_btn = QPushButton("تست میکروفون", tab)
        self.mic_test_btn.clicked.connect(self._test_mic)
        mic_row.addWidget(self.mic_combo, stretch=1)
        mic_row.addWidget(self.mic_test_btn)

        self.mic_level_bar = QProgressBar(tab)
        self.mic_level_bar.setRange(0, 100)

        self.stt_mode_combo = QComboBox(tab)
        self.stt_mode_combo.addItem("هوشمند (ابری سریع در صورت وجود کلید + آفلاین)", "auto")
        self.stt_mode_combo.addItem("فقط آفلاین محلی (Whisper)", "local")
        self.stt_mode_combo.addItem("فقط ابری سریع (Gemini / OpenAI)", "cloud")

        self.stt_size_combo = QComboBox(tab)
        for sz in ("large-v3-turbo", "small", "medium", "base"):
            self.stt_size_combo.addItem(sz, sz)
        self.stt_hint_label = QLabel(
            "در حالت Gemini Live صدا مستقیم پردازش می‌شود؛ در حالت عادی گزینه‌ی «هوشمند» سریع‌ترین و دقیق‌ترین تشخیص فارسی را دارد.",
            tab,
        )
        self.stt_hint_label.setWordWrap(True)
        self.stt_hint_label.setStyleSheet("color: #64748b; font-size: 11.5px;")

        self.tts_engine_combo = QComboBox(tab)
        self.tts_engine_combo.addItem("Piper محلی (آفلاین)", "piper")
        self.tts_engine_combo.addItem("Edge TTS (آنلاین)", "edge")

        self.piper_voice_combo = QComboBox(tab)
        for vid in ("fa_IR-amir-medium", "fa_IR-ganji-medium", "fa_IR-gyro-medium"):
            self.piper_voice_combo.addItem(vid, vid)

        self.tts_speed_spin = QDoubleSpinBox(tab)
        self.tts_speed_spin.setRange(0.6, 1.8)
        self.tts_speed_spin.setSingleStep(0.1)

        dl_row = QHBoxLayout()
        self.download_models_btn = QPushButton("دانلود مدل محلی گفتار و صدا", tab)
        self.download_models_btn.clicked.connect(self.start_local_model_download)
        self.dl_progress = QProgressBar(tab)
        self.dl_progress.setRange(0, 100)
        dl_row.addWidget(self.download_models_btn)
        dl_row.addWidget(self.dl_progress, stretch=1)

        self.dl_status_label = QLabel("", tab)
        self.dl_status_label.setWordWrap(True)
        self.dl_status_label.setStyleSheet("color: #94a3b8; font-size: 11.5px;")

        form.addRow("میکروفون:", mic_row)
        form.addRow("سطح صدا:", self.mic_level_bar)
        form.addRow("روش تبدیل گفتار:", self.stt_mode_combo)
        form.addRow("مدل گفتار محلی (STT):", self.stt_size_combo)
        form.addRow("", self.stt_hint_label)
        form.addRow("موتور صحبت محلی (TTS):", self.tts_engine_combo)
        form.addRow("صدای فارسی Piper:", self.piper_voice_combo)
        form.addRow("سرعت صحبت:", self.tts_speed_spin)
        form.addRow("دریافت آفلاین:", dl_row)
        form.addRow("", self.dl_status_label)
        self.stack.addWidget(tab)

    def _build_activity_tab(self) -> None:
        tab = QWidget(self.stack)
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)

        self.audit_path_label = QLabel(f"پایگاه‌داده: {self.db.db_path}", tab)
        self.audit_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.audit_path_label.setStyleSheet("color: #64748b; font-size: 11.5px;")
        layout.addWidget(self.audit_path_label)

        self.activity_table = QTableWidget(0, 5, tab)
        self.activity_table.setHorizontalHeaderLabels(["ابزار", "ریسک", "وضعیت", "ورودی", "نتیجه"])
        self.activity_table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Stretch
        )
        layout.addWidget(self.activity_table, stretch=1)

        btn_row = QHBoxLayout()
        self.refresh_audit_btn = QPushButton("بروزرسانی", tab)
        self.clear_audit_btn = QPushButton("پاک‌کردن گزارش", tab)
        self.refresh_audit_btn.clicked.connect(self.reload_audit)
        self.clear_audit_btn.clicked.connect(self.clear_audit)
        btn_row.addWidget(self.refresh_audit_btn)
        btn_row.addWidget(self.clear_audit_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        self.stack.addWidget(tab)

    def _build_behavior_tab(self) -> None:
        tab = QWidget(self.stack)
        form = QFormLayout(tab)
        form.setSpacing(11)

        self.ptt_hotkey_edit = QLineEdit(tab)
        self.dictate_hotkey_edit = QLineEdit(tab)
        self.always_listen_chk = QCheckBox("حالت همیشه‌گوش (Wake Word)", tab)

        self.profession_combo = QComboBox(tab)
        for prof_id, spec in PROFESSION_PROFILES.items():
            self.profession_combo.addItem(spec.label_fa, prof_id)

        self.safety_combo = QComboBox(tab)
        self.safety_combo.addItem(
            "اجرای مستقیم دستورهای کاربر (پیشنهادی — بدون اجازه گرفتن)", "auto"
        )
        self.safety_combo.addItem("تأیید فقط برای نصب و حذف", "danger_only")
        self.safety_combo.addItem("همیشه بپرس", "always_ask")

        self.autostart_chk = QCheckBox("اجرای خودکار هنگام ورود به ویندوز", tab)
        self.minimized_chk = QCheckBox("شروع مخفی در سینی سیستم", tab)

        form.addRow("تخصص / حرفه‌ی کاری:", self.profession_combo)
        form.addRow("میان‌بر صحبت:", self.ptt_hotkey_edit)
        form.addRow("میان‌بر دیکته:", self.dictate_hotkey_edit)
        form.addRow("", self.always_listen_chk)
        form.addRow("سطح تأیید ایمنی:", self.safety_combo)
        form.addRow("", self.autostart_chk)
        form.addRow("", self.minimized_chk)
        self.stack.addWidget(tab)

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
        self.live_voice_combo.setCurrentText(self.settings.live_voice_name or "Zephyr")
        self._refresh_key_status()

        mic_idx = self.mic_combo.findData(self.settings.input_device or "")
        if mic_idx >= 0:
            self.mic_combo.setCurrentIndex(mic_idx)
        stt_mode_idx = self.stt_mode_combo.findData(self.settings.stt_mode)
        if stt_mode_idx >= 0:
            self.stt_mode_combo.setCurrentIndex(stt_mode_idx)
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

        prof_idx = self.profession_combo.findData(self.settings.profession_profile)
        if prof_idx >= 0:
            self.profession_combo.setCurrentIndex(prof_idx)
        self.ptt_hotkey_edit.setText(self.settings.ptt_hotkey)
        self.dictate_hotkey_edit.setText(self.settings.dictate_hotkey)
        self.always_listen_chk.setChecked(self.settings.always_listen)
        saf_idx = self.safety_combo.findData(self.settings.safety_mode)
        if saf_idx >= 0:
            self.safety_combo.setCurrentIndex(saf_idx)
        self.autostart_chk.setChecked(self.settings.autostart_windows)
        self.minimized_chk.setChecked(self.settings.start_minimized)
        self.reload_audit()

    def _refresh_key_status(self) -> None:
        pid: ProviderId = self.provider_combo.currentData() or self.settings.provider
        has_key = bool(
            self.keyring_store.get_api_key(pid) or resolve_gemini_api_key(self.keyring_store, pid)
        )
        self.key_status_label.setText(STRINGS["key_saved"] if has_key else STRINGS["key_missing"])
        self.key_status_label.setStyleSheet(
            "color: #34d399; font-size: 11.5px;"
            if has_key
            else "color: #94a3b8; font-size: 11.5px;"
        )

    def _on_provider_changed(self) -> None:
        pid: ProviderId = self.provider_combo.currentData()
        spec = PROVIDERS[pid]
        self.base_url_edit.setText(spec.default_base_url)
        self._populate_models(list(spec.recommended_models), preferred=spec.default_model)
        if pid == "gemini_live":
            self.conn_status_label.setStyleSheet("color: #38bdf8;")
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
        self.conn_status_label.setStyleSheet("color: #94a3b8;")
        self.conn_status_label.setText("در حال بررسی اتصال و دریافت فهرست مدل‌ها…")
        self._conn_thread = _SettingsConnTestThread(pid, base_url, raw_key)
        self._conn_thread.completed.connect(self._on_connection_tested)
        self._conn_thread.start()

    def _on_connection_tested(self, ok: bool, models: list[str], message: str) -> None:
        self.test_conn_btn.setEnabled(True)
        color = "#34d399" if ok else "#f87171"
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

    def start_local_model_download(self) -> None:
        """Download selected local Whisper STT & Piper voice models from inside Audio tab."""
        self.download_models_btn.setEnabled(False)
        self.dl_progress.setRange(0, 0)
        model_size = str(self.stt_size_combo.currentData() or "small")
        voice_id = str(self.piper_voice_combo.currentData() or "fa_IR-amir-medium")
        self._dl_thread = _LocalAssetDownloadThread(model_size, voice_id, self.paths)
        self._dl_thread.progress_text.connect(self.dl_status_label.setText)
        self._dl_thread.finished_ok.connect(self._on_download_finished)
        self._dl_thread.start()

    def _on_download_finished(self, ok: bool, message: str) -> None:
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(100 if ok else 0)
        self.dl_status_label.setText(message)
        self.download_models_btn.setEnabled(True)

    def reload_audit(self) -> None:
        """Reload recent audit entries from SQLite."""
        entries = self.db.list_audit(limit=100)
        self.activity_table.setRowCount(len(entries))
        for row_idx, item in enumerate(entries):
            self.activity_table.setItem(row_idx, 0, QTableWidgetItem(item.tool_name))
            self.activity_table.setItem(row_idx, 1, QTableWidgetItem(item.risk))
            self.activity_table.setItem(row_idx, 2, QTableWidgetItem(item.status))
            self.activity_table.setItem(row_idx, 3, QTableWidgetItem(item.args_json[:120]))
            self.activity_table.setItem(row_idx, 4, QTableWidgetItem(item.output_summary[:180]))

    def clear_audit(self) -> None:
        """Clear audit log table in SQLite and refresh UI."""
        self.db.clear_audit()
        self.reload_audit()

    def append_live_step(self, step_name: str, detail: str, ok: bool = True) -> None:
        """Prepend a live computer-use or tool progress row."""
        self.activity_table.insertRow(0)
        self.activity_table.setItem(0, 0, QTableWidgetItem(step_name))
        self.activity_table.setItem(0, 1, QTableWidgetItem("live"))
        self.activity_table.setItem(0, 2, QTableWidgetItem("ok" if ok else "error"))
        self.activity_table.setItem(0, 3, QTableWidgetItem(""))
        self.activity_table.setItem(0, 4, QTableWidgetItem(detail[:180]))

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
        self.settings.live_voice_name = self.live_voice_combo.currentText().strip() or "Zephyr"

        new_key = self.api_key_edit.text().strip()
        if new_key:
            self.keyring_store.set_api_key(pid, new_key)
            register_secret_for_redaction(new_key)
            self.api_key_edit.clear()

        self.settings.input_device = self.mic_combo.currentData() or None
        self.settings.stt_mode = self.stt_mode_combo.currentData() or "auto"
        self.settings.stt_model_size = self.stt_size_combo.currentData()
        self.settings.tts_engine = self.tts_engine_combo.currentData()
        self.settings.piper_voice = self.piper_voice_combo.currentData()
        self.settings.tts_speed = float(self.tts_speed_spin.value())

        prof_data: ProfessionProfile = self.profession_combo.currentData() or "general"
        self.settings.profession_profile = prof_data
        self.settings.ptt_hotkey = self.ptt_hotkey_edit.text().strip() or "Ctrl+Space"
        self.settings.dictate_hotkey = self.dictate_hotkey_edit.text().strip() or "Ctrl+Alt+Space"
        self.settings.always_listen = self.always_listen_chk.isChecked()
        self.settings.safety_mode = self.safety_combo.currentData()
        self.settings.autostart_windows = self.autostart_chk.isChecked()
        self.settings.start_minimized = self.minimized_chk.isChecked()
        self.settings.first_run_completed = True

        set_windows_autostart(self.settings.autostart_windows)
        save_settings(self.settings, self.paths)
        self.accept()
