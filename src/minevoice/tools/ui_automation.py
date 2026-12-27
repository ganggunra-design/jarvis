"""Zero-vision Windows UI Automation (UIA) screen mapper & interactive control engine (@w1, @w2...)."""

from __future__ import annotations

import contextlib
import re
import sys
import threading
import time
from typing import Any

from minevoice.tools.registry import ToolResult, tool

_UIA_HANDLE_LOCK = threading.Lock()
_LAST_UIA_MAP: dict[str, dict[str, Any]] = {}


def _get_uia() -> Any:
    if sys.platform != "win32":
        raise RuntimeError("کنترل UI Automation فقط در ویندوز در دسترس است.")
    import uiautomation as auto  # type: ignore[import-not-found]

    return auto


def _find_window(auto: Any, title_substring: str) -> Any:
    root = auto.GetRootControl()
    needle = title_substring.strip().lower()
    for win in root.GetChildren():
        name = (win.Name or "").strip()
        if needle in name.lower():
            return win
    return None


def _get_target_window(auto: Any, title_substring: str) -> Any:
    if title_substring.strip():
        return _find_window(auto, title_substring)
    win = auto.GetForegroundWindow()
    if win is not None:
        return win
    with contextlib.suppress(Exception):
        from minevoice.tools.system import get_target_external_hwnd

        hwnd = get_target_external_hwnd()
        if hwnd:
            return auto.ControlFromHandle(hwnd)
    return None


def _read_control_details(ctrl: Any) -> dict[str, Any]:
    name = (getattr(ctrl, "Name", "") or "").strip()
    ctype = str(getattr(ctrl, "ControlTypeName", "") or "").replace("Control", "")
    aid = (getattr(ctrl, "AutomationId", "") or "").strip()
    is_enabled = True
    with contextlib.suppress(Exception):
        is_enabled = bool(ctrl.IsEnabled)
    is_password = False
    with contextlib.suppress(Exception):
        is_password = bool(ctrl.IsPassword)

    value = ""
    if is_password:
        value = "[PASSWORD - از کاربر بخواه وارد کند]"
    else:
        with contextlib.suppress(Exception):
            vp = ctrl.GetValuePattern()
            if vp is not None:
                value = str(vp.Value or "").strip()[:100]
        if not value:
            with contextlib.suppress(Exception):
                tp = ctrl.GetTogglePattern()
                if tp is not None:
                    state = tp.ToggleState
                    value = "checked" if state == 1 else "unchecked"

    cx, cy = 0, 0
    with contextlib.suppress(Exception):
        rect = ctrl.BoundingRectangle
        if rect and (rect.right > rect.left) and (rect.bottom > rect.top):
            cx = int((rect.left + rect.right) / 2)
            cy = int((rect.top + rect.bottom) / 2)

    return {
        "name": name,
        "type": ctype or "Control",
        "aid": aid,
        "value": value,
        "enabled": is_enabled,
        "is_password": is_password,
        "cx": cx,
        "cy": cy,
    }


def _find_element(window: Any, name_or_id: str, max_depth: int = 8) -> Any:
    needle = name_or_id.strip().lower()
    if re.fullmatch(r"@?w\d+", needle):
        key = "@" + needle.lstrip("@")
        with _UIA_HANDLE_LOCK:
            entry = _LAST_UIA_MAP.get(key)
        if entry:
            needle_aid = str(entry.get("aid") or "").lower()
            needle_name = str(entry.get("name") or "").lower()
            if needle_aid:
                found = _find_element(window, needle_aid, max_depth=max_depth)
                if found is not None:
                    return found
            if needle_name:
                found = _find_element(window, needle_name, max_depth=max_depth)
                if found is not None:
                    return found
            return None

    queue: list[tuple[Any, int]] = [(window, 0)]
    while queue:
        ctrl, depth = queue.pop(0)
        cname = (ctrl.Name or "").strip().lower()
        aid = (getattr(ctrl, "AutomationId", "") or "").strip().lower()
        if needle and (needle in (cname, aid) or needle in cname):
            return ctrl
        if depth < max_depth:
            for child in ctrl.GetChildren():
                queue.append((child, depth + 1))
    return None


