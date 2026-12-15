# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A connected app's lit move enters the game at once; correction shows it on the board.

Why these tests exist
---------------------
The move an app lit used to wait as its seat's pending move until the user made
it, and the app's own lights were the only guide. Engine and Lichess moves now
enter the game when they are indicated and correction guides the pieces after
them; an app's move takes the same path so every opponent behaves alike.

That changes what the app is shown. Its move is in the game before the pieces
follow, so it is told of the move as the web board tells it of a web move, and
the pieces being moved after it are not reported, as the pieces put back after
web play are not. UC's correction shows the move, so the emulator does not
paint the app's lights for it, and does not paint them again once correction
ends. A lit promotion carries no piece, so the user is asked for it as soon as
the app lights the move; an answer that comes after the app has left plays
nothing.

Every move made on the board ends with UC's flash of its landing square, the
user's as well as the app's. The DGT app echoes the user's move as the source
then the destination, each for a moment, then turns everything off. Painted, the
echo left the source square as the user's move's mark, while the app's move was
marked on its destination. Lights that fall only on the squares of the move just
made show a move UC already marks, so they are not painted. ChessLink's echo of
a lifted piece is still painted, even when the piece stands on such a square.

How a regression manifests
--------------------------
The lit move is missing from ``move_stack`` until the pieces move, or a later
light adds a second move; correction is off or its from/to is not the app's
move; the app hears the physical transcription, or is not told its move was
made; the emulator paints the app's lights for the move, before or after the
transcription; the promotion picker is not asked until the pawn moves, or a
pick after the app left is played; the user's move gets no landing flash in a
session, the DGT app's echo of it reaches the board, or a lifted piece's echo
is not painted.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import chess
import pytest

from universalchess.board.piece_events import PIECE_LIFT, piece_events_for_move
from universalchess.emulators import chessnut as chessnut_module
from universalchess.emulators import pegasus as pegasus_module
from universalchess.emulators.chessnut import Chessnut
from universalchess.emulators.pegasus import Pegasus
from universalchess.managers.events import EVENT_LIFT_PIECE
from universalchess.managers.protocol import ProtocolManager
from universalchess.players.engine import EnginePlayer
from universalchess.players.human import HumanPlayer
from universalchess.players.manager import PlayerManager
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.tests.physical_pieces import (
    ImmediateTaskWorker,
    PhysicalPieces,
    game_manager_on,
    recording_leds,
    slide,
)

USER_MOVE = chess.Move.from_uci("e2e4")
APP_MOVE = chess.Move.from_uci("c7c5")
OTHER_LIT_MOVE = chess.Move.from_uci("g8f6")
USERS_NEXT_MOVE = chess.Move.from_uci("g1f3")
PROMOTION_FEN = "4k3/8/8/8/8/8/1p6/4K3 b - - 0 1"
LIT_PROMOTION = chess.Move.from_uci("b2b1")
PICKED_PIECE = "n"
PICKED_PROMOTION = chess.Move.from_uci("b2b1n")
LED_INTENSITY = 5
CASTLING_FEN = "4k3/8/8/8/8/8/8/4K2R w K - 0 1"
USER_CASTLING = chess.Move.from_uci("e1g1")
# The DGT app's LED packets after the user's 1.e4, as logged on a Pegasus:
# pulse e2, pulse e4 (hardware order, 0 = a8), then all off.
DGT_ECHO_OF_E2E4 = ([5, 3, 0, 5, 52, 52], [5, 3, 0, 5, 36, 36], [0])


class DeferredTaskWorker:
    """Keeps each submitted task until ``run_all``: a promotion picker not yet answered."""

    def __init__(self):
        self.tasks = []

    def start(self):
        pass

    def submit(self, task):
        self.tasks.append(task)

    def run_all(self):
        tasks, self.tasks = self.tasks, []
        for task in tasks:
            task()


def _occupancy_of(fen):
    board = chess.Board(fen)
    return bytearray(1 if board.piece_at(square) else 0 for square in chess.SQUARES)


def _lit(move):
    return {move.from_square, move.to_square}


