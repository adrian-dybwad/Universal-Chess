# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""During an app session, UC's game takes only the move the app lit on its turn.

Why these tests exist
---------------------
With HIARCS connected over Millennium, the app's seat was a HumanPlayer, so any
legal move made on the board for the app was recorded. The user played c7c6
where HIARCS had lit c7c5: UC recorded c7c6, HIARCS never played it, and the two
games diverged with no correction to guide the pieces back, because correction
mode was switched off for the whole session.

The app's seat now takes its move from the app's lights, as an engine or Lichess
seat takes it from its engine or server: the lit move is played at once and
correction guides the pieces to it, and a move made on the board for the app
is refused into correction. The user's own legal moves are still followed.

The app may answer a castle before its rook has moved (UC records the castle as
soon as the king lands). The rook is then the first piece guided, and the reply
after it: in a Chessnut game correction stayed on, or the reply it had covered
never returned, and the board showed no opponent move.

The app's seat starts as the engine's colour in the board's setup, because no
app protocol says which colour the app plays. With the setup Human White v.
engine Black and the user playing Black in ChessLink, the app played White: its
moves went through the user's seat, every Black move the user made was refused
as not the app's, and the e-paper stayed facing White. The app lights only its
own moves, so a full move lit for the other side moves the app to that side.
ChessLink also echoes the squares of lifted pieces: with the queen on d1 and the
king on e1 both in the user's hand, d1 and e1 read as Kxd1 for White, so lights
that are exactly the lifted pieces are no move. Playing the asked move from
correction ends correction.

How a regression manifests
--------------------------
A move the app never lit appears in ``chess_board.move_stack``, or the app's
move is missing from it; a wrong move during the transcription leaves
correction inactive or writes no guidance LEDs; correction ends after the
castle's rook with the reply not yet shown, or Chessnut's lights are painted
over the guidance; the app stays on the setup's engine colour after lighting a
move for the other side, or the setup's players are not back after it leaves;
the echo of two lifted pieces moves the app's seat; correction stays on after
the app's move is made.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("chess")

import chess

from universalchess.board.piece_events import PIECE_LIFT, PIECE_PLACE
from universalchess.emulators import chessnut as chessnut_module
from universalchess.emulators.chessnut import Chessnut
from universalchess.managers.events import EVENT_LIFT_PIECE, EVENT_PLACE_PIECE
from universalchess.managers.game.game_manager import GameManager
from universalchess.managers.protocol import ProtocolManager
from universalchess.players.engine import EnginePlayer
from universalchess.players.human import HumanPlayer
from universalchess.players.manager import PlayerManager
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.chess_game import reset_chess_game
from universalchess.state.players import get_players_state
from universalchess.tests.physical_pieces import PhysicalPieces, lift, place, slide
from universalchess.utils.led import LedCallbacks

USER_MOVE = chess.Move.from_uci("e2e4")
APP_ASKED_MOVE = chess.Move.from_uci("c7c5")
ONE_SQUARE_SHORT = chess.Move.from_uci("c7c6")
OTHER_APP_MOVE = chess.Move.from_uci("g8f6")
PROMOTION_FEN = "4k3/8/8/8/8/8/1p6/4K3 b - - 0 1"
APP_PROMOTION_SQUARES = (chess.B2, chess.B1)
CHOSEN_PROMOTION = "n"
CASTLE_READY_FEN = "rnbqkbnr/pppppppp/8/8/8/5N2/PPPPBPPP/RNBQK2R w KQkq - 0 1"
KING_CASTLES = chess.Move.from_uci("e1g1")
CASTLING_ROOK = chess.Move.from_uci("h1f1")
REPLY_TO_CASTLE = chess.Move.from_uci("e7e6")
LED_INTENSITY = 5
# The ChessLink game: the user plays Black, so the app opens as White.
APP_OPENS_AS_WHITE = chess.Move.from_uci("d2d4")
USERS_BLACK_REPLY = chess.Move.from_uci("d7d5")
APPS_SECOND_WHITE_MOVE = chess.Move.from_uci("c2c4")
# The ChessLink game after the app's 3...Qxd1+: the user takes the queen with the king.
QUEEN_CHECKS_ON_D1_FEN = "rnb1kbnr/ppp1pppp/8/8/2P5/8/PP2PPPP/RNBqKBNR w KQkq - 0 4"
KING_TAKES_QUEEN = chess.Move.from_uci("e1d1")


