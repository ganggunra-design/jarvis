"""Sleek dark RTL confirmation dialog supporting voice ('بله'/'لغو') or click with 30s timeout."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from minevoice.i18n.fa import STRINGS, to_persian_digits
from minevoice.safety import RiskLevel, parse_voice_confirmation


class ConfirmActionDialog(QDialog):
    """RTL dialog allowing voice ('بله'/'لغو') or optional click confirmation with 30s timeout."""

    def __init__(
        self,
        *,
        action: str,
        details: str,
        risk: RiskLevel,
        timeout_sec: int = 30,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle(STRINGS["confirm_title"])
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(450, 300)
        self._remaining = max(5, int(timeout_sec))
        self.setStyleSheet(
            "QDialog { background-color: #0b1120; color: #f8fafc; }"
            "QLabel { color: #cbd5e1; }"
            "QPlainTextEdit { background-color: #0f172a; color: #e2e8f0; border: 1px solid #334155; border-radius: 10px; padding: 8px; }"
            "QPushButton { background-color: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 9px; padding: 8px 16px; }"
            "QPushButton:hover { background-color: #334155; }"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        risk_labels = {
            "read": ("کم‌خطر (خواندنی)", "#38bdf8"),
            "write": ("تغییردهنده", "#f59e0b"),
            "danger": ("حساس / خطرناک", "#f87171"),
        }
        risk_fa, risk_color = risk_labels.get(risk, ("حساس", "#f87171"))

        self.risk_label = QLabel(f"سطح ریسک: {risk_fa}", self)
        self.risk_label.setStyleSheet(f"color: {risk_color}; font-weight: bold;")
        layout.addWidget(self.risk_label)

        self.action_label = QLabel(f"اقدام: {action}", self)
        self.action_label.setWordWrap(True)
        self.action_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        layout.addWidget(self.action_label)

        self.details_box = QPlainTextEdit(details, self)
        self.details_box.setReadOnly(True)
        self.details_box.setMaximumHeight(95)
        layout.addWidget(self.details_box)

        self.voice_hint = QLabel(STRINGS["confirm_voice_hint"], self)
        self.voice_hint.setWordWrap(True)
        layout.addWidget(self.voice_hint)

        self.countdown_label = QLabel(self)
        self.countdown_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        layout.addWidget(self.countdown_label)

        btn_row = QHBoxLayout()
        self.accept_btn = QPushButton(STRINGS["confirm_accept"], self)
        self.accept_btn.setStyleSheet(
            "background-color: #0ea5e9; color: #ffffff; border: none; font-weight: bold;"
        )
        self.reject_btn = QPushButton(STRINGS["confirm_reject"], self)
        self.accept_btn.clicked.connect(self.accept)
        self.reject_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.accept_btn)
        btn_row.addWidget(self.reject_btn)
        layout.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._update_countdown()
        self._timer.start(1000)

    def _update_countdown(self) -> None:
        self.countdown_label.setText(
            f"لغو خودکار تا {to_persian_digits(self._remaining)} ثانیه‌ی دیگر"
        )

    def _tick(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            self._timer.stop()
            self.reject()
            return
        self._update_countdown()

    def handle_voice_utterance(self, utterance: str) -> bool | None:
        """Accept or reject dialog automatically from spoken Persian confirmation."""
        parsed = parse_voice_confirmation(utterance)
        if parsed is True:
            self._timer.stop()
            self.accept()
            return True
        if parsed is False:
            self._timer.stop()
            self.reject()
            return False
        return None
