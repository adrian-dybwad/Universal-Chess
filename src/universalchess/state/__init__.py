# Copyright (C) 2025 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""State module - lightweight observable state objects.

State objects hold application data with observer patterns for change notifications.
"""

from .analysis import AnalysisState, get_analysis
from .chess_clock import ChessClockState, get_chess_clock
from .chess_game import ChessGameState, get_chess_game
from .chromecast import ChromecastState, get_chromecast
from .players import PlayersState, get_players_state
from .system import SystemState, get_system

__all__ = [
    "AnalysisState",
    "ChessClockState",
    "ChessGameState",
    "ChromecastState",
    "PlayersState",
    "SystemState",
    "get_analysis",
    "get_chess_clock",
    "get_chess_game",
    "get_chromecast",
    "get_players_state",
    "get_system",
]
