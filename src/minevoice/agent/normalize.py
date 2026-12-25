"""Post-STT Persian text normalization and technical vocabulary mapping."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_ARABIC_TO_PERSIAN = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ئ": "ی",  # only when misrecognized standalone? Wait: keep ئ inside words; map ي/ى/ك!
        "ك": "ک",
        "ة": "ه",
        "ؤ": "و",
        "أ": "ا",
        "إ": "ا",
        "ٱ": "ا",
    }
)
# Preserve proper Persian hamza letter ئ; normalize ي, ى, ك, ة, أ, إ, ٱ.
_STRICT_ARABIC_MAP = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ك": "ک",
        "ة": "ه",
        "أ": "ا",
        "إ": "ا",
        "ٱ": "ا",
    }
)
_DIGIT_TO_ASCII = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_TATWEEL_RE = re.compile(r"\u0640+")
_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670]")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")
_PUNCT_SPACE_RE = re.compile(r"\s+([،؛؟!.])")

_DEFAULT_VOCAB_PATH = Path(__file__).with_name("vocabulary.yaml")


def load_vocabulary(custom_path: Path | None = None) -> dict[str, str]:
    """Load default and optional user-editable vocabulary mappings."""
    merged: dict[str, str] = {}
    for candidate in (_DEFAULT_VOCAB_PATH, custom_path):
        if candidate is None or not candidate.exists():
            continue
        data = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            replacements = data.get("replacements", data)
            if isinstance(replacements, dict):
                for key, value in replacements.items():
                    if isinstance(key, str) and isinstance(value, str) and key.strip():
                        merged[key.strip()] = value.strip()
    return merged


def normalize_persian_chars(text: str, *, normalize_digits: bool = False) -> str:
    """Normalize Arabic letters (ي/ك), strip tatweel/diacritics, and tidy spacing."""
    cleaned = text.translate(_STRICT_ARABIC_MAP)
    cleaned = _TATWEEL_RE.sub("", cleaned)
    cleaned = _DIACRITICS_RE.sub("", cleaned)
    if normalize_digits:
        cleaned = cleaned.translate(_DIGIT_TO_ASCII)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    cleaned = _PUNCT_SPACE_RE.sub(r"\1", cleaned)
    return cleaned.strip()


def apply_vocabulary_map(text: str, vocab: dict[str, str] | None = None) -> str:
    """Replace misheard phonetic phrases with canonical software/brand names."""
    mapping = vocab if vocab is not None else load_vocabulary()
    if not mapping or not text:
        return text
    result = text
    # Sort longest phrases first so 'مایکروسافت اج' matches before shorter fragments.
    for spoken in sorted(mapping, key=len, reverse=True):
        target = mapping[spoken]
        norm_spoken = normalize_persian_chars(spoken)
        pattern = re.compile(rf"(?<!\w){re.escape(norm_spoken)}(?!\w)", re.IGNORECASE)
        result = pattern.sub(target, result)
    return _MULTI_SPACE_RE.sub(" ", result).strip()


def normalize_transcript(
    text: str,
    *,
    custom_vocab_path: Path | None = None,
    normalize_digits: bool = True,
) -> str:
    """Run full post-STT normalization: Arabic->Persian, spacing, digits, and vocabulary."""
    cleaned = normalize_persian_chars(text, normalize_digits=normalize_digits)
    vocab = load_vocabulary(custom_vocab_path)
    return apply_vocabulary_map(cleaned, vocab)
