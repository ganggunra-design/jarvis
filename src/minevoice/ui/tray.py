"""System tray icon and Persian context menu for MineVoice."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

from minevoice.i18n.fa import STRINGS


class MineVoiceTray(QSystemTrayIcon):
    """System tray icon with Chat, Settings, Activity, Stop, and Exit actions."""

    def __init__(
        self,
        *,
        icon_path: Path,
        on_chat: Callable[[], None],
        on_settings: Callable[[], None],
        on_activity: Callable[[], None],
        on_stop: Callable[[], None],
        on_exit: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        icon = QIcon(str(icon_path)) if icon_path.exists() else QIcon()
        super().__init__(icon, parent)
        self.setToolTip(STRINGS["app_title"])

        menu = QMenu()
        self.action_chat = QAction(STRINGS["tray_chat"], menu)
        self.action_settings = QAction(STRINGS["tray_settings"], menu)
        self.action_activity = QAction(STRINGS["tray_activity"], menu)
        self.action_stop = QAction(STRINGS["tray_stop"], menu)
        self.action_exit = QAction(STRINGS["tray_exit"], menu)

        self.action_chat.triggered.connect(on_chat)
        self.action_settings.triggered.connect(on_settings)
        self.action_activity.triggered.connect(on_activity)
        self.action_stop.triggered.connect(on_stop)
        self.action_exit.triggered.connect(on_exit)

        menu.addAction(self.action_chat)
        menu.addAction(self.action_activity)
        menu.addAction(self.action_settings)
        menu.addSeparator()
        menu.addAction(self.action_stop)
        menu.addAction(self.action_exit)
        self.setContextMenu(menu)
