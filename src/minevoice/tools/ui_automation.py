"""Windows UI Automation (UIA) tools for inspecting and controlling real UI controls."""

from __future__ import annotations

import sys
from typing import Any

from minevoice.tools.registry import ToolResult, tool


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


def _find_element(window: Any, name_or_id: str, max_depth: int = 8) -> Any:
    needle = name_or_id.strip().lower()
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


@tool(
    name="uia_list_windows",
    description_fa="فهرست پنجره‌های قابل کنترل با رابط کاربری ویندوز (UIA)",
    description_en="List top-level windows visible to Windows UI Automation.",
    risk="read",
    tags=("uia",),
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
    description_fa="خواندن درخت عناصر و متن‌های یک پنجره با UIA",
    description_en="Read UI elements, names, automation IDs, and text inside a window.",
    risk="read",
    tags=("uia",),
)
def uia_inspect_window(window_title: str, max_depth: int = 4, max_items: int = 80) -> ToolResult:
    """Inspect controls inside a window via UI Automation."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _find_window(auto, window_title) if window_title else auto.GetForegroundWindow()
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            lines: list[str] = []
            queue: list[tuple[Any, int]] = [(win, 0)]
            while queue and len(lines) < max_items:
                ctrl, depth = queue.pop(0)
                name = (ctrl.Name or "").strip()
                ctype = getattr(ctrl, "ControlTypeName", "")
                aid = getattr(ctrl, "AutomationId", "")
                if name or aid:
                    indent = "  " * depth
                    lines.append(f"{indent}[{ctype}] name='{name}' id='{aid}'")
                if depth < max_depth:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
            return ToolResult(ok=True, output="\n".join(lines) or "عنصری پیدا نشد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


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
    description_fa="کلیک روی یک دکمه یا عنصر واقعی پنجره با نام یا شناسه",
    description_en="Click a UI element in a window by its accessible name or AutomationId.",
    risk="write",
    tags=("uia",),
)
def uia_click_element(window_title: str, element_name_or_id: str) -> ToolResult:
    """Click a control in a window using UI Automation."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _find_window(auto, window_title) if window_title else auto.GetForegroundWindow()
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            elem = _find_element(win, element_name_or_id)
            if elem is None:
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"عنصر «{element_name_or_id}» در پنجره پیدا نشد.",
                )
            elem.Click()
            return ToolResult(ok=True, output=f"روی «{elem.Name or element_name_or_id}» کلیک شد.")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=str(exc))


@tool(
    name="uia_type_text",
    description_fa="نوشتن متن داخل یک کادر متنی مشخص با UIA",
    description_en="Focus a UI element and type text into it.",
    risk="write",
    tags=("uia",),
)
def uia_type_text(window_title: str, element_name_or_id: str, text: str) -> ToolResult:
    """Type Unicode/Persian text into a UIA control."""
    try:
        auto = _get_uia()
        with auto.UIAutomationInitializerInThread():
            win = _find_window(auto, window_title) if window_title else auto.GetForegroundWindow()
            if win is None:
                return ToolResult(ok=False, output="", error=f"پنجره «{window_title}» پیدا نشد.")
            elem = _find_element(win, element_name_or_id) if element_name_or_id else win
            if elem is None:
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"عنصر «{element_name_or_id}» پیدا نشد.",
                )
            elem.Click()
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
