"""Application bootstrap, CLI flags, single-instance guard, and global crash handler."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from pathlib import Path

from minevoice import __version__
from minevoice.config import KeyringStore, Settings, load_settings
from minevoice.desktop.winapi import SingleInstanceMutex, enable_per_monitor_dpi_awareness
from minevoice.events import EventBus
from minevoice.i18n.fa import STRINGS
from minevoice.logging_setup import register_secret_for_redaction, setup_logging
from minevoice.paths import AppPaths, get_paths

logger = logging.getLogger("minevoice.app")


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the MineVoice CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="minevoice",
        description="MineVoice — دستیار صوتی فارسی و عامل هوشمند ویندوز",
    )
    parser.add_argument("--version", action="version", version=f"MineVoice {__version__}")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="شروع برنامه به‌صورت مخفی در سینی سیستم",
    )
    parser.add_argument("--debug", action="store_true", help="فعال‌سازی لاگ دقیق")
    parser.add_argument("--no-ui", action="store_true", help="اجرا در حالت خط فرمان بدون رابط")

    subparsers = parser.add_subparsers(dest="command")
    listen_parser = subparsers.add_parser("listen", help="حالت موقت شنیدن و تکرار صدا")
    listen_parser.add_argument("--once", action="store_true", help="فقط یک نوبت بشنو و تکرار کن")
    return parser


def install_global_excepthook(log_file: Path) -> None:
    """Install sys.excepthook so fatal unhandled errors are logged and reported cleanly."""
    previous_hook = sys.excepthook

    def _excepthook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: object,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc_value, exc_tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("Unhandled fatal exception:\n%s", details)
        message = f"{STRINGS['fatal_crash_prefix']} {log_file}"
        print(message, file=sys.stderr)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen" and "pytest" not in sys.modules:
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox

                if QApplication.instance() is not None:
                    QMessageBox.critical(None, STRINGS["app_title"], message)
            except Exception:
                pass

    sys.excepthook = _excepthook


def load_persian_fonts(paths: AppPaths) -> str | None:
    """Load bundled Vazirmatn fonts into Qt's font database and return family name."""
    from PySide6.QtGui import QFontDatabase

    fonts_dir = paths.fonts_dir
    if not fonts_dir.exists():
        return None
    loaded_family: str | None = None
    for font_path in sorted(fonts_dir.glob("Vazirmatn-*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families and loaded_family is None:
                loaded_family = families[0]
    return loaded_family


def run_application(argv: list[str] | None = None) -> int:
    """Run MineVoice in GUI, CLI (--no-ui), or subcommand mode."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    paths = get_paths()
    log_file = setup_logging(debug=args.debug, paths=paths)
    install_global_excepthook(log_file)

    settings: Settings = load_settings(paths)
    keyring_store = KeyringStore()
    existing_key = keyring_store.get_api_key(settings.provider)
    register_secret_for_redaction(existing_key)

    if args.command == "listen":
        from minevoice.audio.cli_listen import run_listen_cli

        return run_listen_cli(settings=settings, once=args.once)

    if args.no_ui:
        logger.info("MineVoice initialized in headless CLI mode (no-ui).")
        return 0

    enable_per_monitor_dpi_awareness()
    mutex = SingleInstanceMutex()
    if not mutex.acquire():
        logger.info("Another MineVoice instance is already running.")
        return 0

    try:
        return _run_qt_app(args=args, paths=paths, settings=settings, keyring_store=keyring_store)
    finally:
        mutex.release()


def _run_qt_app(
    *,
    args: argparse.Namespace,
    paths: AppPaths,
    settings: Settings,
    keyring_store: KeyringStore,
) -> int:
    """Initialize QApplication, RTL layout, Vazirmatn font, tray icon, and main window."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    qt_app = QApplication.instance()
    owns_app = qt_app is None
    if qt_app is None:
        qt_app = QApplication(sys.argv)
    qt_app.setApplicationName("MineVoice")
    qt_app.setApplicationVersion(__version__)
    qt_app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    qt_app.setQuitOnLastWindowClosed(False)

    # Secondary-instance ping via QLocalServer
    socket_name = "MineVoiceLocalInstance"
    probe = QLocalSocket()
    probe.connectToServer(socket_name)
    if probe.waitForConnected(150):
        probe.write(b"SHOW")
        probe.waitForBytesWritten(150)
        probe.disconnectFromServer()
        return 0

    QLocalServer.removeServer(socket_name)
    local_server = QLocalServer()
    local_server.listen(socket_name)

    font_family = load_persian_fonts(paths)
    if font_family:
        qt_app.setFont(QFont(font_family, 10))
    if paths.icon_file.exists():
        qt_app.setWindowIcon(QIcon(str(paths.icon_file)))

    event_bus = EventBus()

    from minevoice.ui.main_window import MineVoiceController

    controller = MineVoiceController(
        app=qt_app,
        paths=paths,
        settings=settings,
        keyring_store=keyring_store,
        event_bus=event_bus,
        start_minimized=args.minimized,
    )

    def _on_secondary_ping() -> None:
        conn = local_server.nextPendingConnection()
        if conn is not None:
            conn.readAll()
            conn.close()
        controller.show_main_window()

    local_server.newConnection.connect(_on_secondary_ping)

    if not owns_app:
        return 0
    return qt_app.exec()
