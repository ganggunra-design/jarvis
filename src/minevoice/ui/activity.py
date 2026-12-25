"""Activity and audit log viewer window showing every tool call and computer-use step."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from minevoice.store.db import MineVoiceDB


class ActivityWindow(QDialog):
    """RTL dialog displaying tool audit log and live computer-use activity steps."""

    def __init__(self, *, db: MineVoiceDB, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("گزارش فعالیت ماین‌ویس")
        self.resize(720, 440)

        layout = QVBoxLayout(self)

        path_label = QLabel(f"مسیر پایگاه‌داده‌ی گزارش: {db.db_path}", self)
        path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(path_label)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(["ابزار", "ریسک", "وضعیت", "ورودی", "نتیجه"])
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        btn_row = QHBoxLayout()
        self.refresh_btn = QPushButton("بروزرسانی", self)
        self.clear_btn = QPushButton("پاک‌کردن گزارش", self)
        self.refresh_btn.clicked.connect(self.reload_audit)
        self.clear_btn.clicked.connect(self.clear_audit)
        btn_row.addWidget(self.refresh_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.reload_audit()

    def reload_audit(self) -> None:
        """Reload recent audit entries from SQLite."""
        entries = self.db.list_audit(limit=100)
        self.table.setRowCount(len(entries))
        for row_idx, item in enumerate(entries):
            self.table.setItem(row_idx, 0, QTableWidgetItem(item.tool_name))
            self.table.setItem(row_idx, 1, QTableWidgetItem(item.risk))
            self.table.setItem(row_idx, 2, QTableWidgetItem(item.status))
            self.table.setItem(row_idx, 3, QTableWidgetItem(item.args_json[:120]))
            self.table.setItem(row_idx, 4, QTableWidgetItem(item.output_summary[:180]))

    def clear_audit(self) -> None:
        """Clear audit log table in SQLite and refresh UI."""
        self.db.clear_audit()
        self.reload_audit()

    def append_live_step(self, step_name: str, detail: str, ok: bool = True) -> None:
        """Prepend a live computer-use or tool progress row."""
        self.table.insertRow(0)
        self.table.setItem(0, 0, QTableWidgetItem(step_name))
        self.table.setItem(0, 1, QTableWidgetItem("live"))
        self.table.setItem(0, 2, QTableWidgetItem("ok" if ok else "error"))
        self.table.setItem(0, 3, QTableWidgetItem(""))
        self.table.setItem(0, 4, QTableWidgetItem(detail[:180]))
