# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How ChessGameService reports failures building the PGN and the web broadcast.

The service runs inside the game state's observer dispatch and the analysis
service's listener loop, both of which log a failing callback with its
traceback and go on. So a defect in the PGN or the broadcast raises to them; it
was caught here and logged as one debug line, and the PGN came back empty. The
FEN log is a file: a failed write is a warning, and the web is still updated.
"""

import errno
from types import SimpleNamespace

import chess
import pytest

from universalchess.tests.chess_game_service_fixture import make_broadcast_service
from universalchess.tests.log_records import records_carrying

OPENING_MOVE = chess.Move.from_uci("e2e4")


class _DefectiveClock:
    """A clock service whose time control fails with ``error``."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    @property
    def time_control(self):
        raise self._error


def _defective_clock(error):
    return {"clock_service": lambda: _DefectiveClock(error)}


def _defective_broadcast(error):
    def fail(**_kwargs):
        raise error

    return {"broadcast": fail}


def test_a_defect_in_the_broadcast_raises_to_the_caller():
    """A broadcast that fails with a defect raises instead of being a debug line.

    Why: broadcast_state caught every exception, which is how a missing
    PlayersState attribute once emptied every broadcast with nothing to name
    it. How the regression manifests: broadcast_state returns normally.
    """
    service, _state, _calls = make_broadcast_service(
        **_defective_broadcast(TypeError("payload is not JSON"))
    )

    with pytest.raises(TypeError):
        service.broadcast_state()


def test_a_defect_building_the_pgn_raises_instead_of_an_empty_pgn():
    """A defect while building the PGN raises instead of returning an empty PGN.

    Why: get_pgn returned "" for any failure, so the web was sent an empty
    game in place of the one on the board. How the regression manifests:
    get_pgn returns a string.
    """
    service, _state, _calls = make_broadcast_service(players=SimpleNamespace)

    with pytest.raises(AttributeError):
        service.get_pgn()


@pytest.mark.parametrize(
    "defective", [_defective_clock, _defective_broadcast], ids=["clock", "broadcast"]
)
def test_a_defect_after_a_move_is_logged_with_its_traceback(caplog, defective):
    """A defect in the service's handling of a move is logged once with its traceback.

    Why: the clock read and the broadcast each caught every exception and
    logged one debug line. How the regression manifests: no record carries
    the error, or the move is not on the board.
    """
    error = TypeError("defect after the move")
    _service, state, _calls = make_broadcast_service(**defective(error))

    state.push_move(OPENING_MOVE)

    assert state.move_stack == [OPENING_MOVE]
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def test_a_fen_log_that_cannot_be_written_is_a_warning(caplog):
    """A FEN log the filesystem refuses is one warning, and the web is still updated.

    Why: the failure was a debug line, so a Chromecast showing a stale
    position left nothing in the board's log. How the regression manifests:
    the failure is not one warning, or no broadcast follows the move.
    """
    message = "Read-only file system"

    def refuse(_fen):
        raise OSError(errno.EROFS, message)

    _service, state, calls = make_broadcast_service(write_fen=refuse)

    state.push_move(OPENING_MOVE)

    assert [r.levelname for r in caplog.records if message in r.getMessage()] == ["WARNING"]
    assert [call["last_move"] for call in calls] == [OPENING_MOVE.uci()]
