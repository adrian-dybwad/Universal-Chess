# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""During an app session, UC's game takes only the move the app asked for on its turn.

Why these tests exist
---------------------
With HIARCS connected over Millennium, the app's seat was a HumanPlayer, so any
legal move made on the board for the app was recorded. The user played c7c6
where HIARCS had lit c7c5: UC recorded c7c6, HIARCS never played it, and the two
games diverged with no correction to guide the pieces back, because correction
mode was switched off for the whole session.

The app's seat now takes its move from the app's lights, as an engine or Lichess
seat takes it from its engine or server: the lit move is the seat's pending
move, transcribing it plays it, and anything else on the app's turn enters
correction. The user's own legal moves are still followed.

The app may answer a castle before its rook has moved (UC records the castle as
soon as the king lands). The reply then enters correction for the rook, and both
the end of that correction and the app's lights must come back once the rook is
on its square: in a Chessnut game correction stayed on, or the reply it had
covered never returned, and the board showed no opponent move.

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
A move the app never asked for appears in ``chess_board.move_stack``; the
pending move is missing or replaced mid-ply; a wrong move leaves correction
inactive or writes no guidance LEDs; a lit promotion cannot be played;
correction stays active after the castle's rook is placed, or the app's reply
is not painted again; the app stays on the setup's engine colour after lighting
a move for the other side, or the setup's players are not back after it leaves;
the echo of two lifted pieces moves the app's seat; correction stays on after
the asked move.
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


def test_the_move_the_app_lights_becomes_its_seats_pending_move(gm, app_to_move):
    """HIARCS lighting c7c5 is the move UC waits for; nothing is played yet.

    Regression: pending_move is None (the seat would still take any legal
    move), or c7c5 is already in move_stack before anyone moved the pawn.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))

    assert app_to_move.pending_move == APP_ASKED_MOVE
    assert gm.chess_board.move_stack == [USER_MOVE]


def test_transcribing_the_asked_move_plays_it(gm, pieces, app_to_move):
    """Moving the pawn to c5 as HIARCS asked records c7c5 and clears the request.

    Regression: move_stack lacks c7c5, the seat still holds it as pending, or
    correction was entered for the correct move.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))

    slide(gm, pieces, APP_ASKED_MOVE)

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]
    assert app_to_move.pending_move is None
    assert gm.correction_mode.is_active is False


@pytest.mark.usefixtures("app_to_move")
def test_a_move_one_square_short_of_the_asked_move_enters_correction(gm, pieces, led_calls):
    """c7c6 when HIARCS asked for c7c5 is refused and guided back.

    This is the reported game: UC recorded c7c6, which HIARCS never played.
    Regression: c7c6 appears in move_stack, correction stays inactive, or no
    guidance LEDs are written because LEDs are muted for the session.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    led_calls.clear()

    slide(gm, pieces, ONE_SQUARE_SHORT)

    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is True
    assert led_calls, "correction guidance wrote no LEDs"


@pytest.mark.usefixtures("app_to_move")
def test_after_correction_the_asked_move_is_still_the_one_played(gm, pieces, led_calls):
    """Putting the pawn back ends correction; moving it to c5 then plays c7c5.

    Exiting correction must also clear its guidance LEDs, which UC writes only
    while it is correcting. Regression: correction stays active after the pawn
    is back, the last LED write is not "off", or c7c5 is not played after.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    slide(gm, pieces, ONE_SQUARE_SHORT)

    slide(gm, pieces, chess.Move(chess.C6, chess.C7))

    assert gm.correction_mode.is_active is False
    assert led_calls[-1] == "off"

    slide(gm, pieces, APP_ASKED_MOVE)

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]