def _chessnut_lights(move):
    """The Chessnut LED matrix lighting ``move``: byte 0 is rank 8, bit 7 file a."""
    rows = [0] * 8
    for square in (move.from_square, move.to_square):
        rows[7 - chess.square_rank(square)] |= 1 << (7 - chess.square_file(square))
    return rows


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def lit():
    return []


@pytest.fixture
def connect_app(monkeypatch, pieces, lit):
    """Build a GameManager, seat an app on Black over Millennium, and start the session.

    The setup is Human White v. engine Black, so the app takes Black. Extra
    keyword arguments go to the GameManager. Each manager owns a fresh clock
    service, stopped on teardown with the manager.
    """
    built = []

    def build(**manager_options):
        reset_chess_clock()
        clock = ChessClockService()
        gm = game_manager_on(
            monkeypatch,
            pieces,
            takebacks=[],
            leds=recording_leds(lit),
            clock_service=clock,
            **manager_options,
        )
        engine = EnginePlayer()
        engine.start = lambda: True
        protocol = ProtocolManager(game_manager=gm)
        protocol.set_player_manager(PlayerManager(HumanPlayer(), engine))
        protocol.on_protocol_detected(ProtocolManager.CLIENT_MILLENNIUM)
        gm.set_remote_app_session(True)
        built.append(SimpleNamespace(gm=gm, clock=clock))
        return gm

    yield build
    for item in built:
        item.gm.unsubscribe_game()
        item.clock.stop()


@pytest.fixture
def app_to_move(connect_app, pieces, lit):
    """The user has played 1.e4 on the board, so it is the app's turn; ``lit`` is cleared."""
    gm = connect_app()
    slide(gm, pieces, USER_MOVE)
    assert gm.chess_board.move_stack == [USER_MOVE]
    lit.clear()
    return gm


def _start_from(gm, pieces, fen):
    gm._game_state.set_position(fen)  # noqa: SLF001 - no public setter for a mid-game position
    pieces.board = chess.Board(fen)


def test_the_apps_lit_move_is_played_at_once_and_shown_by_correction(app_to_move, lit):
    """HIARCS lighting c7c5 puts 1...c5 in the game; UC's correction lights c7-c5.

    LEDs are UC's during a session only while it guides the pieces, so the
    guidance must be live. Regression: move_stack lacks c7c5 until the pawn
    moves, correction is off (UC is not guiding), or the last light is not
    c7-c5.
    """
    app_to_move.indicate_app_move(_lit(APP_MOVE))

    assert app_to_move.chess_board.move_stack == [USER_MOVE, APP_MOVE]
    assert app_to_move.correction_mode.is_active is True
    assert app_to_move.is_guiding_physical_board is True
    name, args = lit[-1]
    assert (name, args[:2]) == ("from_to", (APP_MOVE.from_square, APP_MOVE.to_square))


def test_lights_after_the_apps_move_was_played_play_nothing_more(app_to_move):
    """HIARCS repeats its lights and echoes lifted pieces; none of that is a further move.

    Regression: g8f6 (or c7c5 again) is added to move_stack.
    """
    app_to_move.indicate_app_move(_lit(APP_MOVE))

    app_to_move.indicate_app_move(_lit(OTHER_LIT_MOVE))
    app_to_move.indicate_app_move(_lit(APP_MOVE))

    assert app_to_move.chess_board.move_stack == [USER_MOVE, APP_MOVE]


def test_the_app_is_told_its_move_was_made_as_the_web_board_tells_it(app_to_move):
    """The app hears c7c5's lift and place when UC plays it, as for a move played on the web board.

    Pegasus apps follow the board through field events alone, so without them
    the DGT app's board stays a move behind. Regression: no events are
    reported, or they are not the move's own lift and place.
    """
    reported = []
    app_to_move.on_web_piece_event = lambda piece_event, field: reported.append(
        (piece_event, field)
    )
    before = app_to_move.chess_board.copy()

    app_to_move.indicate_app_move(_lit(APP_MOVE))

    assert reported == piece_events_for_move(before, APP_MOVE)


