# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Taking back the move that ended a game makes the game live again, clock included.

Why these tests exist
---------------------
A takeback of the deciding move already clears the result, hides the
game-over panel and shows the clock widget again. The clock itself stayed
stopped: the app stops it when the game ends, and starts it only on the first
turn of a game, so a timed game reopened by a takeback was played on to the
end with neither side's time running. With engine and app moves played the
moment they are indicated, a mate ends the game before the user has moved a
piece, which makes taking it back an ordinary step.

How a regression manifests
--------------------------
After the takeback in a timed game the clock is not running and
``on_clock_started`` was not called; or an untimed game starts a countdown.
"""

import chess
import pytest

from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.time_control import TimeControl
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    game_manager_on,
    play,
    take_back_by_hand,
)

FOOLS_MATE = [chess.Move.from_uci(uci) for uci in ("f2f3", "e7e5", "g2g4", "d8h4")]
CLOCK_CONTROLS = {
    "timed": (TimeControl.fischer_minutes(5, 0), True),
    "untimed": (TimeControl.sudden_death_minutes(0), False),
}


@pytest.fixture
def clock():
    reset_chess_clock()
    service = ChessClockService()
    yield service
    service.stop()


@pytest.mark.parametrize(
    ("time_control", "restarts"), CLOCK_CONTROLS.values(), ids=CLOCK_CONTROLS.keys()
)
def test_taking_back_a_mate_starts_the_clock_again_in_a_timed_game(
    monkeypatch, clock, time_control, restarts
):
    """1.f3 e5 2.g4 Qh4# by hand, the clock stopped as the app stops it, then Qh4 taken back.

    Regression: in the timed game the clock is still stopped and
    ``on_clock_started`` was not called; in the untimed game a clock start is
    reported or the clock reads running.
    """
    pieces = PhysicalPieces()
    gm = game_manager_on(monkeypatch, pieces, takebacks=[], clock_service=clock)
    gm.set_player_manager(PlayerManager(HumanPlayer(), HumanPlayer()))
    clock.configure(time_control)
    clock.start()
    started = []
    gm.on_clock_started = lambda: started.append(True)
    for move in FOOLS_MATE:
        play(gm, pieces, move)
    assert gm.is_game_over is True
    clock.stop()

    take_back_by_hand(gm, pieces)

    assert gm.is_game_over is False
    assert clock.is_running is restarts
    assert started == ([True] if restarts else [])
    gm.unsubscribe_game()