def _map_window_controls(
    win: Any,
    *,
    max_depth: int = 5,
    max_items: int = 90,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    win_title = (getattr(win, "Name", "") or "").strip()
    lines: list[str] = [f"پنجره: «{win_title or 'بدون عنوان'}»"]
    handles: dict[str, dict[str, Any]] = {}
    counter = 0
    queue: list[tuple[Any, int]] = [(win, 0)]
    while queue and counter < max_items:
        ctrl, depth = queue.pop(0)
        info = _read_control_details(ctrl)
        if info["name"] or info["aid"] or info["value"]:
            counter += 1
            handle = f"@w{counter}"
            handles[handle] = {**info, "window": win_title}
            val_part = f" val='{info['value']}'" if info["value"] else ""
            aid_part = f" id='{info['aid']}'" if info["aid"] else ""
            coord_part = f" @({info['cx']},{info['cy']})" if (info["cx"] or info["cy"]) else ""
            dis_part = " [disabled]" if not info["enabled"] else ""
            indent = "  " * min(depth, 4)
            lines.append(
                f"{indent}[{handle}] [{info['type']}] '{info['name']}'{aid_part}{val_part}{coord_part}{dis_part}"
            )
        if depth < max_depth:
            with contextlib.suppress(Exception):
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))

    with _UIA_HANDLE_LOCK:
        _LAST_UIA_MAP.clear()
        _LAST_UIA_MAP.update(handles)
    return lines, handles


def collect_zero_vision_window_map(window_title: str = "", max_items: int = 80) -> str:
    """Safely inspect the active/named OS window UIA tree without raising on headless platforms."""
    if sys.platform != "win32":
        return ""
    with contextlib.suppress(Exception):
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _get_target_window(auto, window_title)
            if win is None:
                return ""
            lines, _ = _map_window_controls(win, max_depth=5, max_items=max_items)
            return "\n".join(lines)
    return ""


@tool(
    name="uia_list_windows",
    description_fa="فهرست پنجره‌های قابل کنترل با رابط کاربری ویندوز (UIA)",
    description_en="List top-level windows visible to Windows UI Automation.",
    risk="read",
    tags=("uia", "zero-vision"),
)
def uia_list_windows() -> ToolResult:
    """List top-level UIA windows."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            root = auto.GetRootControl()
            names = [
                (win.Name or "").strip() for win in root.GetChildren() if (win.Name or "").strip()
            ][:40]
        return ToolResult(
            ok=True,
            output="\n".join(f"- {n}" for n in names) if names else "پنجره‌ای پیدا نشد.",
            data={"windows": names},
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_inspect_window",
    description_fa="خواندن درخت کامل عناصر، مقادیر، شناسه‌های @w1, @w2 و مختصات یک پنجره با UIA بدون نیاز به مدل تصویر",
    description_en="Inspect UI elements, values, @wN clickable handles, and screen coordinates inside any window without a Vision API.",
    risk="read",
    tags=("uia", "zero-vision"),
)
def uia_inspect_window(
    window_title: str = "",
    max_depth: int = 5,
    max_items: int = 90,
) -> ToolResult:
    """Inspect controls inside a window via UI Automation and assign @wN handles."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _get_target_window(auto, window_title)
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            lines, handles = _map_window_controls(win, max_depth=max_depth, max_items=max_items)
            return ToolResult(
                ok=True,
                output="\n".join(lines) or "عنصری پیدا نشد.",
                data={"handles": handles, "count": len(handles)},
            )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_map_screen",
    description_fa="نقشه‌برداری کامل برنامه‌ی ناشناخته‌ی ویندوز به زبان ساده با شناسه‌های @w1, @w2 برای کلیک و تایپ بدون نیاز به مدل تشخیص تصویر",
    description_en="Zero-vision desktop app inspector mapping every visible control into @wN handles with coordinates and values.",
    risk="read",
    tags=("uia", "zero-vision"),
)
def uia_map_screen(window_title: str = "", max_items: int = 100) -> ToolResult:
    """Zero-vision semantic inspector for any unknown Windows desktop application."""
    return uia_inspect_window(window_title=window_title, max_depth=6, max_items=max_items)


