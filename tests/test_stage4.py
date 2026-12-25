"""Stage 4 tests: multi-monitor coordinates, clipboard restore, key maps, computer_use loop & cancel."""

from __future__ import annotations

import json
import os
import threading

import pytest

from minevoice.agent.computer_use import ComputerUseRunner
from minevoice.config import Settings
from minevoice.desktop.winapi import (
    DisplayGeometry,
    image_point_to_virtual_screen,
    virtual_to_absolute_sendinput,
)
from minevoice.events import EventBus, EventType
from minevoice.tools.computer import (
    clear_emergency_stop,
    mouse_click,
    parse_key_sequence,
    trigger_emergency_stop,
    type_unicode_with_clipboard_restore,
)


def test_multimonitor_coordinate_conversion() -> None:
    left_mon = DisplayGeometry(index=1, left=-1920, top=0, width=1920, height=1080, scale=1.0)
    right_mon = DisplayGeometry(index=2, left=0, top=0, width=3840, height=2160, scale=1.5)

    # Halfway across scaled right monitor
    vx, vy = image_point_to_virtual_screen(
        960, 540, image_width=1920, image_height=1080, display=right_mon
    )
    assert (vx, vy) == (1920, 1080)

    # Negative-origin left monitor mapping
    vx_l, vy_l = image_point_to_virtual_screen(
        0, 0, image_width=1920, image_height=1080, display=left_mon
    )
    assert (vx_l, vy_l) == (-1920, 0)

    ax, ay = virtual_to_absolute_sendinput(
        vx_l,
        vy_l,
        virtual_left=-1920,
        virtual_top=0,
        virtual_width=5760,
        virtual_height=2160,
    )
    assert (ax, ay) == (0, 0)


def test_clipboard_preserve_and_restore_unicode_persian() -> None:
    fake_cb = {"value": "محتوای قبلی کاربر"}
    pasted: list[str] = []

    def get_cb() -> str:
        return fake_cb["value"]

    def set_cb(val: str) -> bool:
        fake_cb["value"] = val
        return True

    def paste() -> None:
        pasted.append(fake_cb["value"])

    mode = type_unicode_with_clipboard_restore(
        "سلام دنیا — تست فارسی",
        get_cb=get_cb,
        set_cb=set_cb,
        paste_fn=paste,
    )
    assert mode == "clipboard"
    assert pasted == ["سلام دنیا — تست فارسی"]
    assert fake_cb["value"] == "محتوای قبلی کاربر"


def test_clipboard_fallback_to_sendinput_unicode() -> None:
    typed: list[str] = []
    mode = type_unicode_with_clipboard_restore(
        "متن فارسی",
        get_cb=lambda: "",
        set_cb=lambda _v: False,
        unicode_fallback_fn=typed.append,
    )
    assert mode == "sendinput_unicode"
    assert typed == ["متن فارسی"]


def test_key_sequence_mapping() -> None:
    assert parse_key_sequence("win+r") == [0x5B, ord("R")]
    assert parse_key_sequence("ctrl+shift+esc") == [0x11, 0x10, 0x1B]
    with pytest.raises(ValueError):
        parse_key_sequence("unknown_key_xyz")


def test_computer_use_runner_steps_cap_and_cancel() -> None:
    bus = EventBus()
    emitted: list[str] = []
    bus.subscribe(lambda ev: emitted.append(str(ev.data["action"])), EventType.COMPUTER_USE_STEP)

    # 1) Normal multi-step completion using fake screenshot & fake vision decisions
    decisions = [
        json.dumps({"thought": "صبر کن", "action": "wait", "args": {"ms": 60}}),
        json.dumps({"thought": "تمام شد", "action": "done", "summary": "حالت تاریک روشن شد."}),
    ]
    runner = ComputerUseRunner(
        settings=Settings(),
        event_bus=bus,
        max_steps=15,
        screenshot_fn=lambda: {"image_base64": "ZmFrZQ=="},
        uia_inspect_fn=lambda _w: "[Button] name='Dark'",
        vision_decide_fn=lambda _img, _prompt, _goal: decisions.pop(0),
    )
    res = runner.run("حالت تاریک رو روشن کن")
    assert res.ok
    assert res.output == "حالت تاریک روشن شد."
    assert emitted == ["wait", "done"]

    # 2) Step cap enforcement (always returns wait -> stops cleanly at max_steps)
    capped_runner = ComputerUseRunner(
        settings=Settings(),
        max_steps=3,
        screenshot_fn=lambda: {"image_base64": "ZmFrZQ=="},
        uia_inspect_fn=lambda _w: "",
        vision_decide_fn=lambda _img, _prompt, _goal: json.dumps(
            {"thought": "تکرار", "action": "wait", "args": {"ms": 50}}
        ),
    )
    capped_res = capped_runner.run("هدف بی‌پایان")
    assert not capped_res.ok
    assert len(capped_res.data["steps"]) == 3

    # 3) Emergency cancel
    cancel_ev = threading.Event()
    cancel_ev.set()
    cancelled = runner.run("توقف", cancel_event=cancel_ev)
    assert not cancelled.ok
    assert cancelled.error == "cancelled"

    trigger_emergency_stop()
    stopped_click = mouse_click(10, 10)
    assert not stopped_click.ok
    clear_emergency_stop()


@pytest.mark.skipif(
    os.environ.get("MINEVOICE_REAL_INPUT_TEST") != "1",
    reason="Real desktop input test is opt-in (MINEVOICE_REAL_INPUT_TEST=1)",
)
def test_real_mouse_click_opt_in() -> None:
    res = mouse_click(10, 10)
    assert isinstance(res.ok, bool)
