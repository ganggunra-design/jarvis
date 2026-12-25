"""Animated state-aware voice orb widget (idle, listening, thinking, speaking) with waveform."""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget


class VoiceOrb(QWidget):
    """Animated circular orb visualizing assistant state and live audio level."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(96, 96)
        self._state: str = "idle"
        self._audio_level: float = 0.0
        self._phase: float = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance_frame)
        self._timer.start(33)

    @property
    def state(self) -> str:
        """Return current orb state."""
        return self._state

    def set_state(self, state: str) -> None:
        """Set orb visual state: 'idle', 'listening', 'thinking', or 'speaking'."""
        if state in {"idle", "listening", "thinking", "speaking"}:
            self._state = state
            self.update()

    def set_audio_level(self, level: float) -> None:
        """Update normalized microphone RMS level in [0.0, 1.0]."""
        self._audio_level = max(0.0, min(1.0, float(level)))
        self.update()

    def _advance_frame(self) -> None:
        speed = {"idle": 0.04, "listening": 0.12, "thinking": 0.18, "speaking": 0.15}.get(
            self._state, 0.04
        )
        self._phase = (self._phase + speed) % (math.pi * 2)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        pulse = math.sin(self._phase) * (2.5 + self._audio_level * 8.0)
        radius = 28.0 + (pulse if self._state != "idle" else math.sin(self._phase) * 1.2)

        palette = {
            "idle": (QColor("#0ea5e9"), QColor("#0f172a")),
            "listening": (QColor("#14b8a6"), QColor("#064e3b")),
            "thinking": (QColor("#f59e0b"), QColor("#451a03")),
            "speaking": (QColor("#38bdf8"), QColor("#1e3a8a")),
        }
        accent, core = palette.get(self._state, palette["idle"])

        # Outer waveform ring
        ring_alpha = 180 if self._state != "idle" else 70
        ring_color = QColor(accent)
        ring_color.setAlpha(ring_alpha)
        pen = QPen(ring_color, 2.5 + self._audio_level * 3.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        outer_r = radius + 6.0 + self._audio_level * 6.0
        painter.drawEllipse(
            int(cx - outer_r), int(cy - outer_r), int(outer_r * 2), int(outer_r * 2)
        )

        # Core radial orb
        grad = QRadialGradient(cx - radius * 0.25, cy - radius * 0.25, radius * 1.3)
        grad.setColorAt(0.0, accent.lighter(130))
        grad.setColorAt(0.65, accent)
        grad.setColorAt(1.0, core)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))
