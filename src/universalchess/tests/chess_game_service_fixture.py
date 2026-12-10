# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Shared setup for tests that observe ChessGameService's web broadcast.

The broadcast reads the players state, the pending-move side channel, the FEN
log, and the process-wide game state. Two test modules each carried their own
copy of that setup with a hand-written players stand-in; when ratings were added
to ``PlayersState`` the stand-ins were not, ``broadcast_state()`` raised
``AttributeError`` inside its own ``except Exception``, and every broadcast test
failed with an empty capture list instead of naming the missing attribute.

Using the real ``PlayersState`` keeps the payload's inputs in step with
production, and keeping the setup here means a new dependency of the broadcast
is supplied once instead of in each module.
"""

from universalchess.services.chess_clock import ChessClockService
from universalchess.services.chess_game import ChessGameCollaborators, ChessGameService
from universalchess.state.chess_game import ChessGameState
from universalchess.state.diagram_orientation import DiagramOrientationState
from universalchess.state.players import PlayersState

WHITE_NAME = "White"
BLACK_NAME = "Black"


def make_broadcast_service(**collaborators):
    """Return ``(service, state, calls)`` for a ChessGameService on a fresh state.

    ``broadcast`` is the web boundary, so each call's keyword arguments are
    appended to ``calls``. The service gets a fresh game state, players, and
    clock service, diagram orientation, an empty pending-move side channel, and
    a FEN log that writes nothing, so no process-wide singleton or file is read
    or changed. ``collaborators`` replaces any of these by its
    ``ChessGameCollaborators`` field name.
    """
    calls = []
    players = PlayersState()
    players.set_player_names(WHITE_NAME, BLACK_NAME)
    clock_service = ChessClockService()
    orientation = DiagramOrientationState()
    state = ChessGameState()

    def record(**kwargs):
        calls.append(kwargs)
        return True

    isolated = ChessGameCollaborators(
        **{
            "players": lambda: players,
            "clock_service": lambda: clock_service,
            "diagram_orientation": lambda: orientation,
            "broadcast": record,
            "write_fen": _write_no_fen,
            "read_pending_move": _no_pending_move,
            "write_pending_move": _drop_pending_move,
            **collaborators,
        }
    )
    return ChessGameService(state=state, collaborators=isolated), state, calls


def _write_no_fen(_fen):
    return None


def _no_pending_move():
    return None


def _drop_pending_move(_pending_move):
    return None
