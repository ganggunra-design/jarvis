"""Stage 5 tests: winget parsing, domain verification, signature gating, and path validation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from minevoice.safety import get_confirmation_coordinator
from minevoice.tools.installers import (
    parse_winget_table,
    run_installer,
    validate_installer_path,
    verify_expected_domain,
)

_SAMPLE_WINGET_SEARCH = """\
Name                                    Id                              Version      Match          Source
----------------------------------------------------------------------------------------------------------
Microsoft Visual Studio Code            Microsoft.VisualStudioCode      1.96.2       Tag: vscode    winget
Microsoft Visual Studio Code Insiders   Microsoft.VisualStudioCode.Insiders 1.97.0   Tag: vscode    winget
"""


def test_parse_winget_search_vscode() -> None:
    pkgs = parse_winget_table(_SAMPLE_WINGET_SEARCH)
    assert len(pkgs) == 2
    assert pkgs[0].package_id == "Microsoft.VisualStudioCode"
    assert pkgs[0].version == "1.96.2"
    assert pkgs[0].source == "winget"


def test_verify_expected_domain() -> None:
    ok1, _ = verify_expected_domain(
        "https://code.visualstudio.com/sha/download?build=stable",
        "visualstudio.com",
    )
    assert ok1 is True

    ok2, _ = verify_expected_domain("http://code.visualstudio.com/setup.exe", "visualstudio.com")
    assert ok2 is False

    ok3, _ = verify_expected_domain(
        "https://visualstudio.com.evil.example/VSCodeSetup.exe",
        "visualstudio.com",
    )
    assert ok3 is False


def test_validate_installer_path_rejects_disallowed_paths(tmp_path: Path) -> None:
    bad_ext = tmp_path / "payload.ps1"
    bad_ext.write_text("Write-Host hi", encoding="utf-8")
    ok, _ = validate_installer_path(bad_ext)
    assert ok is False

    good_exe = tmp_path / "VSCodeUserSetup.exe"
    good_exe.write_bytes(b"MZ")
    ok2, _ = validate_installer_path(good_exe)
    assert ok2 is True

    # Rejects running from forbidden paths even via run_installer
    res_bad = run_installer(str(bad_ext))
    assert not res_bad.ok


def test_run_installer_unsigned_requires_explicit_confirmation(tmp_path: Path) -> None:
    exe = tmp_path / "AppSetup.exe"
    exe.write_bytes(b"MZ")
    coord = get_confirmation_coordinator()
    coord.set_handler(lambda _req: False)
    try:
        with (
            patch("minevoice.tools.installers.sys.platform", "win32"),
            patch(
                "minevoice.tools.installers.verify_authenticode_signature",
                return_value=(False, "وضعیت امضا: NotSigned"),
            ),
        ):
            res = run_installer(str(exe))
            assert not res.ok
            assert "لغو" in (res.error or "")
    finally:
        coord.set_handler(None)
