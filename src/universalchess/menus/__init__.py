# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Menu helper exports."""

from universalchess.players.lichess.lobby import (
    build_lichess_menu_entries,
    get_lichess_connection,
    lichess_waiting_message,
    show_lichess_error,
    show_lichess_waiting_splash,
)

from ..utils.token_display import mask_token
from .accounts_menu import (
    AccountView,
    account_list_entries,
    choose_account_type,
    confirm_delete_account,
    handle_account_detail,
    handle_accounts_menu,
    run_add_account_flow,
)
from .bluetooth_menu import (
    keyboard_rows,
    paired_device_rows,
)
from .chromecast_menu import handle_chromecast_menu
from .engine_manager_menu import (
    handle_engine_detail_menu,
    handle_engine_manager_menu,
    show_engine_install_progress,
)
from .positions_menu import handle_positions_menu
from .reset_menu import reset_all_settings
from .settings_menu import (
    _get_player_type_label,
    _get_players_summary,
    engine_picker_label,
    player_summary,
    seat_title,
)
from .update_menu import (
    check_for_updates_interactive,
    download_update_interactive,
    find_local_deb_files,
    install_pending_interactive,
    perform_local_deb_install,
)
from .wifi_menu import wifi_network_rows, wifi_signal_icon, wifi_status_icon

__all__ = [
    "AccountView",
    "_get_player_type_label",
    "_get_players_summary",
    "account_list_entries",
    "build_lichess_menu_entries",
    "check_for_updates_interactive",
    "choose_account_type",
    "confirm_delete_account",
    "download_update_interactive",
    "engine_picker_label",
    "find_local_deb_files",
    "get_lichess_connection",
    "handle_account_detail",
    "handle_accounts_menu",
    "handle_chromecast_menu",
    "handle_engine_detail_menu",
    "handle_engine_manager_menu",
    "handle_positions_menu",
    "install_pending_interactive",
    "keyboard_rows",
    "lichess_waiting_message",
    "mask_token",
    "paired_device_rows",
    "perform_local_deb_install",
    "player_summary",
    "reset_all_settings",
    "run_add_account_flow",
    "seat_title",
    "show_engine_install_progress",
    "show_lichess_error",
    "show_lichess_waiting_splash",
    "wifi_network_rows",
    "wifi_signal_icon",
    "wifi_status_icon",
]