def _lit(move):
    return {move.from_square, move.to_square}


def _chessnut_lights(move):
    """The Chessnut LED matrix lighting ``move``: byte 0 is rank 8, bit 7 file a."""
    rows = [0] * 8
    for square in (move.from_square, move.to_square):
        rows[7 - chess.square_rank(square)] |= 1 << (7 - chess.square_file(square))
    return rows


def _recording_led(calls):
    def record(name):
        return lambda *_a, **_k: calls.append(name)

    return LedCallbacks(
        from_to=record("from_to"),
        array=record("array"),
        single=record("single"),
        off=record("off"),
        from_to_hint=record("from_to_hint"),
        array_hint=record("array_hint"),
        array_fast=record("array_fast"),
        from_to_fast=record("from_to_fast"),
        single_fast=record("single_fast"),
    )


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def led_calls():
    return []


@pytest.fixture
def gm(monkeypatch, pieces, led_calls):
    """GameManager whose board module reads ``pieces``; events processed at once.

    ``_is_ready`` stands in for the running game thread, without which
    receive_field only queues events. The manager owns a fresh clock service,
    stopped on teardown with the task worker.
    """
    reset_chess_game()
    reset_chess_clock()
    module = "universalchess.managers.game.game_manager.board"
    monkeypatch.setattr(f"{module}.ledsOff", lambda: None)
    monkeypatch.setattr(f"{module}.beep", lambda *_a, **_k: None)
    monkeypatch.setattr(f"{module}.getChessState", pieces.occupancy)
    manager = GameManager(save_to_database=False)
    service = ChessClockService()
    manager._clock_service = service
    manager.set_led_callbacks(_recording_led(led_calls))
    manager._is_ready = True
    yield manager
    manager.unsubscribe_game()
    service.stop()


@pytest.fixture
def setup_players():
    """The board's setup: a human on White, an engine on Black that never starts a process."""
    engine = EnginePlayer()
    engine.start = lambda: True
    return SimpleNamespace(human=HumanPlayer(), engine=engine)


@pytest.fixture
def protocol(gm, setup_players):
    """The protocol manager over the setup's players; no app has connected yet."""
    manager = ProtocolManager(game_manager=gm)
    manager.set_player_manager(PlayerManager(setup_players.human, setup_players.engine))
    return manager


def _start_from(gm, pieces, fen):
    """Set the game and the physical pieces to ``fen``."""
    gm._game_state.set_position(fen)  # noqa: SLF001 - no public setter for a mid-game position
    pieces.board = chess.Board(fen)


def _connect_millennium_app(gm, protocol):
    protocol.on_protocol_detected(ProtocolManager.CLIENT_MILLENNIUM)
    gm.set_remote_app_session(True)


@pytest.fixture
def app_seat(gm, protocol):
    """An app connects over Millennium and takes the engine's seat, Black.

    Returns the player now in Black's seat.
    """
    _connect_millennium_app(gm, protocol)
    return protocol.player_manager.get_player(chess.BLACK)


@pytest.fixture
def app_on_white(gm, setup_players):
    """The setup has the engine on White, so a connecting app takes White.

    The board is left in the state of the reported session: a new game with the
    app's seat on White while the user plays White in ChessLink. Returns the
    protocol manager.
    """
    manager = ProtocolManager(game_manager=gm)
    manager.set_player_manager(PlayerManager(setup_players.engine, setup_players.human))
    _connect_millennium_app(gm, manager)
    return manager


@pytest.fixture
def king_castled(gm, pieces, app_seat):
    """The user has put the king on g1; UC has recorded e1g1, the rook is on h1."""
    _start_from(gm, pieces, CASTLE_READY_FEN)
    slide(gm, pieces, KING_CASTLES)
    assert gm.chess_board.move_stack == [KING_CASTLES]
    return app_seat


@pytest.fixture
def app_to_move(gm, pieces, app_seat):
    """The user has played e2e4 on the board, so it is the app's turn."""
    slide(gm, pieces, USER_MOVE)
    assert gm.chess_board.move_stack == [USER_MOVE]
    return app_seat


