"""Rotating file logging with automatic API key and secret redaction."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from minevoice.paths import AppPaths, get_paths

_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bsk-or-v1-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"(api[_-]?key\s*[:=]\s*['\"]?)([A-Za-z0-9._\-]{8,})", re.IGNORECASE),
]

_REGISTERED_SECRETS: set[str] = set()


def register_secret_for_redaction(secret: str | None) -> None:
    """Register a runtime secret so it is always scrubbed from log lines."""
    if secret and len(secret.strip()) >= 6:
        _REGISTERED_SECRETS.add(secret.strip())


def redact_secrets(text: str) -> str:
    """Mask known token patterns and registered API keys inside text."""
    result = text
    for secret in sorted(_REGISTERED_SECRETS, key=len, reverse=True):
        if secret in result:
            result = result.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2 or pattern.groups == 1:
            result = pattern.sub(r"\1[REDACTED]", result)
        else:
            result = pattern.sub("[REDACTED]", result)
    return result


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            scrubbed = redact_secrets(rendered)
            if scrubbed != rendered:
                record.msg = scrubbed
                record.args = ()
        except Exception:
            pass
        return True


def setup_logging(
    *,
    debug: bool = False,
    paths: AppPaths | None = None,
) -> Path:
    """Configure rotating file + console logging for MineVoice and return log file path."""
    active_paths = paths or get_paths()
    active_paths.ensure_dirs()
    log_file = active_paths.logs_dir / "minevoice.log"

    root_logger = logging.getLogger("minevoice")
    root_logger.setLevel(logging.DEBUG if debug else logging.INFO)
    root_logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = SecretRedactingFilter()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG if debug else logging.INFO)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)
    root_logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(logging.DEBUG if debug else logging.WARNING)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(redactor)
    root_logger.addHandler(stream_handler)

    return log_file
