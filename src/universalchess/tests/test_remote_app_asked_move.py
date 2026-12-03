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

How a regression manifests
--------------------------
A move the app never asked for appears in ``chess_board.move_stack``; the
pending move is missing or replaced mid-ply; a wrong move leaves correction
inactive or writes no guidance LEDs; a lit promotion cannot be played;
correction stays active after the castle's rook is placed, or the app's reply
is not painted again.
"""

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


def _lit(move):
    return {move.from_square, move.to_square}


def _chessnut_lights(move):
    """The Chessnut LED matrix lighting ``move``: byte 0 is rank 8, bit 7 file a."""
    rows = [0] * 8
    for square in (move.from_square, move.to_square):
        rows[7 - chess.square_rank(square)] |= 1 << (7 - chess.square_file(square))
    return rows


class _Pieces:
    """Where the physical pieces stand; occupancy is what the board reports."""

    def __init__(self):
        self.board = chess.Board()

    def occupancy(self):
        return bytearray(1 if self.board.piece_at(sq) else 0 for sq in chess.SQUARES)


def _slide(gm, pieces, move):
    """Lift the piece on ``move.from_square`` and put it on ``move.to_square``."""
    piece = pieces.board.remove_piece_at(move.from_square)
    gm.receive_field(PIECE_LIFT, move.from_square, None)
    pieces.board.set_piece_at(move.to_square, piece)
    gm.receive_field(PIECE_PLACE, move.to_square, None)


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
    return _Pieces()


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
def app_seat(gm):
    """Human White v. engine Black; HIARCS connects over Millennium and takes Black.

    The engine never starts a process. Returns the player now in Black's seat.
    """
    engine = EnginePlayer()
    engine.start = lambda: True
    protocol = ProtocolManager(game_manager=gm)
    protocol.set_player_manager(PlayerManager(HumanPlayer(), engine))
    protocol.on_protocol_detected(ProtocolManager.CLIENT_MILLENNIUM)
    gm.set_remote_app_session(True)
    return protocol.player_manager.get_player(chess.BLACK)


@pytest.fixture
def king_castled(gm, pieces, app_seat):
    """The user has put the king on g1; UC has recorded e1g1, the rook is on h1."""
    gm._game_state.set_position(CASTLE_READY_FEN)
    pieces.board = chess.Board(CASTLE_READY_FEN)
    _slide(gm, pieces, KING_CASTLES)
    assert gm.chess_board.move_stack == [KING_CASTLES]
    return app_seat


@pytest.fixture
def app_to_move(gm, pieces, app_seat):
    """The user has played e2e4 on the board, so it is the app's turn."""
    _slide(gm, pieces, USER_MOVE)
    assert gm.chess_board.move_stack == [USER_MOVE]
    return app_seat


@pytest.mark.usefixtures("app_seat")
def test_the_users_own_legal_move_is_followed(gm, pieces):
    """The user's legal move on their own turn enters UC's game.

    The app accepts any legal move for the user's side and answers it, so UC
    must record it or the two games part at the first ply.
    Regression: move_stack is empty, or correction is active.
    """
    _slide(gm, pieces, USER_MOVE)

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

    _slide(gm, pieces, APP_ASKED_MOVE)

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

    _slide(gm, pieces, ONE_SQUARE_SHORT)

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
    _slide(gm, pieces, ONE_SQUARE_SHORT)

    _slide(gm, pieces, chess.Move(chess.C6, chess.C7))

    assert gm.correction_mode.is_active is False
    assert led_calls[-1] == "off"

    _slide(gm, pieces, APP_ASKED_MOVE)

    assert gm.chess_board.move_stack == [USER_MOVE, APP_ASKED_MOVE]


@pytest.mark.usefixtures("app_to_move")
def test_moving_for_the_app_before_it_lights_a_move_enters_correction(gm, pieces):
    """A legal move for the app's side, made before the app asked, is not its move.

    Regression: d7d5 appears in move_stack, or correction stays inactive.
    """
    _slide(gm, pieces, chess.Move.from_uci("d7d5"))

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


def test_lights_on_the_users_turn_are_not_a_move_for_the_app(gm, app_seat):
    """An app hint lit for the user's move is not adopted by either seat.

    Regression: the app seat or the user's seat holds e2e4 as pending.
    """
    gm.indicate_app_move(_lit(USER_MOVE))

    assert app_seat.pending_move is None
    assert gm._player_manager.get_player(chess.WHITE).pending_move is None


@pytest.mark.usefixtures("app_seat")
def test_a_lit_promotion_is_played_with_the_piece_the_user_picks(gm, pieces):
    """The lights carry no promotion piece, so the user picks what the app shows.

    Regression: the pawn push is refused (no piece), the promotion picker is
    never asked, or a piece other than the picked one is recorded.
    """
    gm._game_state.set_position(PROMOTION_FEN)
    pieces.board = chess.Board(PROMOTION_FEN)
    asked = []
    gm.on_promotion_needed = lambda is_white: asked.append(is_white) or CHOSEN_PROMOTION
    from_square, to_square = APP_PROMOTION_SQUARES

    gm.indicate_app_move({from_square, to_square})
    _slide(gm, pieces, chess.Move(from_square, to_square))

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

    _slide(gm, pieces, CASTLING_ROOK)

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
