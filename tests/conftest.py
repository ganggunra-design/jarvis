"""Shared pytest fixtures for MineVoice tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from minevoice.paths import AppPaths, set_paths_override


def qt_available() -> bool:
    """Return True if PySide6 QtWidgets can load on this machine."""
    try:
        from PySide6.QtWidgets import QApplication  # noqa: F401

        return True
    except Exception:
        return False


@pytest.fixture()
def isolated_paths(tmp_path: Path) -> Iterator[AppPaths]:
    """Provide isolated temporary AppPaths for tests and restore on teardown."""
    repo_assets = Path(__file__).resolve().parents[1] / "assets"
    paths = AppPaths(data_dir=tmp_path / "minevoice_data", assets_dir=repo_assets)
    paths.ensure_dirs()
    set_paths_override(paths)
    try:
        yield paths
    finally:
        set_paths_override(None)
