"""Module entry point for `minevoice` CLI and `python -m minevoice`."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path


def _configure_frozen_runtime() -> None:
    """Register PyInstaller DLL directories and CA bundle before heavy imports."""
    if not getattr(sys, "frozen", False):
        return
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    base = Path(meipass)
    dll_dirs = [
        base,
        base / "_sounddevice_data" / "portaudio-binaries",
        base / "ctranslate2",
        base / "av.libs",
        base / "nvidia" / "cublas" / "bin",
        base / "nvidia" / "cudnn" / "bin",
    ]
    path_entries = [str(d) for d in dll_dirs if d.exists()]
    if path_entries:
        os.environ["PATH"] = os.pathsep.join(path_entries) + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        for directory in dll_dirs:
            if directory.exists():
                with contextlib.suppress(OSError):
                    os.add_dll_directory(str(directory))
    with contextlib.suppress(Exception):
        import certifi

        os.environ.setdefault("SSL_CERT_FILE", certifi.where())


_configure_frozen_runtime()

from minevoice.app import run_application  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    """Launch MineVoice and return exit status code."""
    return run_application(argv)


if __name__ == "__main__":
    sys.exit(main())
