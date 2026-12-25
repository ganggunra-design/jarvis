"""Stage 10 tests: packaging spec, Inno Setup script, GitHub workflows, fonts, and README."""

from __future__ import annotations

from pathlib import Path

import yaml
from scripts.fetch_assets import verify_fonts


def test_persian_fonts_have_complete_glyphs() -> None:
    """Bundled Vazirmatn TTF files contain all Persian letters, ZWNJ, and digits."""
    repo_root = Path(__file__).resolve().parents[1]
    verify_fonts(repo_root / "assets" / "fonts")


def test_pyinstaller_spec_references_valid_paths() -> None:
    """PyInstaller spec exists, targets __main__.py, uses --onedir layout, and excludes torch."""
    repo_root = Path(__file__).resolve().parents[1]
    spec_text = (repo_root / "packaging" / "MineVoice.spec").read_text(encoding="utf-8")
    assert "__main__.py" in spec_text
    assert "exclude_binaries=True" in spec_text
    assert "COLLECT(" in spec_text
    assert '"torch"' in spec_text
    assert (repo_root / "assets" / "icon.ico").is_file()
    assert (repo_root / "assets" / "logo.png").is_file()
    assert (repo_root / "assets" / "preview.png").is_file()


def test_inno_setup_script_supports_silent_and_per_user_install() -> None:
    """Inno Setup script defines output EXE pattern, x64 mode, and lowest privilege override."""
    repo_root = Path(__file__).resolve().parents[1]
    iss_text = (repo_root / "installer" / "MineVoice.iss").read_text(encoding="utf-8")
    assert "MineVoice-Setup-" in iss_text
    assert "ArchitecturesAllowed=x64compatible" in iss_text
    assert "PrivilegesRequired=lowest" in iss_text
    assert "PrivilegesRequiredOverridesAllowed=dialog" in iss_text
    assert "skipifsilent" in iss_text


def test_github_workflows_are_valid_yaml() -> None:
    """Both CI and Release GitHub Actions workflows parse cleanly and reference required steps."""
    repo_root = Path(__file__).resolve().parents[1]
    ci_data = yaml.safe_load((repo_root / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    rel_data = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "release.yml").read_text("utf-8")
    )
    assert "jobs" in ci_data
    assert "jobs" in rel_data
    rel_text = (repo_root / ".github" / "workflows" / "release.yml").read_text("utf-8")
    assert "MineVoice.spec" in rel_text
    assert "MineVoice.iss" in rel_text
    assert "MineVoice-Setup-*.exe" in rel_text


def test_readme_is_bilingual_and_has_smartscreen_note() -> None:
    """README contains Persian and English sections, preview image, and SmartScreen guidance."""
    repo_root = Path(__file__).resolve().parents[1]
    readme = (repo_root / "README.md").read_text("utf-8")
    assert "ماین‌ویس" in readme
    assert "Build from Source" in readme
    assert "SmartScreen" in readme
    assert "assets/preview.png" in readme