@tool(
    name="uia_focus_window",
    description_fa="آوردن یک پنجره به جلو و متمرکز کردن روی آن",
    description_en="Bring a window to foreground focus by title.",
    risk="read",
    tags=("uia",),
)
def uia_focus_window(window_title: str) -> ToolResult:
    """Focus a window matching title substring."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _find_window(auto, window_title)
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            win.SetActive()
            win.SetFocus()
            return ToolResult(ok=True, output=f"تمرکز روی «{win.Name}» قرار گرفت.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_click_element",
    description_fa="کلیک روی یک دکمه یا عنصر پنجره با شناسه‌ی @wN، نام یا شناسه (با پشتیبان کلیک مختصات خودکار)",
    description_en="Click a UI element in a window by @wN handle, accessible name, or AutomationId (with coordinate fallback).",
    risk="write",
    tags=("uia",),
)
def uia_click_element(window_title: str, element_name_or_id: str) -> ToolResult:
    """Click a control in a window using UI Automation or mapped bounding center coordinates."""
    key_norm = element_name_or_id.strip().lower()
    cached_entry: dict[str, Any] | None = None
    if re.fullmatch(r"@?w\d+", key_norm):
        with _UIA_HANDLE_LOCK:
            cached_entry = _LAST_UIA_MAP.get("@" + key_norm.lstrip("@"))

    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _get_target_window(auto, window_title)
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            elem = _find_element(win, element_name_or_id)
            if elem is not None:
                with contextlib.suppress(Exception):
                    elem.Click()
                    return ToolResult(
                        ok=True, output=f"روی «{elem.Name or element_name_or_id}» کلیک شد."
                    )
                # Try UIA bounding rect click fallback
                details = _read_control_details(elem)
                if details["cx"] or details["cy"]:
                    from minevoice.tools.computer import mouse_click

                    return mouse_click(details["cx"], details["cy"])

            if cached_entry and (cached_entry.get("cx") or cached_entry.get("cy")):
                from minevoice.tools.computer import mouse_click

                res = mouse_click(int(cached_entry["cx"]), int(cached_entry["cy"]))
                if res.ok:
                    return ToolResult(
                        ok=True,
                        output=f"روی «{cached_entry.get('name') or element_name_or_id}» (مختصات داخلی) کلیک شد.",
                    )

            return ToolResult(
                ok=False,
                output="",
                error=f"عنصر «{element_name_or_id}» در پنجره پیدا نشد.",
            )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_type_text",
    description_fa="نوشتن متن داخل یک کادر متنی مشخص با UIA (با پشتیبانی @wN و مسدودکردن خودکار فیلد رمز عبور)",
    description_en="Focus a UI element (@wN handle, name, or AutomationId) and type text cleanly while guarding password fields.",
    risk="write",
    tags=("uia",),
)
def uia_type_text(window_title: str, element_name_or_id: str, text: str) -> ToolResult:
    """Type Unicode/Persian text into a UIA control; refuses password fields for safety."""
    key_norm = element_name_or_id.strip().lower()
    cached_entry: dict[str, Any] | None = None
    if re.fullmatch(r"@?w\d+", key_norm):
        with _UIA_HANDLE_LOCK:
            cached_entry = _LAST_UIA_MAP.get("@" + key_norm.lstrip("@"))
        if cached_entry and cached_entry.get("is_password"):
            return ToolResult(
                ok=False,
                output="",
                error="این کادر مربوط به رمز عبور است؛ هرگز رمز را خودکار تایپ نمی‌کنم، لطفاً خودتان وارد کنید.",
            )

    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _get_target_window(auto, window_title)
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            elem = _find_element(win, element_name_or_id) if element_name_or_id else win
            if elem is not None:
                with contextlib.suppress(Exception):
                    if bool(elem.IsPassword):
                        return ToolResult(
                            ok=False,
                            output="",
                            error="این کادر مربوط به رمز عبور است؛ لطفاً خودتان وارد کنید.",
                        )
                with contextlib.suppress(Exception):
                    elem.Click()
            elif cached_entry and (cached_entry.get("cx") or cached_entry.get("cy")):
                from minevoice.tools.computer import mouse_click

                mouse_click(int(cached_entry["cx"]), int(cached_entry["cy"]))
                time.sleep(0.06)
            else:
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"عنصر «{element_name_or_id}» پیدا نشد.",
                )

            from minevoice.tools.computer import type_text

            return type_text(text)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_send_keys",
    description_fa="ارسال کلیدها به پنجره‌ی مشخص با UIA",
    description_en="Send key sequence to a focused window via UI Automation.",
    risk="write",
    tags=("uia",),
)
def uia_send_keys(keys: str, window_title: str = "") -> ToolResult:
    """Send keys to a window using UIA."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            if window_title:
                win = _find_window(auto, window_title)
                if win is not None:
                    win.SetActive()
            auto.SendKeys(keys)
            return ToolResult(ok=True, output=f"کلیدها ارسال شد: {keys}")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))
