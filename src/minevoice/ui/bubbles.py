"""Modern minimal RTL chat bubble list and sleek scrollbar styling."""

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
        outer.setContentsMargins(4, 2, 4, 2)

        self.label = QLabel(text, self)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.label.setMaximumWidth(285)

        if role == "user":
            style = (
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
                "stop:0 #0284c7, stop:1 #2563eb); "
                "color: #f8fafc; border-radius: 14px; border-bottom-right-radius: 4px; "
                "padding: 8px 12px; font-size: 12.5px;"
            )
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignRight)
            outer.addStretch(1)
        elif role == "tool":
            style = (
                "background-color: rgba(30, 41, 59, 170); color: #94a3b8; "
                "border: 1px solid rgba(148, 163, 184, 35); "
                "border-radius: 10px; padding: 5px 10px; font-size: 11.5px;"
            )
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignCenter)
        else:
            style = (
                "background-color: rgba(30, 41, 59, 220); color: #e2e8f0; "
                "border: 1px solid rgba(148, 163, 184, 45); "
                "border-radius: 14px; border-bottom-left-radius: 4px; "
                "padding: 8px 12px; font-size: 12.5px;"
            )
            outer.addStretch(1)
            outer.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignLeft)

        self.label.setStyleSheet(style)

    def set_text(self, text: str) -> None:
        """Update bubble text during streaming assistant output."""
        self.label.setText(text)


class ChatTranscriptView(QScrollArea):
    """Scrollable RTL transcript view with streaming assistant bubble and slim scrollbar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: transparent; width: 5px; margin: 2px; }"
            "QScrollBar::handle:vertical { background: rgba(148, 163, 184, 90); border-radius: 2px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )

        self._container = QWidget(self)
        self._container.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(4, 4, 4, 4)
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
