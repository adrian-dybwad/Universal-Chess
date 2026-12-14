# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The board shows a ChessLink app's move from its square to its destination, and lights its echoes.

Why these tests exist
---------------------
The emulator drew a two-square L packet from-to in the order it lists fully
lit squares, file by file from a1, not in the order of the move: the app's
g8f6 was drawn from f6 to g8, and every Black pawn push backwards. A straight
two-square move (e7e5) lights the square between as well, so it was shown as
three squares with no direction. The arrow now comes from the move the lights
decode to.

ChessLink also lights the squares of the pieces the user lifts. The emulator
turned the LEDs off for a single lit square, so lifting d2 lit nothing, and
drew two lit squares as a move, so lifting the queen on d1 and the king on e1
lit d1 to e1. Each echoed square is now lit on its own.

How a regression manifests
--------------------------
The LED log shows ``from_to`` with the squares swapped, ``array`` for the
app's move, ``off`` for one echoed square, or ``from_to`` for two echoed
squares.
"""

import chess
import pytest

from universalchess.emulators import millennium as millennium_module
from universalchess.emulators.millennium import Millennium
from universalchess.tests.millennium_wire import send

LED_INTENSITY = 5
LED_CODE_ON = 0xFF
LED_COUNT = 81
SLOT_TIME = "00"
START_FEN = chess.STARTING_FEN
LIFTED_PAWN = (chess.D2,)
AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
# Toward an earlier file: listed file by file, f6 comes before g8.
APP_KNIGHT_REPLY = chess.Move.from_uci("g8f6")
# Down the board: e5 is listed before e7, and e6 between is fully lit too.
APP_PAWN_REPLY = chess.Move.from_uci("e7e5")
QUEEN_CHECKS_ON_D1_FEN = "rnb1kbnr/ppp1pppp/8/8/2P5/8/PP2PPPP/RNBqKBNR w KQkq - 0 4"
LIFTED_QUEEN_AND_KING = (chess.D1, chess.E1)


class _RecordingBoard:
    """Board module stand-in that logs each LED call: from-to in order, arrays as sets."""

    def __init__(self):
        self.calls: list[tuple] = []

    def ledFromTo(self, from_square, to_square, **_kwargs):  # noqa: N802 - the board module's name
        self.calls.append(("from_to", (from_square, to_square)))

    def ledArray(self, squares, **_kwargs):  # noqa: N802 - the board module's name
        self.calls.append(("array", frozenset(squares)))

    def ledsOff(self):  # noqa: N802 - the board module's name
        self.calls.append(("off", frozenset()))


class _Manager:
    """GameManager stand-in: the game at ``fen`` with ``lifted`` pieces off the board."""

    def __init__(self, fen, lifted):
        self._fen = fen
        self._lifted = set(lifted)
        self.is_guiding_physical_board = False
        self.board_guidance_count = 0
        self.indicated: list[set[int]] = []

    def get_fen(self):
        return self._fen

    def lifted_squares(self):
        return set(self._lifted)

    def reported_occupancy(self):
        board = chess.Board(self._fen)
        return [
            int(board.piece_at(square) is not None and square not in self._lifted)
            for square in chess.SQUARES
        ]

    def indicate_app_move(self, squares):
        self.indicated.append(set(squares))


@pytest.fixture
def board_leds(monkeypatch):
    recorder = _RecordingBoard()
    monkeypatch.setattr(millennium_module, "board", recorder)
    monkeypatch.setattr(millennium_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    return recorder


def _lights(emulator, squares):
    """An L command lighting all four corners of each of ``squares``."""
    codes = [0] * LED_COUNT
    for square in squares:
        for index in emulator.square_led_indices(chess.square_name(square)):
            codes[index] = LED_CODE_ON
    return "L" + SLOT_TIME + "".join(f"{code:02X}" for code in codes)


def _arrow(move):
    return ("from_to", (move.from_square, move.to_square))


@pytest.mark.parametrize(
    ("fen", "lifted", "lit", "expected"),
    [
        pytest.param(
            START_FEN,
            LIFTED_PAWN,
            LIFTED_PAWN,
            ("array", frozenset(LIFTED_PAWN)),
            id="one-echoed-square",
        ),
        pytest.param(
            QUEEN_CHECKS_ON_D1_FEN,
            LIFTED_QUEEN_AND_KING,
            LIFTED_QUEEN_AND_KING,
            ("array", frozenset(LIFTED_QUEEN_AND_KING)),
            id="two-echoed-squares",
        ),
        pytest.param(
            AFTER_E4_FEN,
            (),
            (APP_KNIGHT_REPLY.from_square, APP_KNIGHT_REPLY.to_square),
            _arrow(APP_KNIGHT_REPLY),
            id="knight-move-toward-an-earlier-file",
        ),
        pytest.param(
            AFTER_E4_FEN,
            (),
            (APP_PAWN_REPLY.from_square, APP_PAWN_REPLY.to_square),
            _arrow(APP_PAWN_REPLY),
            id="pawn-push-down-the-board",
        ),
    ],
)
def test_the_apps_move_is_drawn_from_its_square_and_echoes_are_lit(
    board_leds, fen, lifted, lit, expected
):
    """Each L packet lights the board once: the app's move as an arrow, anything else as squares.

    Regression: the arrow runs from destination to source, e7e5 is three
    squares, one echoed square turns the LEDs off, or two are drawn as a move.
    """
    emulator = Millennium(sendMessage_callback=lambda _data: None, manager=_Manager(fen, lifted))

    send(emulator, _lights(emulator, lit))

    assert board_leds.calls == [expected]
