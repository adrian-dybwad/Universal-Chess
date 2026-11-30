"""State module - lightweight observable state objects.

State objects hold application data with observer patterns for change notifications.
"""

from .chess_game import ChessGameState, get_chess_game
from .chess_clock import ChessClockState, get_chess_clock
from .chromecast import ChromecastState, get_chromecast
from .system import SystemState, get_system
from .analysis import AnalysisState, get_analysis
from .players import PlayersState, get_players_state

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
