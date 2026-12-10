# Players Module
#
# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Players are entities that make moves in a chess game. Each game has two
# players (White and Black). A player can be:
# - Human: moves come from the physical board
# - Engine: moves come from a UCI engine
# - Lichess: moves come from the Lichess server
# - Remote app: moves come from a connected chess app's lights
#
# All players receive piece events and submit moves via callback:
# - HumanPlayer: Forms move from lift/place, submits any move
# - EnginePlayer: Computes move, only submits if piece events match
# - LichessPlayer: Receives move from server, only submits if piece events match
# - RemoteAppPlayer: Takes the move the app lit, only submits if piece events match
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

from .base import Player, PlayerConfig, PlayerState, PlayerType
from .engine import EnginePlayer, EnginePlayerConfig, create_engine_player
from .hand_brain import (
    HandBrainConfig,
    HandBrainMode,
    HandBrainPhase,
    HandBrainPlayer,
    create_hand_brain_player,
)
from .human import HumanPlayer, HumanPlayerConfig
from .manager import PlayerManager
from .policy_engine import PolicyEnginePlayer
from .remote_app import RemoteAppPlayer
from .settings import AllSettings, GameSettings, PlayerSettings

__all__ = [
    # Base classes
    "Player",
    "PlayerConfig",
    "PlayerState",
    "PlayerType",
    # Human player
    "HumanPlayer",
    "HumanPlayerConfig",
    # Engine player
    "EnginePlayer",
    "EnginePlayerConfig",
    "create_engine_player",
    "PolicyEnginePlayer",
    # Hand+Brain player
    "HandBrainPlayer",
    "HandBrainConfig",
    "HandBrainMode",
    "HandBrainPhase",
    "create_hand_brain_player",
    # Connected chess app's seat
    "RemoteAppPlayer",
    # Manager
    "PlayerManager",
    # Settings
    "PlayerSettings",
    "GameSettings",
    "AllSettings",
]