def test_making_the_apps_move_on_the_board_is_kept_from_the_app(app_to_move, pieces):
    """While the pieces follow the app's move, the app sees the game's position, not the pieces.

    The app has already played c7c5; the pawn being moved after it is not a
    move, and reporting the empty c5 would tell the app its pawn was lifted.
    Regression: physical events are not withheld, the reported occupancy is the
    pieces' during the transcription, correction stays on after it, or the move
    is recorded twice.
    """
    app_to_move.indicate_app_move(_lit(APP_MOVE))

    assert app_to_move.is_withholding_physical_board is True
    assert app_to_move.reported_occupancy() == _occupancy_of(app_to_move.get_fen())

    slide(app_to_move, pieces, APP_MOVE)

    assert app_to_move.is_withholding_physical_board is False
    assert app_to_move.correction_mode.is_active is False
    assert app_to_move.chess_board.move_stack == [USER_MOVE, APP_MOVE]
    assert app_to_move.reported_occupancy() == pieces.occupancy()


def test_chessnut_does_not_paint_the_lights_of_a_move_uc_played(app_to_move, pieces, monkeypatch):
    """UC's correction shows the app's move; the emulator paints its lights neither then nor after.

    The painter repaints the app's latest lights once correction ends, which
    would light c7-c5 again after the pawn stands on c5. Regression:
    ``board_leds`` holds the app's c7/c5 lights after the LED command, or after
    the user's next lift once the move is made.
    """
    board_leds = []
    monkeypatch.setattr(
        chessnut_module.board, "ledArray", lambda squares, **_: board_leds.append(tuple(squares))
    )
    monkeypatch.setattr(chessnut_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    app = Chessnut(sendMessage_callback=MagicMock(), manager=app_to_move)

    app._handle_led_command(_chessnut_lights(APP_MOVE))  # noqa: SLF001 - the app's LED write

    assert app_to_move.chess_board.move_stack == [USER_MOVE, APP_MOVE]
    assert board_leds == []

    slide(app_to_move, pieces, APP_MOVE)
    pieces.held = pieces.board.remove_piece_at(USERS_NEXT_MOVE.from_square)
    app_to_move.receive_field(PIECE_LIFT, USERS_NEXT_MOVE.from_square, None)
    app.handle_manager_event(EVENT_LIFT_PIECE, PIECE_LIFT, USERS_NEXT_MOVE.from_square, None)

    assert board_leds == []


def test_a_lit_promotion_asks_for_the_piece_at_once_and_plays_it(connect_app, pieces, lit):
    """b2b1 lit for the app: the picker is asked before the pawn moves, and b2b1=N is played.

    The lights carry no piece and the move enters the game when lit, so the
    piece is needed then. Regression: the picker is not asked, the move is
    played as a queen or not at all, or correction does not show b2-b1.
    """
    gm = connect_app(prompt_worker=ImmediateTaskWorker())
    _start_from(gm, pieces, PROMOTION_FEN)
    asked = []
    gm.on_promotion_needed = lambda is_white: asked.append(is_white) or PICKED_PIECE

    gm.indicate_app_move(_lit(LIT_PROMOTION))

    assert asked == [False]
    assert gm.chess_board.move_stack == [PICKED_PROMOTION]
    assert gm.correction_mode.is_active is True
    name, args = lit[-1]
    assert (name, args[:2]) == ("from_to", (LIT_PROMOTION.from_square, LIT_PROMOTION.to_square))


def test_a_promotion_picked_after_the_app_left_plays_nothing(connect_app, pieces):
    """The user answers the picker after the app disconnected; the game it was asked for is gone.

    The picker runs off the Bluetooth thread, so the app can leave while it is
    up. Regression: b2b1=N is in move_stack after the session ended.
    """
    picker = DeferredTaskWorker()
    gm = connect_app(prompt_worker=picker)
    _start_from(gm, pieces, PROMOTION_FEN)
    gm.on_promotion_needed = lambda _is_white: PICKED_PIECE
    gm.indicate_app_move(_lit(LIT_PROMOTION))
    assert gm.chess_board.move_stack == []

    gm.set_remote_app_session(False)
    picker.run_all()

    assert gm.chess_board.move_stack == []


def _the_users_move(gm, pieces):
    slide(gm, pieces, USER_MOVE)
    return USER_MOVE


def _the_apps_move(gm, pieces):
    slide(gm, pieces, USER_MOVE)
    gm.indicate_app_move(_lit(APP_MOVE))
    slide(gm, pieces, APP_MOVE)
    return APP_MOVE


@pytest.mark.parametrize(
    "make_the_move",
    [
        pytest.param(_the_users_move, id="the-users-move"),
        pytest.param(_the_apps_move, id="the-apps-move"),
    ],
)
def test_every_move_made_on_the_board_ends_with_its_landing_flashed(
    connect_app, pieces, lit, make_the_move
):
    """In a session, the user's move and the app's move end with the same mark.

    The app's move is marked by the flash that ends its transcription. The
    user's was left to the app, and the DGT app's echo pulses the source last
    in view. Regression: the user's move ends with no flash (the session gate
    drops it), with more than one, or with a flash that is not on its landing.
    """
    gm = connect_app()

    move = make_the_move(gm, pieces)

    assert gm.correction_mode.is_active is False
    assert lit[-2:] == [("off", ()), ("single_fast", (move.to_square,))]
    assert [call for call in lit if call[0] == "single_fast"][-1:] == lit[-1:]


@pytest.fixture
def pegasus_board(monkeypatch):
    """The board calls the Pegasus emulator makes, as ``(name, args)``."""
    calls = []

    def record(name):
        return lambda *args, **_kwargs: calls.append((name, args))

    monkeypatch.setattr(
        pegasus_module,
        "board",
        SimpleNamespace(led=record("led"), ledArray=record("ledArray"), ledsOff=record("ledsOff")),
    )
    monkeypatch.setattr(pegasus_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    monkeypatch.setattr(pegasus_module, "get_pegasus_override_brightness", lambda: True)
    return calls


def test_the_dgt_apps_echo_of_the_users_move_is_not_painted(app_to_move, pegasus_board):
    """The DGT app pulses e2 then e4 after 1.e4, then turns all off; only the off reaches the board.

    UC marks the move itself; the echo, painted, left e2 as the mark because
    the off came within milliseconds of the e4 pulse. Regression: the e2 or
    e4 pulse is painted, or the echo is read as a move.
    """
    app = Pegasus(sendMessage_callback=MagicMock(), manager=app_to_move)

    for payload in DGT_ECHO_OF_E2E4:
        app.led_control(payload)

    assert pegasus_board == [("ledsOff", ())]
    assert app_to_move.chess_board.move_stack == [USER_MOVE]


@pytest.mark.parametrize(
    ("fen", "user_move", "lights"),
    [
        pytest.param(None, USER_MOVE, {chess.E2}, id="source"),
        pytest.param(None, USER_MOVE, {chess.E4}, id="destination"),
        pytest.param(None, USER_MOVE, {chess.E2, chess.E4}, id="from-to"),
        pytest.param(CASTLING_FEN, USER_CASTLING, {chess.H1, chess.F1}, id="castling-rook"),
    ],
)
def test_lights_on_the_squares_of_the_users_move_are_shown_already(
    connect_app, pieces, fen, user_move, lights
):
    """Any lights only on the squares the user's move touched are its echo, not the app's move.

    Regression: ``indicate_app_move`` returns False, so the emulator paints
    them over UC's mark, or a move is played.
    """
    gm = connect_app()
    if fen is not None:
        _start_from(gm, pieces, fen)
    slide(gm, pieces, user_move)
    assert gm.chess_board.move_stack == [user_move]

    assert gm.indicate_app_move(lights) is True
    assert gm.chess_board.move_stack == [user_move]


def test_a_lifted_pieces_echo_on_the_users_move_is_still_painted(app_to_move, pieces):
    """ChessLink echoes a lifted piece; lifting the pawn just played to e4 lights e4, painted.

    The echo shows the user which piece is up, so it is the app's to paint,
    though e4 is a square of the move just made. Regression:
    ``indicate_app_move`` returns True and the echo is not painted.
    """
    pieces.held = pieces.board.remove_piece_at(USER_MOVE.to_square)
    app_to_move.receive_field(PIECE_LIFT, USER_MOVE.to_square, None)
    assert app_to_move.lifted_squares() == {USER_MOVE.to_square}
    assert app_to_move.is_guiding_physical_board is False

    assert app_to_move.indicate_app_move({USER_MOVE.to_square}) is False