def test_moving_on_from_a_refused_move_to_the_asked_square_plays_it_and_ends_correction(
    gm, pieces, app_to_move
):
    """c7c6 refused, then the pawn slid on to c5: c7c5 is played and correction ends.

    The board matches the asked move once the pawn is on c5, so correction plays
    it, but it stayed on until the user's next move was accepted. The emulators
    hold the app's lights back during correction, so a reply lit in that window
    was not shown. Regression: correction is still active, c7c5 is missing from
    move_stack, or the seat still holds it as pending.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    slide(gm, pieces, ONE_SQUARE_SHORT)
    assert gm.correction_mode.is_active is True

    slide(gm, pieces, chess.Move(ONE_SQUARE_SHORT.to_square, APP_ASKED_MOVE.to_square))

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]
    assert app_to_move.pending_move is None
    assert gm.correction_mode.is_active is False


@pytest.mark.usefixtures("app_to_move")
def test_moving_for_the_app_before_it_lights_a_move_enters_correction(gm, pieces):
    """A legal move for the app's side, made before the app asked, is not its move.

    Regression: d7d5 appears in move_stack, or correction stays inactive.
    """
    slide(gm, pieces, chess.Move.from_uci("d7d5"))

    assert gm.chess_board.move_stack == [USER_MOVE]
    assert gm.correction_mode.is_active is True


def test_a_later_indication_does_not_replace_the_pending_move(gm, app_to_move):
    """Once the app has asked for a move, other lights in the same ply do not change it.

    HIARCS echoes the square of a lifted piece and blinks the destination of a
    wrong move; read as a new request, those swapped the pending move while the
    user was transcribing the first. Regression: pending_move is g8f6.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))
    gm.indicate_app_move(_lit(OTHER_APP_MOVE))

    assert app_to_move.pending_move == APP_ASKED_MOVE


def test_a_late_notice_of_the_users_move_keeps_the_apps_reply(gm, app_to_move):
    """The reply lit before the seat hears of the user's move survives that notice.

    HIARCS answers the board status at once, while move notices reach players
    from the game's event thread, so the notice of e2e4 can arrive after c7c5
    was lit. Clearing on it dropped the reply and refused the user's c7c5.
    Regression: pending_move is None after the notice. Once c7c5 is played its
    own notice clears it: pending_move still c7c5 there means a stale request.
    """
    gm.indicate_app_move(_lit(APP_ASKED_MOVE))

    gm._player_manager.on_move_made(USER_MOVE, gm.chess_board)

    assert app_to_move.pending_move == APP_ASKED_MOVE

    after_reply = gm.chess_board.copy()
    after_reply.push(APP_ASKED_MOVE)
    gm._player_manager.on_move_made(APP_ASKED_MOVE, after_reply)

    assert app_to_move.pending_move is None


def test_a_move_lit_for_the_users_side_moves_the_app_to_that_side(
    gm, protocol, setup_players, app_seat
):
    """ChessLink lighting White's first move means the app plays White.

    The app took Black, the setup's engine colour, while the user played Black
    in ChessLink. Regression: the app's player is still on Black, d2d4 is not
    its pending move, the user's player is not on Black, the names still read
    the setup's sides, or d2d4 was played before anyone moved the pawn.
    """
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))

    players = protocol.player_manager
    assert players.get_player(chess.WHITE) is app_seat
    assert players.get_player(chess.BLACK) is setup_players.human
    assert app_seat.pending_move == APP_OPENS_AS_WHITE
    assert (get_players_state().white_name, get_players_state().black_name) == (
        app_seat.name,
        setup_players.human.name,
    )
    assert gm.chess_board.move_stack == []


def test_after_the_app_takes_white_the_users_black_moves_are_followed(gm, pieces, app_seat):
    """The reported game, replayed: d2d4 for the app, then the user's d7d5.

    Every Black move the user made was refused into correction, because Black
    was still the app's seat. Regression: move_stack stops at d2d4, correction
    is active, or the app's next lit move is not its pending move.
    """
    gm.indicate_app_move(_lit(APP_OPENS_AS_WHITE))
    slide(gm, pieces, APP_OPENS_AS_WHITE)
    slide(gm, pieces, USERS_BLACK_REPLY)

    assert gm.chess_board.move_stack == [APP_OPENS_AS_WHITE, USERS_BLACK_REPLY]
    assert gm.correction_mode.is_active is False

    gm.indicate_app_move(_lit(APPS_SECOND_WHITE_MOVE))

    assert app_seat.pending_move == APPS_SECOND_WHITE_MOVE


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


def test_after_the_users_opening_seats_the_app_its_reply_is_pending(gm, pieces, app_on_white):
    """The app's c7c5, lit after the user's 1.e4, is its seat's pending move.

    Regression: pending_move is None (the reply would be refused), or the seats
    swapped back to White for the app.
    """
    slide(gm, pieces, USER_MOVE)

    gm.indicate_app_move(_lit(APP_ASKED_MOVE))

    app = app_on_white.player_manager.get_player(chess.BLACK)
    assert app.pending_move == APP_ASKED_MOVE


def test_a_lit_square_that_is_no_move_leaves_the_app_on_its_seat(gm, protocol, app_seat):
    """ChessLink echoes the square of a lifted piece; one square is not a move.

    Regression: the app moves to White on the echo of the user lifting d2, so
    the user's own moves would then be refused.
    """
    gm.indicate_app_move({APP_OPENS_AS_WHITE.from_square})

    assert protocol.player_manager.get_player(chess.BLACK) is app_seat
    assert app_seat.pending_move is None


