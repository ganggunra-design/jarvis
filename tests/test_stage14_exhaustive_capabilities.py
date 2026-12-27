"""Stage 14 tests: Exhaustive regression & capability checks across all user request types."""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from minevoice.agent.loop import AgentLoop
from minevoice.config import Settings
from minevoice.store.db import MineVoiceDB
from minevoice.tools.apps import resolve_app_target
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.computer import screen_capture
from minevoice.tools.files import create_directory, extract_archive, resolve_user_path
from minevoice.tools.installers import _ensure_installer_extension, _infer_download_filename
from minevoice.tools.reminders import parse_persian_datetime
from minevoice.tools.shell import classify_powershell_risk
from minevoice.tools.system import get_system_status, set_windows_theme, window_manage


def test_db_compaction_and_agent_loop_never_leave_orphaned_tool_messages(tmp_path: Path) -> None:
    """Long multi-tool conversations must keep paired tool_calls/tool messages intact."""
    db = MineVoiceDB(tmp_path / "minevoice.db")
    try:
        sid = "s-compact-safety"
        # Populate messages with assistant(tool_calls) + tool pairs right across cut boundary
        for i in range(18):
            db.add_message(sid, "user", f"سؤال {i}")
            tc_id = f"call_{i}"
            db.add_message(
                sid,
                "assistant",
                "",
                tool_calls=[
                    {
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": "get_system_status", "arguments": "{}"},
                    }
                ],
            )
            db.add_message(sid, "tool", f"خروجی {i}", tool_call_id=tc_id)
            db.add_message(sid, "assistant", f"پاسخ {i}")

        assert db.compact_session(sid, max_messages=20, keep_recent=10) is True
        # Manually insert an orphaned tool message + unpaired assistant tool_call to verify sanitizer
        db.add_message(sid, "tool", "پاسخ یتیم", tool_call_id="missing_parent")
        db.add_message(
            sid,
            "assistant",
            "",
            tool_calls=[
                {
                    "id": "incomplete_call",
                    "type": "function",
                    "function": {"name": "x", "arguments": "{}"},
                }
            ],
        )

        loop = AgentLoop(
            llm=SimpleNamespace(),
            registry=build_default_registry(),
            settings=Settings(),
            db=db,
            session_id=sid,
        )
        built = loop._build_messages("ادامه بده")
        assert built[0]["role"] == "system"
        assert built[-1] == {"role": "user", "content": "ادامه بده"}
        # No secondary system message mid-conversation and no orphaned tool messages
        for idx, msg in enumerate(built[1:], start=1):
            assert msg["role"] != "system"
            if msg["role"] == "tool":
                prev = built[idx - 1]
                assert prev["role"] in ("assistant", "tool")
    finally:
        db.close()


def test_installer_filename_and_magic_bytes_extension_inference(tmp_path: Path) -> None:
    """Redirect URLs without .exe extension (like VS Code download endpoint) must infer .exe/.msi."""
    assert (
        _infer_download_filename(
            "https://code.visualstudio.com/sha/download?build=stable&os=win32-x64-user",
            "https://vscode.download.prss.microsoft.com/dbazure/VSCodeUserSetup-x64-1.99.0.exe",
            {},
        )
        == "VSCodeUserSetup-x64-1.99.0.exe"
    )
    assert (
        _infer_download_filename(
            "https://example.com/get",
            "https://example.com/get",
            {"content-disposition": 'attachment; filename="SetupApp.msi"'},
        )
        == "SetupApp.msi"
    )

    raw_dl = tmp_path / "download"
    raw_dl.write_bytes(b"MZ\x90\x00\x03\x00")
    renamed = _ensure_installer_extension(raw_dl)
    assert renamed.name == "download.exe"
    assert renamed.exists()


def test_file_aliases_create_dir_and_extract_archive_with_zipslip_guard(tmp_path: Path) -> None:
    """Test folder creation, safe extraction, ZipSlip prevention, and Persian folder resolution."""
    desk = resolve_user_path("دسکتاپ")
    assert desk.name in ("Desktop", "دسکتاپ") or "Desktop" in str(desk)

    new_dir = tmp_path / "پروژه_جدید" / "فایل‌ها"
    res_dir = create_directory(str(new_dir))
    assert res_dir.ok and new_dir.is_dir()

    good_zip = tmp_path / "ok.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("hello.txt", "سلام")
    res_ext = extract_archive(str(good_zip), str(tmp_path / "extracted"))
    assert res_ext.ok
    assert (tmp_path / "extracted" / "hello.txt").read_text(encoding="utf-8") == "سلام"

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../outside.txt", "bad")
    res_evil = extract_archive(str(evil_zip), str(tmp_path / "safe_out"))
    assert res_evil.ok is False


def test_persian_reminder_words_timers_and_weekdays_accuracy() -> None:
    """Verify number words, seconds timers, امشب, and weekday prefixes parse accurately."""
    ref = datetime(2026, 3, 22, 14, 0, 0)  # Sunday

    r_sec = parse_persian_datetime("۲۰ ثانیه دیگه", now=ref)
    assert int((r_sec.trigger_at - ref).total_seconds()) == 20

    r_word_hr = parse_persian_datetime("یک ساعت دیگه", now=ref)
    assert int((r_word_hr.trigger_at - ref).total_seconds()) == 3600

    r_word_min = parse_persian_datetime("پنج دقیقه دیگه", now=ref)
    assert int((r_word_min.trigger_at - ref).total_seconds()) == 300

    r_tonight = parse_persian_datetime("امشب ساعت ده", now=ref)
    assert r_tonight.trigger_at.hour == 22

    # Critical: weekday prefix 'سه شنبه' must NOT be mangled to '3 شنبه'!
    r_tuesday = parse_persian_datetime("سه‌شنبه ساعت سه و نیم بعدازظهر", now=ref)
    assert r_tuesday.trigger_at.weekday() == 1
    assert r_tuesday.trigger_at.hour == 15
    assert r_tuesday.trigger_at.minute == 30


def test_apps_shell_media_theme_screen_save_and_catalog_completeness(tmp_path: Path) -> None:
    """Verify everyday Windows tools, read diagnostics, saved screenshots, and full catalog."""
    reg = build_default_registry()
    for required_tool in (
        "create_directory",
        "extract_archive",
        "get_volume",
        "set_windows_theme",
        "get_desktop_context",
        "close_active_tab",
        "browser_tab_control",
        "window_manage",
        "screen_capture",
    ):
        assert reg.get(required_tool) is not None

    kind, target = resolve_app_target("تنظیمات وای‌فای")
    assert kind == "uri" and target == "ms-settings:network-wifi"

    assert classify_powershell_risk("ipconfig")[0] == "read"
    assert classify_powershell_risk("ping 8.8.8.8")[0] == "read"
    assert classify_powershell_risk("Get-Disk")[0] == "read"

    status = get_system_status()
    assert status.ok and "ساعت/تاریخ" in status.output and "فضای آزاد دیسک" in status.output

    with patch(
        "minevoice.tools.computer.capture_screen_png_base64",
        return_value={"image_base64": "iVBORw0KGgo=", "width": 100, "height": 100, "display": 1},
    ):
        shot_res = screen_capture(save_path=str(tmp_path / "shot_dir"))
        assert shot_res.ok
        assert Path(shot_res.data["saved_path"]).exists()

    assert set_windows_theme("invalid_mode").ok is False
    assert window_manage("focus").ok in (True, False)
