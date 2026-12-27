"""Modern luminous animated VoiceOrb widget with state-specific orbital and wave animations."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget


class VoiceOrb(QWidget):
    """Animated circular orb with glowing aura, orbital rings, and live audio reactivity."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, size: int = 124) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._state: str = "idle"
        self._audio_level: float = 0.0
        self._smooth_level: float = 0.0
        self._phase: float = 0.0
        self._ripple_phase: float = 0.0
        self._hovered: bool = False
        self._press_pos: QPointF | None = None

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance_frame)
        self._timer.start(16)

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

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            delta = (event.globalPosition() - self._press_pos).manhattanLength()
            self._press_pos = None
            if delta < 6.0 and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def _advance_frame(self) -> None:
        speed = {
            "idle": 0.025,
            "listening": 0.075,
            "thinking": 0.105,
            "speaking": 0.085,
        }.get(self._state, 0.025)
        self._phase = (self._phase + speed) % (math.pi * 200.0)
        self._ripple_phase = (self._ripple_phase + 0.018) % 1.0
        # Exponential smoothing keeps audio-reactive radius fluid
        self._smooth_level += (self._audio_level - self._smooth_level) * 0.25
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        cx = w / 2.0
        cy = h / 2.0
        min_dim = min(w, h)

        palettes = {
            "idle": (QColor("#38bdf8"), QColor("#6366f1"), QColor("#0b1120")),
            "listening": (QColor("#2dd4bf"), QColor("#0ea5e9"), QColor("#042f2e")),
            "thinking": (QColor("#a855f7"), QColor("#f59e0b"), QColor("#1e1b4b")),
            "speaking": (QColor("#38bdf8"), QColor("#818cf8"), QColor("#0f172a")),
        }
        primary, secondary, deep_core = palettes.get(self._state, palettes["idle"])

        hover_boost = 2.0 if self._hovered else 0.0
        lvl = self._smooth_level
        base_r = min_dim * 0.275
        breath = math.sin(self._phase) * (1.5 if self._state == "idle" else 2.8)
        audio_expand = lvl * (min_dim * 0.075) if self._state in {"listening", "speaking"} else 0.0
        core_r = base_r + breath + audio_expand + hover_boost * 0.6

        # 1. Soft ambient outer glow halo
        halo_r = core_r * (1.72 if self._state != "idle" else 1.52)
        halo_grad = QRadialGradient(cx, cy, halo_r)
        glow_c1 = QColor(primary)
        glow_c1.setAlpha(95 if self._state != "idle" else (65 if self._hovered else 45))
        glow_c2 = QColor(secondary)
        glow_c2.setAlpha(30 if self._state != "idle" else 12)
        halo_grad.setColorAt(0.25, glow_c1)
        halo_grad.setColorAt(0.65, glow_c2)
        halo_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo_grad)
        painter.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # 2. Listening / Speaking expanding concentric sonar ripples
        if self._state in {"listening", "speaking"}:
            for idx in range(2):
                prog = (self._ripple_phase + idx * 0.5) % 1.0
                r_rip = core_r + 4.0 + prog * (min_dim * 0.21 + lvl * 8.0)
                alpha = int((1.0 - prog) * (155 + lvl * 80))
                rip_color = QColor(primary if idx == 0 else secondary)
                rip_color.setAlpha(max(0, min(255, alpha)))
                painter.setPen(QPen(rip_color, 1.8))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), r_rip, r_rip)

        # 3. Harmonic wave halo ring around core (dynamic points during active states)
        if self._state in {"listening", "speaking", "thinking"}:
            wave_path = QPainterPath()
            steps = 72
            amp = 2.2 + lvl * 6.5 if self._state in {"listening", "speaking"} else 1.8
            ring_r = core_r + 7.5
            for i in range(steps + 1):
                theta = (i / steps) * math.pi * 2.0
                harmonic = math.sin(theta * 5.0 + self._phase * 2.2) * amp * 0.55
                harmonic += math.cos(theta * 3.0 - self._phase * 1.6) * amp * 0.45
                rr = ring_r + harmonic
                px = cx + math.cos(theta) * rr
                py = cy + math.sin(theta) * rr
                if i == 0:
                    wave_path.moveTo(px, py)
                else:
                    wave_path.lineTo(px, py)
            wave_color = QColor(primary)
            wave_color.setAlpha(185)
            painter.setPen(QPen(wave_color, 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(wave_path)

        # 4. Rotating gradient orbital arc (all states, faster & brighter in thinking/listening)
        orbit_r = core_r + 5.0
        orbit_rect = QRectF(cx - orbit_r, cy - orbit_r, orbit_r * 2.0, orbit_r * 2.0)
        angle_deg = (
            math.degrees(self._phase) * (2.6 if self._state == "thinking" else 1.2)
        ) % 360.0
        conical = QConicalGradient(cx, cy, -angle_deg)
        c_head = QColor(primary)
        c_head.setAlpha(230 if self._state != "idle" else 145)
        c_mid = QColor(secondary)
        c_mid.setAlpha(140 if self._state != "idle" else 55)
        conical.setColorAt(0.0, c_head)
        conical.setColorAt(0.35, c_mid)
        conical.setColorAt(0.75, QColor(0, 0, 0, 0))
        conical.setColorAt(1.0, c_head)

        painter.setPen(
            QPen(
                conical,
                2.6 if self._state != "idle" else 1.8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(orbit_rect)

        # Thinking counter-orbiting luminous nodes
        if self._state == "thinking":
            for dot_idx in range(3):
                theta = -self._phase * 2.1 + dot_idx * (math.pi * 2.0 / 3.0)
                dot_r = orbit_r + 4.5
                dx = cx + math.cos(theta) * dot_r
                dy = cy + math.sin(theta) * dot_r
                dot_col = QColor(secondary if dot_idx % 2 else primary)
                dot_col.setAlpha(220)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(dot_col)
                painter.drawEllipse(QPointF(dx, dy), 3.2, 3.2)

        # 5. Deep glassmorphic luminous core sphere
        core_grad = QRadialGradient(cx - core_r * 0.28, cy - core_r * 0.3, core_r * 1.35)
        highlight = QColor(primary).lighter(145)
        core_grad.setColorAt(0.0, highlight)
        core_grad.setColorAt(0.48, primary)
        core_grad.setColorAt(0.84, secondary)
        core_grad.setColorAt(1.0, deep_core)

        painter.setPen(QPen(QColor(255, 255, 255, 65 if self._hovered else 38), 1.2))
        painter.setBrush(core_grad)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # 6. Specular glass reflection crescent inside orb
        spec_grad = QRadialGradient(cx - core_r * 0.32, cy - core_r * 0.36, core_r * 0.72)
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 110))
        spec_grad.setColorAt(0.55, QColor(255, 255, 255, 22))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(spec_grad)
        painter.drawEllipse(
            QPointF(cx - core_r * 0.14, cy - core_r * 0.18), core_r * 0.65, core_r * 0.5
        )

        # 7. Subtle animated waveform glyph inside center of the orb
        bar_count = 5
        bar_spacing = core_r * 0.23
        bar_base_x = cx - ((bar_count - 1) * bar_spacing) / 2.0
        glyph_color = QColor(248, 250, 252, 225)
        painter.setPen(QPen(glyph_color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for idx in range(bar_count):
            bx = bar_base_x + idx * bar_spacing
            if self._state == "idle":
                bh = core_r * (0.14 + 0.08 * math.sin(self._phase + idx * 0.8))
            elif self._state == "thinking":
                bh = core_r * (0.12 + 0.16 * abs(math.sin(self._phase * 2.4 + idx * 0.9)))
            else:
                amp_bar = 0.2 + lvl * 0.38
                bh = core_r * (0.12 + amp_bar * abs(math.sin(self._phase * 2.8 + idx * 1.1)))
            painter.drawLine(QPointF(bx, cy - bh), QPointF(bx, cy + bh))