@pytest.mark.usefixtures("app_seat")
def test_the_users_own_legal_move_is_followed(gm, pieces):
    """The user's legal move on their own turn enters UC's game.

    The app accepts any legal move for the user's side and answers it, so UC
    must record it or the two games part at the first ply.
    Regression: move_stack is empty, or correction is active.
    """
    slide(gm, pieces, USER_MOVE)

    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is False


@pytest.mark.usefixtures("app_to_move")
def test_a_move_one_square_short_of_the_apps_move_is_guided_on(gm, pieces, led_calls):
    """c7c6 when HIARCS played c7c5 leaves c7c5 in the game and guides the pawn on.

    This is the reported game: UC recorded c7c6, which HIARCS never played.
    Regression: c7c6 replaces c7c5 in move_stack, correction ends, or no
    guidance LEDs are written because LEDs are muted for the session.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    led_calls.clear()

    slide(gm, pieces, ONE_SQUARE_SHORT)

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]
    assert gm.correction_mode.is_active is True
    assert led_calls, "correction guidance wrote no LEDs"


@pytest.mark.usefixtures("app_to_move")
def test_after_putting_the_pawn_back_the_apps_move_is_shown_again(gm, pieces, led_calls):
    """Pawn back on c7 from c6: correction lights c7-c5 again, and making it ends correction.

    Regression: correction ends with the pawn back on c7 (the app's move is no
    longer shown), the last LED write is not the move's from/to, or making
    c7c5 then leaves correction on or records the move twice.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    slide(gm, pieces, ONE_SQUARE_SHORT)

    slide(gm, pieces, chess.Move(chess.C6, chess.C7))

    assert gm.correction_mode.is_active is True
    assert led_calls[-1] == "from_to"

    slide(gm, pieces, APP_ASKED_MOVE)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]