def test_lights_echoing_the_two_lifted_pieces_of_the_users_capture_are_no_move(
    gm, pieces, protocol, app_seat
):
    """The ChessLink game: the user lifts the queen on d1 and the king, and it lights d1 and e1.

    Those squares also make Kxd1, so the echo was read as the app playing it for
    White: the seats swapped, e1d1 became the app's pending move, and the app
    was sent the queen on d1 and no king until the king was lifted and set down
    again. Regression: the app's player is on White, a move is pending, the
    user's Kxd1 is missing from move_stack, or correction is active.
    """
    _start_from(gm, pieces, QUEEN_CHECKS_ON_D1_FEN)
    lift(gm, pieces, KING_TAKES_QUEEN.to_square)
    lift(gm, pieces, KING_TAKES_QUEEN.from_square)

    gm.indicate_app_move(_lit(KING_TAKES_QUEEN))

    assert protocol.player_manager.get_player(chess.BLACK) is app_seat
    assert app_seat.pending_move is None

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


@pytest.mark.usefixtures("app_seat")
def test_a_lit_promotion_is_played_with_the_piece_the_user_picks(gm, pieces):
    """The lights carry no promotion piece, so the user picks what the app shows.

    Regression: the pawn push is refused (no piece), the promotion picker is
    never asked, or a piece other than the picked one is recorded.
    """
    _start_from(gm, pieces, PROMOTION_FEN)
    asked = []
    gm.on_promotion_needed = lambda is_white: asked.append(is_white) or CHOSEN_PROMOTION
    from_square, to_square = APP_PROMOTION_SQUARES

    gm.indicate_app_move({from_square, to_square})
    slide(gm, pieces, chess.Move(from_square, to_square))

    expected = chess.Move(from_square, to_square, promotion=chess.KNIGHT)
    assert asked == [False]
    assert gm.chess_board.move_stack == [expected]


def test_placing_the_castles_rook_after_the_app_replied_ends_correction(gm, pieces, king_castled):
    """The app's reply to a castle, lit before the rook moved, is still playable after.

    The reply finds the rook on h1 and enters correction; placing the rook on f1
    completes the castle, and the board then matches the game. The castle path
    returned before correction could see that, so correction stayed on until a
    later move. Regression: correction is still active after the rook is placed,
    the castle is recorded twice, or the app's reply is no longer pending.
    """
    gm.indicate_app_move(_lit(REPLY_TO_CASTLE))
    assert gm.correction_mode.is_active is True

    slide(gm, pieces, CASTLING_ROOK)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [KING_CASTLES]
    assert king_castled.pending_move == REPLY_TO_CASTLE


@pytest.mark.usefixtures("king_castled")
def test_chessnut_shows_its_reply_again_once_the_castle_is_complete(gm, pieces, monkeypatch):
    """The Chessnut game: the opponent's reply returns to the board after the rook.

    Chessnut lit e7e6 while the rook was on h1.     The reply entered correction,
    whose guidance replaced the lights, and Chessnut does not send a steady
    indication twice. Each event reaches the emulator after the game manager has
    handled it, as the controller forwards it. Regression: the board's LEDs after the rook is placed are
    not the reply Chessnut painted (empty: the board stays dark), or the reply
    is painted during correction, covering the rook's guidance.
    """
    board_leds = []
    monkeypatch.setattr(
        chessnut_module.board, "ledArray", lambda squares, **_: board_leds.append(tuple(squares))
    )
    monkeypatch.setattr(chessnut_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    app = Chessnut(sendMessage_callback=MagicMock(), manager=gm)

    app._handle_led_command(_chessnut_lights(REPLY_TO_CASTLE))
    reply_lights = list(board_leds)
    board_leds.clear()
    assert gm.correction_mode.is_active is True

    piece = pieces.board.remove_piece_at(CASTLING_ROOK.from_square)
    gm.receive_field(PIECE_LIFT, CASTLING_ROOK.from_square, None)
    app.handle_manager_event(EVENT_LIFT_PIECE, PIECE_LIFT, CASTLING_ROOK.from_square, None)
    assert board_leds == []

    pieces.board.set_piece_at(CASTLING_ROOK.to_square, piece)
    gm.receive_field(PIECE_PLACE, CASTLING_ROOK.to_square, None)
    app.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, CASTLING_ROOK.to_square, None)

    assert reply_lights
    assert board_leds == reply_lights
