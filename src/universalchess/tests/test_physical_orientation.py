# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which colour's pieces stand at the near end of the physical board.

Why these tests exist
---------------------
Player 1 Color named the colour set up at the near end (the end with the
e-paper), and the game, the diagram, and the panel turn all followed it. The
sensors and LEDs did not: every conversion between the controller's square
numbers and chess squares assumed White at the near end. With Black at the
near end a piece lifted from e7 was read as d2, and a hint for e7 lit d2, so
Black on the near side could not be played.

The swap is a 180-degree turn of the whole board (square ``s`` <-> ``63 - s``),
applied once where hardware square numbers become chess squares. Everything
above that boundary -- the game, correction, setup mode, the LED hints, and the
app emulators -- keeps speaking chess squares.

Hardware numbering
------------------
The controller numbers squares row by row from the far end: 0 = a8, 7 = h8,
56 = a1, 63 = h1, so a chess square on file ``f`` and rank ``r`` (both 0-based)
is hardware ``(7 - r) * 8 + f``. The constants below are written out so a test
does not reuse the conversion it is checking.
"""

import chess
import pytest

from universalchess.board import board
from universalchess.board.physical_orientation import orient_occupancy, orient_square
from universalchess.emulators.pegasus import FIELD_UPDATE_RESP, Pegasus
from universalchess.managers.events import EVENT_LIFT_PIECE
from universalchess.tests.board_events_harness import prepare_events_thread
from universalchess.utils.holders import Cell

WHITE_NEAR = True
BLACK_NEAR = False

# Hardware numbers of the physical places e2, e4, and d7 occupy when White is
# at the near end. With Black near, the piece on chess e2 stands where d7 does
# with White near, and chess e4 where d5 does: a 180-degree turn.
HW_E2_PLACE = 52  # file e (4), rank 2 (1): (7 - 1) * 8 + 4
HW_E4_PLACE = 36  # file e (4), rank 4 (3): (7 - 3) * 8 + 4
HW_D7_PLACE = 11  # file d (3), rank 7 (6): (7 - 6) * 8 + 3
HW_D5_PLACE = 27  # file d (3), rank 5 (4): (7 - 4) * 8 + 3

# Pegasus numbers squares the same way the controller does (0 = a8), so the
# wire number of a chess square equals the hardware number of its place with
# White near.
PEGASUS_WIRE_E2 = HW_E2_PLACE
PEGASUS_WIRE_D7 = HW_D7_PLACE

PIECE_AT_SECONDS = 1.0
LIFT = 0
SQUARE_COUNT = 64
PEGASUS_HEADER_BYTES = 3  # type, length hi, length lo


@pytest.fixture(autouse=True)
def _restore_white_near():
    """Leave the board as it starts, White near, whatever a test set."""
    yield
    board.set_white_near(white_near=WHITE_NEAR)


class _RecordingController:
    """The controller's LED and occupancy calls, recorded in hardware numbers.

    ``occupied_places`` are the hardware numbers a board-state read reports as
    occupied; every other place reads empty.
    """

    def __init__(self, occupied_places=()):
        self.calls = []
        self._occupied_places = set(occupied_places)

    def led(self, num, *_args, **_kwargs):
        self.calls.append(("led", num))

    def ledFromTo(self, lfrom, lto, *_args, **_kwargs):  # noqa: N802 - SyncCentaur's name
        self.calls.append(("ledFromTo", lfrom, lto))

    def ledArray(self, inarray, *_args, **_kwargs):  # noqa: N802 - SyncCentaur's name
        self.calls.append(("ledArray", list(inarray)))

    def request_response(self, _command):
        return bytes(1 if place in self._occupied_places else 0 for place in range(SQUARE_COUNT))


# -- the pure turn --------------------------------------------------------------


@pytest.mark.parametrize(
    ("square", "white_near", "expected"),
    [
        # White near is the identity, including square 0 and the last square.
        (chess.A1, WHITE_NEAR, chess.A1),
        (chess.E2, WHITE_NEAR, chess.E2),
        (chess.H8, WHITE_NEAR, chess.H8),
        # Black near turns the board: both file and rank are mirrored.
        (chess.A1, BLACK_NEAR, chess.H8),
        (chess.H8, BLACK_NEAR, chess.A1),
        (chess.H1, BLACK_NEAR, chess.A8),
        (chess.E2, BLACK_NEAR, chess.D7),
        (chess.E7, BLACK_NEAR, chess.D2),
    ],
)
def test_orient_square_turns_the_board_only_when_black_is_near(square, white_near, expected):
    """A square maps to itself with White near, and to its 180-degree twin with Black near.

    How a regression manifests: a mirror of only the ranks (e2 -> e7) or only
    the files (e2 -> d2) puts Black's king and queen on the wrong squares, so
    the d7/d2 rows fail while a1/h8 might still pass; an identity for Black near
    fails every Black-near row.
    """
    assert orient_square(square, white_near=white_near) == expected


def test_orient_square_with_black_near_is_its_own_inverse_and_a_permutation():
    """Turning twice returns every square, and no two squares share a place.

    The same function converts in both directions (sensor -> square and
    square -> LED), which is only correct if it is its own inverse. How a
    regression manifests: a square comes back different after two turns, or
    the turned squares are not all 64 distinct places (two squares would light
    the same LED and one square would never be read).
    """
    turned = [orient_square(square, white_near=BLACK_NEAR) for square in chess.SQUARES]

    assert sorted(turned) == list(chess.SQUARES)
    assert [orient_square(square, white_near=BLACK_NEAR) for square in turned] == list(
        chess.SQUARES
    )


@pytest.mark.parametrize(
    ("white_near", "expected_occupied"),
    [(WHITE_NEAR, [chess.E2]), (BLACK_NEAR, [chess.D7])],
)
def test_orient_occupancy_moves_each_reading_to_its_turned_square(white_near, expected_occupied):
    """One occupied place is reported on the square that place holds for this orientation.

    A single occupied square is used because the start position is symmetric
    under the turn and would pass with no turn at all. How a regression
    manifests: the occupied square stays on e2 with Black near, or the list
    loses its length or gains a second occupied square.
    """
    occupancy = [0] * SQUARE_COUNT
    occupancy[chess.E2] = 1

    oriented = orient_occupancy(occupancy, white_near=white_near)

    assert len(oriented) == SQUARE_COUNT
    assert [square for square, value in enumerate(oriented) if value] == expected_occupied


def test_orient_occupancy_of_an_empty_board_is_empty():
    """An empty board stays empty either way round.

    How a regression manifests: the turn fabricates an occupied square or
    shortens the list.
    """
    assert orient_occupancy([0] * SQUARE_COUNT, white_near=BLACK_NEAR) == [0] * SQUARE_COUNT


# -- the hardware boundary ------------------------------------------------------


@pytest.mark.parametrize(
    ("white_near", "expected_place"),
    [(WHITE_NEAR, HW_E2_PLACE), (BLACK_NEAR, HW_D7_PLACE)],
)
def test_led_lights_the_place_the_square_stands_on(monkeypatch, white_near, expected_place):
    """A single LED for e2 lights where e2's piece physically stands.

    How a regression manifests: with Black near, e2's LED lights the near-side
    e2 place (hardware 52), where Black's d7 pawn stands, so every hint and
    correction light points at the wrong piece.
    """
    controller = _RecordingController()
    monkeypatch.setattr(board, "_controller", Cell(controller))
    board.set_white_near(white_near=white_near)

    board.led(chess.E2)

    assert controller.calls == [("led", expected_place)]


@pytest.mark.parametrize(
    ("white_near", "expected_from", "expected_to"),
    [(WHITE_NEAR, HW_E2_PLACE, HW_E4_PLACE), (BLACK_NEAR, HW_D7_PLACE, HW_D5_PLACE)],
)
def test_led_from_to_lights_both_places_of_the_move(
    monkeypatch, white_near, expected_from, expected_to
):
    """A from/to hint for e2-e4 lights the two places those squares stand on.

    How a regression manifests: with Black near, the hint lights e2 and e4 on
    the near side, a move of Black's d-pawn, instead of the far-side squares
    where White's e-pawn actually is.
    """
    controller = _RecordingController()
    monkeypatch.setattr(board, "_controller", Cell(controller))
    board.set_white_near(white_near=white_near)

    board.ledFromTo(chess.E2, chess.E4)

    assert controller.calls == [("ledFromTo", expected_from, expected_to)]


@pytest.mark.parametrize(
    ("white_near", "expected_place"),
    [(WHITE_NEAR, HW_E2_PLACE), (BLACK_NEAR, HW_D7_PLACE)],
)
def test_led_array_lights_the_place_each_square_stands_on(monkeypatch, white_near, expected_place):
    """A lit set of squares (setup and correction guidance) follows the turn too.

    How a regression manifests: the array path is missed while led/ledFromTo
    are turned, so correction mode lights the near-side square while a single
    hint lights the far-side one.
    """
    controller = _RecordingController()
    monkeypatch.setattr(board, "_controller", Cell(controller))
    board.set_white_near(white_near=white_near)

    board.ledArray([chess.E2])

    assert controller.calls == [("ledArray", [expected_place])]


@pytest.mark.parametrize(
    ("white_near", "expected_occupied"),
    [(WHITE_NEAR, [chess.E2]), (BLACK_NEAR, [chess.D7])],
)
def test_board_state_reports_a_piece_on_the_square_its_place_holds(
    monkeypatch, white_near, expected_occupied
):
    """An occupancy read names the chess square each physical place holds.

    The game compares this with its position to confirm a move and to drive
    correction. How a regression manifests: with Black near, a piece on the
    near-side e2 place is reported on e2 instead of d7, so a correct board
    reads as wrong and correction asks for pieces that are already in place.
    """
    monkeypatch.setattr(board, "_controller", Cell(_RecordingController([HW_E2_PLACE])))
    board.set_white_near(white_near=white_near)

    state = board.getChessState()

    assert len(state) == SQUARE_COUNT
    assert [square for square, value in enumerate(state) if value] == expected_occupied


@pytest.mark.parametrize(
    ("white_near", "expected_square"),
    [(WHITE_NEAR, chess.E2), (BLACK_NEAR, chess.D7)],
)
def test_lifted_piece_is_reported_on_the_square_its_place_holds(
    monkeypatch, white_near, expected_square
):
    """A lift on the sensor at the near-side e2 place reaches the game as that place's square.

    Driven through the events thread, the path every physical lift and place
    takes. How a regression manifests: with Black near, lifting Black's d7 pawn
    (standing on the near-side e2 place) reaches the game as e2, so Black's
    first move is read as an illegal White move.
    """
    run_events = prepare_events_thread(monkeypatch)
    board.set_white_near(white_near=white_near)
    pieces = []

    def lift_near_e2_place(controller):
        controller.piece_listener(LIFT, HW_E2_PLACE, 0)

    run_events(
        script=[(PIECE_AT_SECONDS, lift_near_e2_place)],
        fieldcallback=lambda event, square, _time: pieces.append((event, square)),
    )

    assert pieces == [(LIFT, expected_square)]


# -- Pegasus app emulation -------------------------------------------------------


def _sent_packets():
    sent = []
    return sent, lambda data: sent.append(bytes(data))


@pytest.mark.parametrize(
    ("white_near", "expected_wire_square"),
    [(WHITE_NEAR, PEGASUS_WIRE_E2), (BLACK_NEAR, PEGASUS_WIRE_D7)],
)
def test_pegasus_board_dump_without_a_game_reports_chess_squares(
    monkeypatch, white_near, expected_wire_square
):
    """With no game running, a Pegasus board dump sends the turned occupancy.

    The app reasons in chess squares: it must see the piece on the near-side
    e2 place as d7 when Black is near, the same as the game would. How a
    regression manifests: the dump forwards the controller's raw bytes, so the
    app is told White's e-pawn is on e2 while it stands on the far side.
    """
    monkeypatch.setattr(board, "_controller", Cell(_RecordingController([HW_E2_PLACE])))
    board.set_white_near(white_near=white_near)
    sent, send = _sent_packets()

    assert Pegasus(sendMessage_callback=send, manager=None).board_dump() is True

    [packet] = sent
    occupancy = packet[PEGASUS_HEADER_BYTES:]
    assert len(occupancy) == SQUARE_COUNT
    assert [index for index, value in enumerate(occupancy) if value] == [expected_wire_square]


def test_pegasus_field_update_is_not_turned_a_second_time():
    """A piece event the game already turned reaches the app on its own chess square.

    This is a guard on where the turn lives, not a red test: it passes before
    and after the change. Pegasus encodes a chess square with the same rank
    flip the controller uses, so a turn placed inside that shared flip would be
    applied twice for the app. How a regression manifests: with Black near, the
    app is told about e2's opposite square (d7, wire 11) instead of e2 (wire 52).
    """
    board.set_white_near(white_near=BLACK_NEAR)
    sent, send = _sent_packets()

    Pegasus(sendMessage_callback=send, manager=None).handle_manager_event(
        EVENT_LIFT_PIECE, LIFT, chess.E2, None
    )

    assert sent == [bytes([FIELD_UPDATE_RESP, 0, PEGASUS_HEADER_BYTES + 2, PEGASUS_WIRE_E2, LIFT])]
