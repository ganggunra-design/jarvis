"""Module entry point for `minevoice` CLI and `python -m minevoice`."""

from __future__ import annotations

import sys

from minevoice.app import run_application


def main(argv: list[str] | None = None) -> int:
    """Launch MineVoice and return exit status code."""
    return run_application(argv)


if __name__ == "__main__":
    sys.exit(main())
