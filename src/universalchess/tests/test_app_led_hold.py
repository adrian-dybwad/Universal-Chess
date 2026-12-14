# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""An app's LED commands wait while UC's correction guidance is on the board.

Why these tests exist
---------------------
Correction now runs during an app session. Its guidance lights the squares the
pieces must go back to, while the app keeps sending its own LED commands (HIARCS
blinks the destination of a refused move every few hundred milliseconds). Each
emulator painted those commands straight to the board, erasing the guidance the
user was following.

While the manager reports it is guiding the pieces, an emulator keeps the app's
latest command instead of painting it, and paints it with the first piece event
it forwards after guidance has ended.

Guidance can also begin after the app's lights were painted: in a Chessnut game
the user castled, the app lit its reply before the rook had moved, and that
reply entered correction, whose guidance replaced the reply on the board. The
app sends a steady indication once, so the emulator repaints its latest command
whenever the manager's guidance count shows guidance has run since that command
was painted.

Lights of a move the game itself played are the exception: correction shows
that move, so the emulator forgets them instead of holding them.

How a regression manifests
--------------------------
Board LED calls are recorded while guiding (the app overwrote the guidance); the
app's lights never return after correction, whether they arrived during it or
before it began; a command painted at once is painted again on the next piece
event; the lights of a move the game played are painted at all.
"""

from unittest.mock import MagicMock

import chess
import pytest

from universalchess.emulators import chessnut as chessnut_module
from universalchess.emulators import millennium as millennium_module
from universalchess.emulators import pegasus as pegasus_module
from universalchess.emulators.chessnut import Chessnut
from universalchess.emulators.millennium import Millennium
from universalchess.emulators.pegasus import Pegasus
from universalchess.managers.events import EVENT_PLACE_PIECE

AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
OCCUPANCY_AFTER_E4 = [
    0 if square == chess.E2 else 1 if square == chess.E4 else int(square < 16 or square >= 48)
    for square in chess.SQUARES
]
APP_REPLY_SQUARES = (chess.E7, chess.E5)
LED_INTENSITY = 5
PEGASUS_LED_SPEED = 7
PEGASUS_APP_INTENSITY = 5
PIECE_PLACE = 1


class _RecordingBoard:
    """Board module stand-in recording every LED call."""

    def __init__(self):
        self.calls = []

    def ledFromTo(self, from_square, to_square, **_kwargs):
        self.calls.append(("ledFromTo", from_square, to_square))

    def ledArray(self, squares, **_kwargs):
        self.calls.append(("ledArray", tuple(squares)))

    def led(self, square, **_kwargs):
        self.calls.append(("led", square))

    def ledsOff(self):
        self.calls.append(("ledsOff",))


@pytest.fixture(autouse=True)
def board_stub(monkeypatch):
    stub = _RecordingBoard()
    for module in (millennium_module, pegasus_module, chessnut_module):
        monkeypatch.setattr(module, "board", stub)
        monkeypatch.setattr(module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    monkeypatch.setattr(pegasus_module, "get_pegasus_override_brightness", lambda: True)
    return stub


@pytest.fixture
def manager():
    """GameManager stand-in after e2e4; not guiding the pieces until a test says so.

    It plays none of the lit moves (``indicate_app_move`` is False) unless a
    test says so: lights the game does not show itself are the app's to paint.
    """
    stub = MagicMock()
    stub.get_fen.return_value = AFTER_E4_FEN
    stub.reported_occupancy.return_value = list(OCCUPANCY_AFTER_E4)
    stub.is_guiding_physical_board = False
    stub.board_guidance_count = 0
    stub.indicate_app_move.return_value = False
    return stub


def _start_guidance(manager):
    """Correction begins: the manager counts it and guides the pieces."""
    manager.board_guidance_count += 1
    manager.is_guiding_physical_board = True


def _hardware_index(square):
    """Pegasus hardware order (0=a8) for a chess square (0=a1)."""
    return (7 - chess.square_rank(square)) * 8 + chess.square_file(square)


def _millennium_lights(emulator, squares):
    codes = [0] * 81
    for square in squares:
        for index in emulator.square_led_indices(chess.square_name(square)):
            codes[index] = 0xFF
    emulator.handle_l([ord(char) for char in "00" + "".join(f"{code:02X}" for code in codes)])


def _pegasus_lights(emulator, squares):
    if not squares:
        emulator.led_control([0])
        return
    fields = [_hardware_index(square) for square in squares]
    emulator.led_control([5, PEGASUS_LED_SPEED, 0, PEGASUS_APP_INTENSITY, *fields])


def _chessnut_lights(emulator, squares):
    rows = [0] * 8
    for square in squares:
        rows[7 - chess.square_rank(square)] |= 1 << (7 - chess.square_file(square))
    emulator._handle_led_command(rows)


EMULATORS = [
    pytest.param(Millennium, _millennium_lights, id="millennium"),
    pytest.param(Pegasus, _pegasus_lights, id="pegasus"),
    pytest.param(Chessnut, _chessnut_lights, id="chessnut"),
]
COMMANDS = [
    pytest.param(APP_REPLY_SQUARES, id="move-lights"),
    pytest.param((), id="all-off"),
]


def _painted_unguided(emulator_class, send_lights, squares, manager, board_stub):
    """The LED calls ``squares`` produces when nothing holds them."""
    send_lights(emulator_class(sendMessage_callback=MagicMock(), manager=manager), squares)
    painted = list(board_stub.calls)
    board_stub.calls.clear()
    return painted


@pytest.mark.parametrize("squares", COMMANDS)
@pytest.mark.parametrize("emulator_class,send_lights", EMULATORS)
def test_app_lights_wait_while_uc_guides_the_pieces(
    emulator_class, send_lights, squares, manager, board_stub
):
    """No app LED command reaches the board while correction guidance is showing.

    An all-off is held too: painted, it blanks the guidance as surely as lights.
    Regression: board_stub.calls is not empty.
    """
    emulator = emulator_class(sendMessage_callback=MagicMock(), manager=manager)
    _start_guidance(manager)

    send_lights(emulator, squares)

    assert board_stub.calls == []


@pytest.mark.parametrize("squares", COMMANDS)
@pytest.mark.parametrize("emulator_class,send_lights", EMULATORS)
def test_held_app_lights_are_painted_when_guidance_ends(
    emulator_class, send_lights, squares, manager, board_stub
):
    """The first piece event after correction paints the app's latest command.

    The app does not resend a steady move indication on its own, so without the
    repaint the board stays dark until the app next changes its lights.
    Regression: calls after the piece event differ from an unguided paint.
    """
    expected = _painted_unguided(emulator_class, send_lights, squares, manager, board_stub)
    emulator = emulator_class(sendMessage_callback=MagicMock(), manager=manager)
    _start_guidance(manager)
    send_lights(emulator, squares)
    board_stub.calls.clear()

    manager.is_guiding_physical_board = False
    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E7, None)

    assert expected
    assert board_stub.calls == expected


@pytest.mark.parametrize("squares", COMMANDS)
@pytest.mark.parametrize("emulator_class,send_lights", EMULATORS)
def test_lights_painted_before_guidance_began_are_repainted_when_it_ends(
    emulator_class, send_lights, squares, manager, board_stub
):
    """Guidance that replaced the app's lights gives them back when it ends.

    The Chessnut castle: the reply was painted, then correction guided the rook
    over it. Nothing was held, so nothing came back and the board stayed dark.
    The piece event during guidance must not paint (it would cover the guidance).
    Regression: calls after the final piece event are empty instead of matching
    an unguided paint, or calls appear during guidance.
    """
    expected = _painted_unguided(emulator_class, send_lights, squares, manager, board_stub)
    emulator = emulator_class(sendMessage_callback=MagicMock(), manager=manager)
    send_lights(emulator, squares)
    board_stub.calls.clear()
    _start_guidance(manager)

    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.G1, None)
    assert board_stub.calls == []

    manager.is_guiding_physical_board = False
    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.F1, None)

    assert expected
    assert board_stub.calls == expected


@pytest.mark.parametrize(("emulator_class", "send_lights"), EMULATORS)
def test_lights_of_a_move_the_game_played_are_never_painted(
    emulator_class, send_lights, manager, board_stub
):
    """The game played the lit e7e5 and guides it; its lights are painted neither now nor after.

    Earlier lights, painted before, must not come back either. Regression:
    board_stub.calls holds the app's lights after the command, or after the
    first piece event once the guidance has ended.
    """
    emulator = emulator_class(sendMessage_callback=MagicMock(), manager=manager)
    send_lights(emulator, ())
    board_stub.calls.clear()
    manager.indicate_app_move.return_value = True

    send_lights(emulator, APP_REPLY_SQUARES)
    _start_guidance(manager)
    assert board_stub.calls == []

    manager.is_guiding_physical_board = False
    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E5, None)

    assert board_stub.calls == []
    manager.indicate_app_move.assert_called_once()


@pytest.mark.parametrize("emulator_class,send_lights", EMULATORS)
def test_lights_painted_at_once_are_not_repainted_by_piece_events(
    emulator_class, send_lights, manager, board_stub
):
    """Without guidance a command paints once; a later piece event paints nothing.

    Regression: the piece event repeats the paint, which on Millennium restarts
    the LED animation on every lift and place.
    """
    emulator = emulator_class(sendMessage_callback=MagicMock(), manager=manager)
    send_lights(emulator, APP_REPLY_SQUARES)
    painted = list(board_stub.calls)

    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E7, None)

    assert painted
    assert board_stub.calls == painted
