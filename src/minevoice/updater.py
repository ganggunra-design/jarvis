"""GitHub Releases auto-update checker and silent installer runner."""

from __future__ import annotations

import contextlib
import logging
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from minevoice import __version__
from minevoice.paths import AppPaths, get_paths

logger = logging.getLogger("minevoice.updater")


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """Metadata describing an available GitHub release."""

    version: str
    tag_name: str
    installer_url: str
    release_notes: str = ""


def parse_semver(version_str: str) -> tuple[int, ...]:
    """Convert a version string like 'v1.2.3' into a comparable integer tuple."""
    cleaned = version_str.strip().lstrip("vV")
    parts: list[int] = []
    for piece in cleaned.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def is_newer_version(candidate: str, current: str = __version__) -> bool:
    """Return True if candidate release version is strictly newer than current."""
    return parse_semver(candidate) > parse_semver(current)


def check_latest_release(
    github_repo: str,
    *,
    current_version: str = __version__,
    timeout_sec: float = 8.0,
) -> ReleaseInfo | None:
    """Query GitHub Releases latest API and return ReleaseInfo if a newer version exists."""
    url = f"https://api.github.com/repos/{github_repo}/releases/latest"
    try:
        resp = httpx.get(
            url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "MineVoice-Updater"},
            timeout=timeout_sec,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        tag = str(data.get("tag_name", "")).strip()
        if not tag or not is_newer_version(tag, current_version):
            return None

        installer_url = ""
        for asset in data.get("assets", []):
            name = str(asset.get("name", ""))
            if name.lower().endswith(".exe") and "setup" in name.lower():
                installer_url = str(asset.get("browser_download_url", ""))
                break
        if not installer_url:
            return None

        return ReleaseInfo(
            version=tag.lstrip("vV"),
            tag_name=tag,
            installer_url=installer_url,
            release_notes=str(data.get("body", "")),
        )
    except Exception as exc:
        logger.debug("Update check failed: %s", exc)
        return None


def download_and_install_update(
    release: ReleaseInfo,
    *,
    paths: AppPaths | None = None,
) -> Path:
    """Download the Windows setup EXE and launch silent update (/SILENT)."""
    active_paths = paths or get_paths()
    active_paths.ensure_dirs()
    dest = active_paths.downloads_dir / f"MineVoice-Setup-{release.version}.exe"
    with httpx.stream("GET", release.installer_url, follow_redirects=True, timeout=120.0) as resp:
        resp.raise_for_status()
        tmp = dest.with_suffix(".exe.part")
        with tmp.open("wb") as handle:
            for chunk in resp.iter_bytes(chunk_size=65536):
                handle.write(chunk)
        tmp.replace(dest)

    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            subprocess.Popen([str(dest), "/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"])
    return dest
