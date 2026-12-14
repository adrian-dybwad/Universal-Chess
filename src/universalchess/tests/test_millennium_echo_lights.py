# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The board lights every square ChessLink echoes for a lifted piece.

Why these tests exist
---------------------
ChessLink lights the squares of the pieces the user lifts. The emulator turned
the LEDs off for a single lit square, so lifting d2 lit nothing, and drew two
lit squares as a from-to arrow, so lifting the queen on d1 and the king on e1
lit d1 to e1 as if it were a move. Each echoed square is now lit on its own; a
two-square move the app lights is still drawn from-to.

How a regression manifests
--------------------------
The LED log shows ``off`` for one echoed square, ``from_to`` for two echoed
squares, or ``array`` for the app's two-square move.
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
# A knight move: no square lies between, so no third square is fully lit.
APP_REPLY = (chess.G8, chess.F6)
QUEEN_CHECKS_ON_D1_FEN = "rnb1kbnr/ppp1pppp/8/8/2P5/8/PP2PPPP/RNBqKBNR w KQkq - 0 4"
LIFTED_QUEEN_AND_KING = (chess.D1, chess.E1)


class _RecordingBoard:
    """Board module stand-in that logs each LED call as ``(name, squares)``."""

    def __init__(self):
        self.calls: list[tuple[str, frozenset[int]]] = []

    def ledFromTo(self, from_square, to_square, **_kwargs):  # noqa: N802 - the board module's name
        self.calls.append(("from_to", frozenset((from_square, to_square))))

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


@pytest.mark.parametrize(
    ("fen", "lifted", "lit", "expected"),
    [
        pytest.param(START_FEN, LIFTED_PAWN, LIFTED_PAWN, "array", id="one-echoed-square"),
        pytest.param(
            QUEEN_CHECKS_ON_D1_FEN,
            LIFTED_QUEEN_AND_KING,
            LIFTED_QUEEN_AND_KING,
            "array",
            id="two-echoed-squares",
        ),
        pytest.param(AFTER_E4_FEN, (), APP_REPLY, "from_to", id="the-apps-move"),
    ],
)
def test_echoed_squares_are_lit_and_the_apps_move_is_drawn_from_to(
    board_leds, fen, lifted, lit, expected
):
    """Each L packet lights exactly its squares, drawn as squares unless it is the app's move.

    Regression: one echoed square turns the LEDs off, two are drawn as a
    from-to arrow, or the app's g8f6 loses its arrow.
    """
    emulator = Millennium(sendMessage_callback=lambda _data: None, manager=_Manager(fen, lifted))

    send(emulator, _lights(emulator, lit))

    assert board_leds.calls == [(expected, frozenset(lit))]
