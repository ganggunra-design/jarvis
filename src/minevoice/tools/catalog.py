"""Centralized tool catalog assembling every MineVoice tool into a ToolRegistry."""

from __future__ import annotations

from minevoice.agent.computer_use import run_computer_task
from minevoice.tools.apps import close_app, launch_app, list_open_windows
from minevoice.tools.ask_user import ask_user
from minevoice.tools.browser import (
    browser_click,
    browser_close,
    browser_download_last,
    browser_fill,
    browser_google_search,
    browser_open,
    browser_read_page,
    browser_screenshot,
)
from minevoice.tools.computer import (
    dictate,
    get_active_window,
    key_down,
    key_up,
    list_displays,
    mouse_click,
    mouse_double_click,
    mouse_drag,
    mouse_move,
    mouse_right_click,
    mouse_scroll,
    press_keys,
    screen_capture,
    type_text,
    wait_for_ui_element,
    wait_for_window,
    wait_ms,
)
from minevoice.tools.files import (
    compress_to_zip,
    copy_file,
    delete_to_trash,
    list_directory,
    move_file,
    open_path,
    read_text_file,
    search_files,
    write_text_file,
)
from minevoice.tools.installers import (
    run_installer,
    verify_installed,
    web_download,
    winget_install,
    winget_list,
    winget_search,
    winget_show,
    winget_uninstall,
    winget_upgrade,
)
from minevoice.tools.media import change_volume, media_control, mute_volume, set_volume
from minevoice.tools.memory import (
    continue_previous_conversation,
    forget_fact,
    recall_facts,
    remember_fact,
)
from minevoice.tools.registry import ToolRegistry
from minevoice.tools.reminders import cancel_reminder, list_reminders, set_reminder
from minevoice.tools.screen import describe_screen
from minevoice.tools.shell import run_powershell
from minevoice.tools.system import (
    clipboard_read,
    clipboard_write,
    get_system_status,
    power_action,
    set_brightness,
    show_windows_notification,
    window_manage,
)
from minevoice.tools.ui_automation import (
    uia_click_element,
    uia_focus_window,
    uia_inspect_window,
    uia_list_windows,
    uia_send_keys,
    uia_type_text,
)
from minevoice.tools.web import web_read, web_search


def build_default_registry() -> ToolRegistry:
    """Create and populate a ToolRegistry containing all MineVoice capabilities."""
    registry = ToolRegistry()
    registry.register_many(
        [
            # Apps & shell
            launch_app,
            close_app,
            list_open_windows,
            run_powershell,
            # Files
            list_directory,
            search_files,
            read_text_file,
            write_text_file,
            copy_file,
            move_file,
            delete_to_trash,
            compress_to_zip,
            open_path,
            # UIA
            uia_list_windows,
            uia_inspect_window,
            uia_focus_window,
            uia_click_element,
            uia_type_text,
            uia_send_keys,
            # Media & System
            set_volume,
            change_volume,
            mute_volume,
            media_control,
            set_brightness,
            clipboard_read,
            clipboard_write,
            get_system_status,
            show_windows_notification,
            window_manage,
            power_action,
            describe_screen,
            # Computer Use
            screen_capture,
            list_displays,
            get_active_window,
            mouse_move,
            mouse_click,
            mouse_double_click,
            mouse_right_click,
            mouse_drag,
            mouse_scroll,
            press_keys,
            key_down,
            key_up,
            type_text,
            dictate,
            wait_ms,
            wait_for_window,
            wait_for_ui_element,
            run_computer_task,
            # Installers
            winget_search,
            winget_show,
            winget_list,
            winget_install,
            winget_uninstall,
            winget_upgrade,
            web_download,
            run_installer,
            verify_installed,
            # Browser & Web
            browser_open,
            browser_google_search,
            browser_read_page,
            browser_click,
            browser_fill,
            browser_screenshot,
            browser_download_last,
            browser_close,
            web_search,
            web_read,
            # Memory, Reminders, Interaction
            remember_fact,
            recall_facts,
            forget_fact,
            continue_previous_conversation,
            set_reminder,
            list_reminders,
            cancel_reminder,
            ask_user,
        ]
    )
    return registry
