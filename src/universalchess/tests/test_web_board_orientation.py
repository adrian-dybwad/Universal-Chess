# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The web board is drawn from the same side as the e-paper diagram.

Why these tests exist
---------------------
The web Board tab always drew White at the bottom. The game broadcast carried no
orientation, so with White on the far side (Black on player 1, or a lone human
seated as Black, or a Lichess game assigned Black) the web board was upside down
relative to the e-paper diagram and the pieces on the board. The DisplayManager
now publishes the orientation its diagram uses, the broadcast carries it as
``board_from_black``, and a change -- the Lichess colour arriving after the seek
-- is broadcast at once rather than on the next move.
"""

from typing import NamedTuple
from unittest.mock import MagicMock, call

import pytest

import universalchess.managers.display as display_module
from universalchess.epaper.orientation import color_is_black
from universalchess.players.human import HumanPlayer
from universalchess.players.lichess import LichessPlayer
from universalchess.players.lichess.session import LichessPlaySession
from universalchess.players.manager import PlayerManager
from universalchess.state.diagram_orientation import DiagramOrientationState
from universalchess.tests.chess_game_service_fixture import make_broadcast_service

ORIENTATIONS = [
    pytest.param(True, id="black-at-the-bottom"),
    pytest.param(False, id="white-at-the-bottom"),
]

UPRIGHT_DEGREES = 0
TURNED_DEGREES = 180


class _LichessSeat(NamedTuple):
    """The physical setup, the assigned colour, and what the player should see."""

    player1_color: str
    assigned_color: str
    diagram_bottom_color: str
    panel_degrees: int


def _broadcast_orientations(calls):
    return [call["board_from_black"] for call in calls]


@pytest.fixture
def orientation(monkeypatch):
    """A fresh orientation state that the DisplayManager under test publishes to."""
    state = DiagramOrientationState()
    monkeypatch.setattr(display_module, "get_diagram_orientation", lambda: state)
    return state


@pytest.fixture
def panel(monkeypatch):
    """A stand-in e-paper panel that records the content rotation it is given."""
    stand_in = MagicMock()
    monkeypatch.setattr(display_module.board, "display_manager", stand_in)
    return stand_in


@pytest.mark.parametrize("board_from_black", ORIENTATIONS)
def test_the_broadcast_carries_the_diagram_orientation(board_from_black):
    """Each broadcast states which colour the diagram draws at the bottom.

    Why: the web has no other way to learn the seat; it cannot derive it from the
    players, because the rule (near-side colour, or the lone seated human's, or
    the Lichess assignment) lives on the board.

    How the regression manifests: the key is missing (KeyError), or it reports
    the default instead of the published orientation.
    """
    orientation = DiagramOrientationState()
    orientation.set_board_from_black(board_from_black)
    service, _state, calls = make_broadcast_service(diagram_orientation=lambda: orientation)

    service.broadcast_state()

    assert _broadcast_orientations(calls) == [board_from_black]


def test_turning_the_diagram_broadcasts_the_new_orientation():
    """A turn of the diagram reaches the web without waiting for a move.

    Why: a Lichess game learns its colour after the display is built, and the
    first move may be minutes away; until then the web would show the board
    from the wrong side.

    How the regression manifests: no broadcast follows the change (empty list),
    or the broadcast carries the old orientation (``[False]``).
    """
    orientation = DiagramOrientationState()
    _service, _state, calls = make_broadcast_service(diagram_orientation=lambda: orientation)

    orientation.set_board_from_black(True)

    assert _broadcast_orientations(calls) == [True]


def test_setting_the_same_orientation_broadcasts_nothing():
    """Re-applying the current orientation does not send the web a duplicate state.

    Why: the Lichess session re-applies the orientation it was built with when
    the assigned colour matches; a broadcast per call would make every web client
    re-render for no change.

    How the regression manifests: one broadcast is recorded.
    """
    orientation = DiagramOrientationState()
    _service, _state, calls = make_broadcast_service(diagram_orientation=lambda: orientation)

    orientation.set_board_from_black(orientation.board_from_black)

    assert calls == []


@pytest.mark.usefixtures("panel")
@pytest.mark.parametrize("board_from_black", ORIENTATIONS)
def test_a_new_game_display_publishes_its_diagram_orientation(
    display_manager_factory, orientation, board_from_black
):
    """The orientation a game starts with is the one the web is told.

    Why: local games fix the orientation in the DisplayManager constructor
    (near-side colour, or the lone seated human's), so the constructor must
    publish it, overwriting whatever the previous game left.

    How the regression manifests: the state keeps the previous game's value,
    which this test seeds as the opposite of the new one.
    """
    orientation.set_board_from_black(not board_from_black)

    display_manager_factory(defer_widgets=True, flip_board=board_from_black)

    assert orientation.board_from_black is board_from_black


@pytest.mark.usefixtures("panel")
@pytest.mark.parametrize("board_from_black", ORIENTATIONS)
def test_a_later_turn_of_the_display_is_published(
    display_manager_factory, orientation, board_from_black
):
    """``set_orientation`` -- the Lichess assigned colour -- is published too.

    Why: a Lichess display is built before the colour is known and turned once
    it arrives; publishing only from the constructor would leave the web on the
    pre-assignment side.

    How the regression manifests: the state keeps the constructor's value.
    """
    dm, _ = display_manager_factory(defer_widgets=True, flip_board=not board_from_black)

    dm.set_orientation(board_from_black=board_from_black, face_far_end=False)

    assert orientation.board_from_black is board_from_black


@pytest.mark.parametrize(
    "seat",
    [
        pytest.param(
            _LichessSeat("white", "white", "white", UPRIGHT_DEGREES), id="white-near-plays-white"
        ),
        pytest.param(
            _LichessSeat("white", "black", "black", TURNED_DEGREES), id="white-near-plays-black-far"
        ),
        pytest.param(
            _LichessSeat("black", "black", "black", UPRIGHT_DEGREES), id="black-near-plays-black"
        ),
        pytest.param(
            _LichessSeat("black", "white", "white", TURNED_DEGREES), id="black-near-plays-white-far"
        ),
    ],
)
def test_a_lichess_colour_on_the_far_side_turns_the_screen_and_the_web_board(
    monkeypatch, display_manager_factory, orientation, panel, seat
):
    """Lichess plays the pieces where they stand; the player turns the board.

    Why: the pieces are not set up again for the assigned colour. A player given
    the far-side colour turns the whole board round, so the far side becomes
    their near side: the screen turns 180 and the diagram and the web board are
    both drawn from their colour. The display is built from ``player1.color``
    alone (the colour is unknown during the seek) and turned when the stream
    names it.

    How the regression manifests: the web keeps the seek-time orientation
    (``board_from_black`` equals ``player1.color`` instead of the assigned
    colour), or the screen stays upright for a far-side player, or turns for a
    near-side one.
    """
    monkeypatch.setattr(
        "universalchess.players.lichess.session.threading.Timer",
        lambda *_args, **_kwargs: MagicMock(),
    )
    display, _ = display_manager_factory(
        defer_widgets=True, flip_board=color_is_black(seat.player1_color)
    )
    remote = LichessPlayer()
    remote._player_is_white = seat.assigned_color == "white"
    human = HumanPlayer()
    session = LichessPlaySession.from_players(human, remote)
    session.attach(
        player_manager=PlayerManager(human, remote),
        game_display=display,
        panel=MagicMock(),
        info_overlay=MagicMock(),
        menu_manager=MagicMock(),
        beep=lambda *_: None,
        set_game_result=lambda *_: None,
        splash_seconds=5.0,
        show_started_splash=lambda *_: None,
        player1_color=seat.player1_color,
    )

    session._on_connected()

    assert orientation.board_from_black is color_is_black(seat.diagram_bottom_color)
    assert panel.set_content_rotation.call_args == call(seat.panel_degrees)
