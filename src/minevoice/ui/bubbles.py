"""RTL Persian chat bubble list and live partial STT caption display."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class ChatBubble(QFrame):
    """Single RTL message bubble for user, assistant, or tool status."""

    def __init__(self, role: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.role = role
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 3, 6, 3)

        self.label = QLabel(text, self)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.label.setMaximumWidth(320)

        if role == "user":
            bg = "#0284c7"
            fg = "#f8fafc"
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignRight)
            outer.addStretch(1)
        elif role == "tool":
            bg = "#1e293b"
            fg = "#94a3b8"
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignCenter)
        else:
            bg = "#1e293b"
            fg = "#e2e8f0"
            outer.addStretch(1)
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignLeft)

        self.label.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border-radius: 12px; "
            "padding: 8px 12px; font-size: 13px;"
        )

    def set_text(self, text: str) -> None:
        """Update bubble text during streaming assistant output."""
        self.label.setText(text)


class ChatTranscriptView(QScrollArea):
    """Scrollable RTL transcript view with streaming assistant bubble and live partial STT."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("background: transparent;")

        self._container = QWidget(self)
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(6, 6, 6, 6)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self.setWidget(self._container)

        self._streaming_bubble: ChatBubble | None = None
        self._stream_buffer: str = ""
        self._bubbles: list[ChatBubble] = []

    def add_message(self, role: str, text: str) -> ChatBubble:
        """Append a complete chat bubble and scroll to bottom."""
        self._streaming_bubble = None
        self._stream_buffer = ""
        bubble = ChatBubble(role=role, text=text, parent=self._container)
        self._bubbles.append(bubble)
        # Insert before trailing stretch
        self._layout.insertWidget(self._layout.count() - 1, bubble)
        self._scroll_to_bottom()
        return bubble

    def append_assistant_delta(self, delta: str) -> None:
        """Append streamed token delta into the active assistant bubble."""
        self._stream_buffer += delta
        if self._streaming_bubble is None:
            self._streaming_bubble = ChatBubble(
                role="assistant", text=self._stream_buffer, parent=self._container
            )
            self._bubbles.append(self._streaming_bubble)
            self._layout.insertWidget(self._layout.count() - 1, self._streaming_bubble)
        else:
            self._streaming_bubble.set_text(self._stream_buffer)
        self._scroll_to_bottom()

    def finalize_assistant_message(self, full_text: str) -> None:
        """Finalize streamed assistant message with complete text."""
        if self._streaming_bubble is not None:
            self._streaming_bubble.set_text(full_text)
            self._streaming_bubble = None
            self._stream_buffer = ""
        elif full_text:
            self.add_message("assistant", full_text)
        self._scroll_to_bottom()

    def bubble_count(self) -> int:
        """Return count of rendered chat bubbles."""
        return len(self._bubbles)

    def _scroll_to_bottom(self) -> None:
        QTimer.singleShot(
            10,
            lambda: self.verticalScrollBar().setValue(self.verticalScrollBar().maximum()),
        )
