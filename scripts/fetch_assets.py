"""Fetch build-time assets (Piper fa_IR voice ONNX + JSON) and verify Vazirmatn glyphs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fontTools.ttLib import TTFont

from minevoice.audio.tts import fetch_piper_voice

REQUIRED_PERSIAN_CHARS = "آابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی\u200c۰۱۲۳۴۵۶۷۸۹"


def verify_fonts(fonts_dir: Path) -> None:
    """Verify bundled Vazirmatn TTF files contain full Persian + ZWNJ + digit glyphs."""
    ttf_files = sorted(fonts_dir.glob("Vazirmatn-*.ttf"))
    if not ttf_files:
        raise FileNotFoundError(f"فونتی در {fonts_dir} پیدا نشد.")
    for font_path in ttf_files:
        cmap = TTFont(font_path).getBestCmap() or {}
        missing = [ch for ch in REQUIRED_PERSIAN_CHARS if ord(ch) not in cmap]
        if missing:
            raise ValueError(f"فونت {font_path.name} حروف فارسی ناقص دارد: {missing}")
        print(f"Verified Persian glyphs: {font_path.name}")


def main() -> int:
    """Download default Piper Persian voice into assets/voices and verify fonts."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Prepare MineVoice build assets.")
    parser.add_argument(
        "--voices",
        nargs="*",
        default=["fa_IR-amir-medium"],
        help="Piper fa_IR voice IDs to bundle into assets/voices",
    )
    parser.add_argument(
        "--skip-voices",
        action="store_true",
        help="Only verify bundled fonts without downloading Piper voices",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    verify_fonts(repo_root / "assets" / "fonts")

    if not args.skip_voices:
        voices_dir = repo_root / "assets" / "voices"
        for voice_id in args.voices:
            print(f"Fetching Piper voice: {voice_id}")
            fetch_piper_voice(voice_id, voices_dir, on_progress=print)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