@pytest.mark.usefixtures("app_to_move")
def test_moving_on_from_a_short_move_to_the_apps_square_ends_correction(gm, pieces):
    """c7c6, then the pawn slid on to c5: the app's move is made and correction ends.

    The emulators hold the app's lights back during correction, so a reply lit
    while it stayed on was not shown. Regression: correction is still active,
    or move_stack is not 1.e4 c5.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    slide(gm, pieces, ONE_SQUARE_SHORT)
    assert gm.correction_mode.is_active is True

    slide(gm, pieces, chess.Move(ONE_SQUARE_SHORT.to_square, APP_ASKED_MOVE.to_square))

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]
    assert gm.correction_mode.is_active is False


@pytest.mark.usefixtures("app_to_move")
def test_moving_for_the_app_before_it_lights_a_move_enters_correction(gm, pieces):
    """A legal move for the app's side, made before the app asked, is not its move.

    Regression: d7d5 appears in move_stack, or correction stays inactive.
    """
    slide(gm, pieces, chess.Move.from_uci("d7d5"))

    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is True


def test_a_move_lit_for_the_users_side_moves_the_app_to_that_side(
    gm, protocol, setup_players, app_seat
):
    """ChessLink lighting White's first move means the app plays White.

    The app took Black, the setup's engine colour, while the user played Black
    in ChessLink. Regression: the app's player is still on Black, the user's
    player is not on Black, the names still read the setup's sides, or d2d4
    is not played as the app's move.
    """
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))

    players = protocol.player_manager
    assert players.get_player(chess.WHITE) is app_seat
    assert players.get_player(chess.BLACK) is setup_players.human
    assert (get_players_state().white_name, get_players_state().black_name) == (
        app_seat.name,
        setup_players.human.name,
    )
    assert gm.chess_board.move_stack == [APP_OPENS_AS_WHITE]


@pytest.mark.usefixtures("app_seat")
def test_after_the_app_takes_white_the_users_black_moves_are_followed(gm, pieces):
    """The reported game, replayed: d2d4 for the app, then the user's d7d5.

    Every Black move the user made was refused into correction, because Black
    was still the app's seat. Regression: move_stack stops at d2d4, correction
    is active, or the app's next lit move is not played.
    """
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))
    slide(gm, pieces, APP_OPENS_AS_WHITE)
    slide(gm, pieces, USERS_BLACK_REPLY)

    assert gm.chess_board.move_stack == [APP_OPENS_AS_WHITE, USERS_BLACK_REPLY]
    assert gm.correction_mode.is_active is False

    gm.indicate_app_move(_lit(APPS_SECOND_WHITE_MOVE))

    assert gm.chess_board.move_stack == [
        APP_OPENS_AS_WHITE,
        USERS_BLACK_REPLY,
        APPS_SECOND_WHITE_MOVE,
    ]


def test_disconnecting_after_the_seat_moved_restores_the_setup_players(
    gm, protocol, setup_players, app_seat
):
    """The setup's human goes back to White and its engine to Black.

    Regression: the human stays on Black, the engine is restored to White (the
    app's last colour), or the app's player is left in a seat.
    """
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))

    protocol.on_app_disconnected()

    players = protocol.player_manager
    assert players.get_player(chess.WHITE) is setup_players.human
    assert players.get_player(chess.BLACK) is setup_players.engine
    assert app_seat not in (players.white_player, players.black_player)


def test_the_users_opening_move_before_the_app_lights_seats_the_app_on_black(
    gm, pieces, setup_players, app_on_white
):
    """The user opens 1.e4 while the app's seat is White and nothing is lit: the user is White.

    An app playing Black lights nothing until White has moved, so its lights
    could never correct the seat, and every White move the user made was
    refused into correction. Regression: move_stack is empty, correction is
    active, or the app's player is still on White.
    """
    app = app_on_white.player_manager.get_player(chess.WHITE)

    slide(gm, pieces, USER_MOVE)

    players = app_on_white.player_manager
    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is False
    assert players.get_player(chess.BLACK) is app
    assert players.get_player(chess.WHITE) is setup_players.human


def test_after_the_users_opening_seats_the_app_its_reply_is_played(gm, pieces, app_on_white):
    """The app's c7c5, lit after the user's 1.e4, is played as the app's move on Black.

    Regression: c7c5 is not in move_stack (the reply was refused), or the seats
    swapped back to White for the app.
    """
    app = app_on_white.player_manager.get_player(chess.WHITE)
    slide(gm, pieces, USER_MOVE)

    gm.indicate_app_move(_lit(APP_ASKED_MOVE))

    assert app_on_white.player_manager.get_player(chess.BLACK) is app
    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]


def test_a_lit_square_that_is_no_move_leaves_the_app_on_its_seat(gm, protocol, app_seat):
    """ChessLink echoes the square of a lifted piece; one square is not a move.

    Regression: the app moves to White on the echo of the user lifting d2, so
    the user's own moves would then be refused, or a move is played.
    """
    gm.indicate_app_move({APP_OPENS_AS_WHITE.from_square})

    assert protocol.player_manager.get_player(chess.BLACK) is app_seat
    assert gm.chess_board.move_stack == []


def test_lights_echoing_the_two_lifted_pieces_of_the_users_capture_are_no_move(
    gm, pieces, protocol, app_seat
):
    """The ChessLink game: the user lifts the queen on d1 and the king, and it lights d1 and e1.

    Those squares also make Kxd1, so the echo was read as the app playing it for
    White: the seats swapped, e1d1 was taken as the app's move, and the app
    was sent the queen on d1 and no king until the king was lifted and set down
    again. Regression: the app's player is on White, the echo plays a move, the
    user's Kxd1 is missing from move_stack, or correction is active.
    """
    _start_from(gm, pieces, QUEEN_CHECKS_ON_D1_FEN)
    lift(gm, pieces, KING_TAKES_QUEEN.to_square)
    lift(gm, pieces, KING_TAKES_QUEEN.from_square)

    gm.indicate_app_move(_lit(KING_TAKES_QUEEN))

    assert protocol.player_manager.get_player(chess.BLACK) is app_seat
    assert gm.chess_board.move_stack == []

    place(gm, pieces, KING_TAKES_QUEEN.to_square)

    assert gm.chess_board.move_stack == [KING_TAKES_QUEEN]
    assert gm.correction_mode.is_active is False


def test_the_apps_colour_is_reported_on_connect_seat_move_and_disconnect(gm, protocol):
    """The e-paper turns to the user from these reports, so each change is one.

    Regression: the list lacks White (the panel never turns for a user on
    Black), repeats a colour, or lacks the final None (the panel stays turned
    after the app leaves).
    """
    reported = []
    protocol.set_on_app_color_change(reported.append)
    _connect_millennium_app(gm, protocol)

    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))
    protocol.on_app_disconnected()

    assert reported == [chess.BLACK, chess.WHITE, None]


@pytest.mark.usefixtures("app_to_move")
def test_setting_a_refused_move_for_the_app_down_again_does_not_play_it(gm, pieces):
    """A refused move for the app stays refused while correction is showing.

    In the reported game, d7d5 for the app's seat entered correction; lifting
    the pawn and setting it down on d5 again then matched a legal layout, and
    correction accepted it as the move although the app never lit it.
    Regression: d7d5 appears in move_stack, or correction ends.
    """
    slide(gm, pieces, USERS_BLACK_REPLY)
    assert gm.correction_mode.is_active is True

    resettle = USERS_BLACK_REPLY.to_square
    slide(gm, pieces, chess.Move(resettle, resettle))

    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is True


@pytest.mark.usefixtures("king_castled")
def test_the_apps_reply_to_a_castle_is_guided_after_the_rook(gm, pieces, led_calls):
    """e7e6 lit before the rook left h1: the rook's h1-f1 is guided first, then e7-e6.

    The castle is recorded when the king lands, so the reply is played with
    the rook still on h1; finishing the castle is the first step of showing
    the reply. Regression: correction ends once the rook is placed (the reply
    is never shown), the castle or the reply is recorded twice, or correction
    stays on after e7e6 is made.
    """
    gm.indicate_app_move(_lit(REPLY_TO_CASTLE))
    assert gm.correction_mode.is_active is True
    assert gm.chess_board.move_stack == [KING_CASTLES, REPLY_TO_CASTLE]

    slide(gm, pieces, CASTLING_ROOK)

    assert gm.correction_mode.is_active is True
    assert led_calls[-1] == "from_to"

    slide(gm, pieces, REPLY_TO_CASTLE)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [KING_CASTLES, REPLY_TO_CASTLE]


@pytest.mark.usefixtures("king_castled")
def test_chessnut_leaves_its_reply_to_a_castle_to_the_games_guidance(gm, pieces, monkeypatch):
    """The Chessnut game: e7e6 lit while the rook was on h1 is shown by UC, not repainted after.

    Chessnut does not send a steady indication twice, so its lights were once
    repainted after correction to bring the reply back. The reply is now in
    the game and correction shows it after the rook, so painting it would
    light a move already made. Each event reaches the emulator after the game
    manager has handled it, as the controller forwards it. Regression: the
    board's LEDs hold Chessnut's lights at any point, or correction ends before
    the reply's pawn moves.
    """
    board_leds = []
    monkeypatch.setattr(
        chessnut_module.board, "ledArray", lambda squares, **_: board_leds.append(tuple(squares))
    )
    monkeypatch.setattr(chessnut_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    app = Chessnut(sendMessage_callback=MagicMock(), manager=gm)

    app._handle_led_command(_chessnut_lights(REPLY_TO_CASTLE))
    assert gm.correction_mode.is_active is True

    for piece_event, manager_event, square in (
        (PIECE_LIFT, EVENT_LIFT_PIECE, CASTLING_ROOK.from_square),
        (PIECE_PLACE, EVENT_PLACE_PIECE, CASTLING_ROOK.to_square),
        (PIECE_LIFT, EVENT_LIFT_PIECE, REPLY_TO_CASTLE.from_square),
        (PIECE_PLACE, EVENT_PLACE_PIECE, REPLY_TO_CASTLE.to_square),
    ):
        if piece_event == PIECE_LIFT:
            pieces.held = pieces.board.remove_piece_at(square)
        else:
            pieces.board.set_piece_at(square, pieces.held)
        gm.receive_field(piece_event, square, None)
        app.handle_manager_event(manager_event, piece_event, square, None)
        assert board_leds == []
        if square == CASTLING_ROOK.to_square:
            assert gm.correction_mode.is_active is True

    assert gm.correction_mode.is_active is False
