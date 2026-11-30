"""Shared setup for tests that observe ChessGameService's web broadcast.

The broadcast reads the players state, the pending-move side channel, the FEN
log, and the process-wide game state. Two test modules each carried their own
copy of that setup with a hand-written players stand-in; when ratings were added
to ``PlayersState`` the stand-ins were not, ``broadcast_state()`` raised
``AttributeError`` inside its own ``except Exception``, and every broadcast test
failed with an empty capture list instead of naming the missing attribute.

Using the real ``PlayersState`` keeps the payload's inputs in step with
production, and keeping the setup here means a new dependency of the broadcast
is stubbed once instead of in each module.
"""

import universalchess.services.chess_game as svc
from universalchess.state.chess_game import ChessGameState
from universalchess.state.players import PlayersState

WHITE_NAME = "White"
BLACK_NAME = "Black"


def make_broadcast_service(monkeypatch):
    """Return ``(service, state, calls)`` for a ChessGameService on a fresh state.

    ``broadcast_game_state`` is the web boundary, so each call's keyword
    arguments are appended to ``calls``. The pending-move side channel and FEN
    log are stubbed so ``broadcast_state()`` runs to completion without touching
    global state or the filesystem, and a fresh ``ChessGameState`` is injected
    so the process-wide singleton from other tests cannot leak in.
    """
    calls = []
    players = PlayersState()
    players.set_player_names(WHITE_NAME, BLACK_NAME)

    monkeypatch.setattr(svc, "broadcast_game_state", lambda **kw: calls.append(kw) or True)
    monkeypatch.setattr(svc, "get_players_state", lambda: players)
    monkeypatch.setattr(svc, "write_fen_log", lambda fen: None)
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.get_pending_move", lambda: None
    )
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.set_pending_move", lambda v: None
    )

    state = ChessGameState()
    monkeypatch.setattr(svc, "get_game_state", lambda: state)
    service = svc.ChessGameService()
    return service, state, calls
