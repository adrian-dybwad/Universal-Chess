# Copyright (C) 2025 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Services module for long-lived singleton components.

Services manage application-level functionality that persists across UI state changes.
They own threads and resources, using state objects (from the state/ module) for
observable data.

For state access, import from state/ directly. For lifecycle control, use services.
"""

from .analysis import AnalysisService, get_analysis_service
from .chess_clock import ChessClockService, get_chess_clock_service
from .chess_game import ChessGameService, get_chess_game_service
from .chromecast import ChromecastService, get_chromecast_service, write_epaper_jpg
from .system import SystemPollingService, get_system_service

__all__ = [
    "AnalysisService",
    "ChessClockService",
    "ChessGameService",
    "ChromecastService",
    "SystemPollingService",
    "get_analysis_service",
    "get_chess_clock_service",
    "get_chess_game_service",
    "get_chromecast_service",
    "get_system_service",
    "write_epaper_jpg",
]
