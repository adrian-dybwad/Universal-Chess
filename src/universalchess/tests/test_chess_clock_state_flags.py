# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the clock state's started, running, and paused readings.

The clock service decides between "resume" and "restart", and whether a stop has
anything to stop, from whether the clock was started -- which stays true while
it is paused. ``is_running`` answers a different question (counting right now),
so the two must not be confused.
"""

from types import SimpleNamespace

import pytest

from universalchess.state.chess_clock import ChessClockState


@pytest.mark.parametrize(
    ("started", "paused", "is_started", "is_running"),
    [
        pytest.param(False, False, False, False, id="stopped"),
        pytest.param(True, False, True, True, id="counting"),
        pytest.param(True, True, True, False, id="paused"),
    ],
)
def test_a_paused_clock_is_started_but_not_running(started, paused, is_started, is_running):
    """``is_started`` stays true through a pause; ``is_running`` does not.

    How the regression manifests: a paused clock reads as not started, so
    resume restarts it (resetting the countdown) and stop reports nothing to
    stop; or a paused clock reads as running.
    """
    state = ChessClockState()
    state.set_running(started)
    state.set_paused(paused)

    assert (state.is_started, state.is_running, state.is_paused) == (
        is_started,
        is_running,
        paused,
    )


def test_the_clock_state_reports_the_game_it_follows():
    """The bound game is readable, and None before one is bound.

    How the regression manifests: the service cannot count the plies played,
    so the increment baseline treats an old game's moves as new.
    """
    state = ChessClockState()
    game = SimpleNamespace(turn_name="white", move_stack=[])

    assert state.game_state is None
    state.set_game_state(game)
    assert state.game_state is game
