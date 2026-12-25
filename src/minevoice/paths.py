"""Centralized, test-overridable filesystem paths for MineVoice."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


def _default_data_dir() -> Path:
    """Return the platform-appropriate user data root for MineVoice."""
    env_override = os.environ.get("MINEVOICE_DATA_DIR")
    if env_override:
        return Path(env_override).expanduser().resolve()
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "MineVoice"
        return Path.home() / "AppData" / "Local" / "MineVoice"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / "MineVoice"
    return Path.home() / ".local" / "share" / "MineVoice"


def _bundle_root() -> Path:
    """Return the root directory containing bundled assets (PyInstaller or source)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    # In source layout: <repo>/src/minevoice/paths.py -> <repo>
    return Path(__file__).resolve().parents[2]


@dataclass(slots=True)
class AppPaths:
    """Resolved directories and files used by MineVoice."""

    data_dir: Path
    assets_dir: Path

    @property
    def settings_file(self) -> Path:
        """Path to atomic JSON settings file."""
        return self.data_dir / "settings.json"

    @property
    def logs_dir(self) -> Path:
        """Directory containing rotating log files."""
        return self.data_dir / "logs"

    @property
    def models_dir(self) -> Path:
        """Directory for downloaded faster-whisper / wake-word models."""
        return self.data_dir / "models"

    @property
    def browser_profile_dir(self) -> Path:
        """Persistent Playwright browser user-data directory."""
        return self.data_dir / "browser"

    @property
    def downloads_dir(self) -> Path:
        """Default staging directory for verified software downloads."""
        return self.data_dir / "downloads"

    @property
    def db_file(self) -> Path:
        """Path to SQLite database (history, FTS5 facts, reminders, audit)."""
        return self.data_dir / "minevoice.db"

    @property
    def fonts_dir(self) -> Path:
        """Bundled Vazirmatn fonts directory."""
        return self.assets_dir / "fonts"

    @property
    def voices_dir(self) -> Path:
        """Bundled or downloaded Piper fa_IR voice directory."""
        bundled = self.assets_dir / "voices"
        if bundled.exists() and any(bundled.glob("*.onnx")):
            return bundled
        return self.data_dir / "voices"

    @property
    def icon_file(self) -> Path:
        """Bundled application icon file."""
        return self.assets_dir / "icon.ico"

    @property
    def logo_file(self) -> Path:
        """Bundled PNG logo file."""
        return self.assets_dir / "logo.png"

    def ensure_dirs(self) -> None:
        """Create required runtime directories if they do not exist."""
        for directory in (
            self.data_dir,
            self.logs_dir,
            self.models_dir,
            self.browser_profile_dir,
            self.downloads_dir,
            self.data_dir / "voices",
        ):
            directory.mkdir(parents=True, exist_ok=True)


_OVERRIDE_PATHS: AppPaths | None = None


def set_paths_override(paths: AppPaths | None) -> None:
    """Override application paths (used by automated tests)."""
    global _OVERRIDE_PATHS
    _OVERRIDE_PATHS = paths


def get_paths() -> AppPaths:
    """Return active AppPaths instance, creating runtime directories on demand."""
    if _OVERRIDE_PATHS is not None:
        _OVERRIDE_PATHS.ensure_dirs()
        return _OVERRIDE_PATHS
    bundle = _bundle_root()
    assets_dir = bundle / "assets"
    paths = AppPaths(data_dir=_default_data_dir(), assets_dir=assets_dir)
    paths.ensure_dirs()
    return paths
