# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""An engine's move enters the game when the engine indicates it; correction shows it on the board.

Why these tests exist
---------------------
An engine's reply used to wait as the seat's pending move until the user made
it on the board. Until then the e-paper, the web board, the game record and the
clock all showed the position before the reply, which is not how the original
Centaur software behaves, and every seat type (engine, Lichess, connected app,
Hand+Brain) had its own copy of the "wait for the transcription" logic.

The reply is now played the moment it is indicated, and correction mode guides
the pieces to it, so one path serves every seat. Correction then has to know
the move it is showing. From occupancy alone a capture's destination is
occupied before and after, so lifting the capturing piece already matched; a
castle was paired by distance as the king to f1 and the rook to g1; and the
placement that ends a takeback check compared the pieces with the position one
ply back, which is exactly where the pieces stand before the reply is made.

How a regression manifests
--------------------------
The reply is missing from ``move_stack`` until the pieces move, or appears
twice after they do; the web still gets a pending arrow; the guidance is the
fast error flash or the wrong-move sound instead of the move's from/to; a
capture, en passant or castle completes before every piece of it is in place,
or is guided along the wrong squares; touching the reply's piece is taken as a
takeback; the user's own move is played while the reply is not yet on the
board; a mating reply leaves the game running; an instant reply is recorded
before the move it answers.
"""

from dataclasses import dataclass

import chess
import pytest

from universalchess.board import board as board_module
from universalchess.board.piece_events import PIECE_LIFT
from universalchess.controllers.local import LocalController
from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.services.game_broadcast import get_pending_move
from universalchess.state.chess_game import get_chess_game
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    drop,
    game_manager_on,
    lift,
    place,
    play,
    recording_leds,
    slide,
)
from universalchess.tests.scripted_players import HeldIndicatingEngine, IndicatingEngine

CONFIRMATION = board_module.SOUND_GENERAL
WRONG_MOVE = board_module.SOUND_WRONG_MOVE

E4 = chess.Move.from_uci("e2e4")
E5 = chess.Move.from_uci("e7e5")
NF3 = chess.Move.from_uci("g1f3")
NC6 = chess.Move.from_uci("b8c6")
D6 = chess.Move.from_uci("d7d6")


@dataclass(frozen=True)
class ReplyCase:
    """An engine reply on Black from a loaded position, and the square its last piece lands on."""

    fen: str
    reply: chess.Move
    last_landing: int


REPLY_CASES = {
    "quiet move": ReplyCase(
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
        chess.Move.from_uci("e7e5"),
        chess.E5,
    ),
    "capture": ReplyCase(
        "rnbqkbnr/ppp1pppp/8/3p4/4P3/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 2",
        chess.Move.from_uci("d5e4"),
        chess.E4,
    ),
    "en passant": ReplyCase(
        "rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 3",
        chess.Move.from_uci("d4e3"),
        chess.E3,
    ),
    # The castle's last piece is the rook, landing on f8.
    "castle": ReplyCase(
        "rnbqk2r/ppppbppp/5n2/4p3/4P3/5N2/PPPPBPPP/RNBQK2R b KQkq - 4 4",
        chess.Move.from_uci("e8g8"),
        chess.F8,
    ),
    "promotion": ReplyCase(
        "4k3/8/8/8/8/8/1p6/4K3 b - - 0 1",
        chess.Move.from_uci("b2b1q"),
        chess.B1,
    ),
}
CAPTURE = REPLY_CASES["capture"]
EN_PASSANT = REPLY_CASES["en passant"]
CASTLE = REPLY_CASES["castle"]
EN_PASSANT_PASSED_PAWN = chess.E4
CASTLE_ROOK = chess.Move.from_uci("h8f8")
# 1.f3 e5 2.g4: the engine on Black mates with 2...Qh4#.
FOOLS_MATE_FEN = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq g3 0 2"
FOOLS_MATE = chess.Move.from_uci("d8h4")
F3 = chess.Move.from_uci("f2f3")
G4 = chess.Move.from_uci("g2g4")


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def lit():
    return []


@pytest.fixture
def beeps():
    return []


@pytest.fixture
def takebacks():
    return []


@pytest.fixture
def requests():
    return []


@pytest.fixture
def make_gm(monkeypatch, pieces, lit, beeps, takebacks):
    """Build the GameManager for ``white`` and ``black``.

    Moves reach the players through a ``LocalController``, as ``subscribe_game``
    wires them, without the game thread it starts. Takebacks reach the players
    as ``LocalController._on_takeback`` passes them on.
    """
    managers = []

    def build(white, black):
        manager = game_manager_on(
            monkeypatch, pieces, takebacks=takebacks, leds=recording_leds(lit), beeps=beeps
        )
        players = PlayerManager(white, black)
        players.start()
        controller = LocalController(manager)
        controller.set_player_manager(players)
        manager.move_callback = controller._on_move_made  # noqa: SLF001 - subscribe_game's wiring
        log_takeback = manager.takeback_callback

        def take_back_like_local_controller():
            log_takeback()
            players.on_takeback(manager.chess_board)

        manager.takeback_callback = take_back_like_local_controller
        managers.append(manager)
        return manager

    yield build
    for manager in managers:
        manager.unsubscribe_game()


@pytest.fixture
def engine_replied(make_gm, pieces, requests, lit, beeps):
    """Build a game from ``case``'s position, the engine on Black having just indicated its reply.

    ``lit`` and ``beeps`` hold only what followed the request for the reply.
    """

    def build(case: ReplyCase):
        gm = make_gm(HumanPlayer(), IndicatingEngine([case.reply], requests))
        gm._game_state.set_position(case.fen)  # noqa: SLF001 - no public setter for a mid-game position
        pieces.board = chess.Board(case.fen)
        lit.clear()
        beeps.clear()
        gm.continue_loaded_game()
        return gm

    return build


@pytest.fixture
def e5_indicated(make_gm, pieces, requests, lit, beeps):
    """1.e4 made on the board; the engine's 1...e5 is in the game, its pawn still on e7.

    ``lit`` and ``beeps`` are cleared so each test sees only what follows.
    """
    gm = make_gm(HumanPlayer(), IndicatingEngine([E5, NC6], requests))
    play(gm, pieces, E4)
    assert gm.chess_board.move_stack == [E4, E5]
    lit.clear()
    beeps.clear()
    return gm


def _last_lit(lit):
    """The last LED call as (name, squares): the square arguments, not the repeat count."""
    name, args = lit[-1]
    square_count = {"from_to": 2, "from_to_fast": 2, "single": 1, "single_fast": 1}.get(name, 1)
    return name, tuple(args[:square_count])


def _from_to(move):
    return "from_to", (move.from_square, move.to_square)


@pytest.mark.parametrize("case", REPLY_CASES.values(), ids=REPLY_CASES.keys())
def test_the_engines_move_is_in_the_game_the_moment_it_is_indicated(
    engine_replied, case, lit, beeps, requests
):
    """The reply is played before any piece moves, and correction shows it as a move.

    The e-paper, the web board and the game record read the game, so the reply
    must be in it at once; the web gets no pending arrow for a move already on
    its board. Regression: move_stack lacks the reply (it still waits for the
    pieces), the FEN is the position before it, a pending arrow is posted,
    correction is off, the last light is not the move's own from/to (an error
    flash, or a from/to toward the wrong square), or a sound plays.
    """
    gm = engine_replied(case)

    after = chess.Board(case.fen)
    after.push(case.reply)
    assert gm.chess_board.move_stack == [case.reply]
    assert gm.get_fen() == after.fen()
    assert get_pending_move() is None
    assert gm.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(case.reply)
    assert beeps == []
    assert requests == [chess.BLACK]


@pytest.mark.parametrize("case", REPLY_CASES.values(), ids=REPLY_CASES.keys())
def test_making_the_move_on_the_board_completes_it_with_one_confirmation(
    engine_replied, pieces, case, lit, beeps
):
    """Making the reply by hand ends correction with one confirmation sound and flash.

    The reply was already played, so making it is not a second move. A hand
    removes a captured piece first and moves a castle's rook after the king
    (``play``). Regression: correction stays on, the reply is recorded twice,
    the wrong-move sound or a second confirmation plays, or the confirmation
    flash is not on the square the last piece landed on.
    """
    gm = engine_replied(case)

    play(gm, pieces, case.reply)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [case.reply]
    assert beeps == [CONFIRMATION]
    assert _last_lit(lit) == ("single_fast", (case.last_landing,))


def test_a_castle_is_guided_king_first_then_rook(engine_replied, pieces, lit):
    """0-0 is shown as the king's e8-g8, then the rook's h8-f8 once the king stands on g8.

    By occupancy alone the four changed squares pair up nearest-first as the
    king to f8 and the rook to g8, which ends with the two swapped. Regression:
    the first light is e8-f8 (or any pairing but the king's own move), the rook
    is not shown after the king lands, or correction ends before the rook moves.
    """
    gm = engine_replied(CASTLE)
    assert _last_lit(lit) == _from_to(CASTLE.reply)

    slide(gm, pieces, CASTLE.reply)

    assert gm.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(CASTLE_ROOK)

    slide(gm, pieces, CASTLE_ROOK)

    assert gm.correction_mode.is_active is False


def test_en_passant_shows_the_passed_pawn_once_the_capturing_pawn_lands(
    engine_replied, pieces, lit
):
    """After d4xe3 e.p. the pawn on e4 is still to be removed, and it is lit as part of the move.

    Regression: the e4 pawn is not lit (or is flashed as an error), correction
    ends with it still on the board, or stays on after it is lifted.
    """
    gm = engine_replied(EN_PASSANT)

    slide(gm, pieces, EN_PASSANT.reply)

    assert gm.correction_mode.is_active is True
    assert _last_lit(lit) == ("single", (EN_PASSANT_PASSED_PAWN,))

    lift(gm, pieces, EN_PASSANT_PASSED_PAWN)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [EN_PASSANT.reply]


def test_a_capture_is_not_complete_while_the_captured_piece_stands(engine_replied, pieces):
    """d5xe4 is not made by lifting the d5 pawn alone, though occupancy then matches the game.

    With d5 empty and e4 still occupied the sensors read the position after the
    capture. Regression: correction ends on that lift, with the captured pawn
    still on e4 and the capturing one in the user's hand.
    """
    gm = engine_replied(CAPTURE)
    capturing_pawn = pieces.board.piece_at(CAPTURE.reply.from_square)

    lift(gm, pieces, CAPTURE.reply.from_square)

    assert gm.correction_mode.is_active is True

    pieces.board.remove_piece_at(CAPTURE.reply.to_square)
    gm.receive_field(PIECE_LIFT, CAPTURE.reply.to_square, None)
    drop(gm, pieces, CAPTURE.reply.to_square, capturing_pawn)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [CAPTURE.reply]


def test_bumping_another_piece_while_making_the_reply_is_not_a_mistake(
    e5_indicated, pieces, lit, beeps
):
    """A hand brushing the a7 pawn while carrying the e7 pawn leaves the guidance on 1...e5.

    The bumped pawn is lifted and set back on a7 before the e7 pawn lands on
    e5. Regression: the wrong-move sound plays for the bump, the guidance
    after it is not e7-e5, or the reply does not complete once its pawn lands.
    """
    gm = e5_indicated
    reply_pawn = pieces.board.piece_at(E5.from_square)
    lift(gm, pieces, E5.from_square)
    lift(gm, pieces, chess.A7)
    place(gm, pieces, chess.A7)

    assert WRONG_MOVE not in beeps
    assert _last_lit(lit) == _from_to(E5)

    drop(gm, pieces, E5.to_square, reply_pawn)

    assert gm.correction_mode.is_active is False
    assert gm.chess_board.move_stack == [E4, E5]
    assert beeps == [CONFIRMATION]


def test_putting_the_engines_piece_back_is_not_a_takeback(e5_indicated, pieces, takebacks, lit):
    """Lifting the e7 pawn and setting it down again leaves 1...e5 in the game.

    Before the reply is made the pieces stand where they stood before it, which
    is what the takeback check looks for after every placement. Regression:
    ``takebacks`` is not empty and 1...e5 is gone, or the guidance no longer
    shows e7-e5.
    """
    slide(e5_indicated, pieces, chess.Move(E5.from_square, E5.from_square))

    assert takebacks == []
    assert e5_indicated.chess_board.move_stack == [E4, E5]
    assert e5_indicated.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(E5)


def test_taking_back_your_own_move_before_making_the_reply_takes_back_both(
    make_gm, pieces, requests, takebacks
):
    """After 1.e4 e5 2.Nf3, with 2...Nc6 played but not made, the knight back on g1 undoes both.

    The pieces never showed 2...Nc6, so returning the knight shows the position
    before 2.Nf3, as taking back 2.Nf3 did while the reply was still pending.
    Regression: nothing is taken back (the reply is in the way), only one move
    is (2.Nf3 would stay with Nc6 popped, or the reverse), correction stays on,
    or the engine is asked to move again.
    """
    gm = make_gm(HumanPlayer(), IndicatingEngine([E5, NC6], requests))
    play(gm, pieces, E4)
    play(gm, pieces, E5)
    play(gm, pieces, NF3)
    assert gm.chess_board.move_stack == [E4, E5, NF3, NC6]

    slide(gm, pieces, chess.Move(NF3.to_square, NF3.from_square))

    assert gm.chess_board.move_stack == [E4, E5]
    assert takebacks == [3, 2]
    assert gm.correction_mode.is_active is False
    assert requests == [chess.BLACK, chess.BLACK]


def test_your_own_move_before_the_reply_is_on_the_board_is_not_played(
    e5_indicated, pieces, beeps, lit
):
    """2.Nf3 made while the e7 pawn still stands is refused; the reply is shown once it is undone.

    Regression: Nf3 enters move_stack ahead of the reply being made, no
    wrong-move sound or error guidance marks the knight, the guidance does not
    return to e7-e5 once the knight is back, or Nf3 is refused after the reply
    is made.
    """
    slide(e5_indicated, pieces, NF3)

    assert e5_indicated.chess_board.move_stack == [E4, E5]
    assert beeps.count(WRONG_MOVE) == 1
    assert _last_lit(lit)[0].endswith("_fast")

    slide(e5_indicated, pieces, chess.Move(NF3.to_square, NF3.from_square))

    assert e5_indicated.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(E5)

    play(e5_indicated, pieces, E5)
    play(e5_indicated, pieces, NF3)

    assert e5_indicated.chess_board.move_stack == [E4, E5, NF3, NC6]


def test_a_piece_out_of_place_when_the_reply_arrives_is_guided_back_before_the_reply(
    make_gm, pieces, requests, lit
):
    """A black pawn moved by hand while the engine thinks is put back first, then 1...e5 is shown.

    Regression: the reply's from/to covers the guidance for the d6 pawn, the
    guidance does not turn to e7-e5 once d6 is back on d7, or correction ends
    before the reply is made.
    """
    engine = HeldIndicatingEngine([E5], requests)
    gm = make_gm(HumanPlayer(), engine)
    play(gm, pieces, E4)
    slide(gm, pieces, D6)
    assert gm.correction_mode.is_active is True

    engine.reply()

    assert gm.chess_board.move_stack == [E4, E5]
    assert _last_lit(lit)[0].endswith("_fast")

    slide(gm, pieces, chess.Move(D6.to_square, D6.from_square))

    assert gm.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(E5)

    play(gm, pieces, E5)

    assert gm.correction_mode.is_active is False


def test_a_mating_reply_ends_the_game_at_once_and_is_still_guided(make_gm, pieces, requests, lit):
    """2...Qh4# records 0-1 when the engine indicates it; correction then shows the queen's move.

    Regression: the game is not over until the queen is moved, the result is
    not 0-1, the mate is not shown as d8-h4, or correction stays on once the
    queen stands on h4.
    """
    gm = make_gm(HumanPlayer(), IndicatingEngine([FOOLS_MATE], requests))
    gm._game_state.set_position(FOOLS_MATE_FEN)  # noqa: SLF001 - no public setter for a mid-game position
    pieces.board = chess.Board(FOOLS_MATE_FEN)

    gm.continue_loaded_game()

    assert gm.is_game_over is True
    assert get_chess_game().result == "0-1"
    assert gm.correction_mode.is_active is True
    assert _last_lit(lit) == _from_to(FOOLS_MATE)

    slide(gm, pieces, FOOLS_MATE)

    assert gm.correction_mode.is_active is False


def test_taking_back_your_move_before_making_a_mate_reopens_the_game(
    make_gm, pieces, requests, takebacks
):
    """After 1.f3 e5 2.g4 Qh4#, with the queen still on d8, the g-pawn back on g2 undoes both moves.

    The mate ends the game when the engine indicates it, so the user no longer
    escapes it by leaving the queen and taking back 2.g4, as they could while
    the reply waited for the pieces. The takeback must still be seen after the
    game ended, and must clear the result. Regression: nothing is taken back
    (game over stops the check), only the mate is, the game still reads 0-1,
    correction stays on, or the engine is asked to move again.
    """
    gm = make_gm(HumanPlayer(), IndicatingEngine([E5, FOOLS_MATE], requests))
    play(gm, pieces, F3)
    play(gm, pieces, E5)
    play(gm, pieces, G4)
    assert gm.is_game_over is True

    slide(gm, pieces, chess.Move(G4.to_square, G4.from_square))

    assert gm.chess_board.move_stack == [F3, E5]
    assert takebacks == [3, 2]
    assert gm.is_game_over is False
    assert get_chess_game().result is None
    assert gm.correction_mode.is_active is False
    assert requests == [chess.BLACK, chess.BLACK]


class _MoveNoticeRecordingEngine(IndicatingEngine):
    """Records, for each ``on_move_made``, the move and the board's last move at the call."""

    def __init__(self, script, requests, notices):
        super().__init__(script, requests)
        self._notices = notices

    def on_move_made(self, move, board):
        self._notices.append((move, board.peek()))
        super().on_move_made(move, board)


def test_each_seat_is_told_of_a_move_with_the_board_as_it_stood_after_that_move(
    make_gm, pieces, requests
):
    """``on_move_made`` for 1.e4 carries the board after 1.e4, though 1...e5 was played since.

    The reply is played while 1.e4's post-move work is still queued. Lichess
    decides from that board's turn whether a move was the user's and must be
    posted, so the live board, already past the reply, makes it drop 1.e4.
    Regression: the notice for e2e4 carries a board whose last move is e7e5.
    """
    notices = []
    gm = make_gm(HumanPlayer(), _MoveNoticeRecordingEngine([E5], requests, notices))

    play(gm, pieces, E4)

    assert notices == [(E4, E4), (E5, E5)]


def test_an_instant_reply_reaches_the_seats_after_the_move_it_answers(make_gm, pieces, requests):
    """An engine that answers within the user's move is still announced second.

    The engine is asked to move while the user's move is being played; a reply
    handed over at once must not reach the seats, the game record or the
    connected app before that move. Regression: the notices run e7e5, e2e4, or
    hold either move twice.
    """
    notices = []
    gm = make_gm(HumanPlayer(), _MoveNoticeRecordingEngine([E5], requests, notices))

    play(gm, pieces, E4)

    assert [move for move, _last_move in notices] == [E4, E5]
