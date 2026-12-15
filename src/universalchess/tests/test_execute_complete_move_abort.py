# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests that execute_complete_move cleans up and recovers on rejected attempts.

Background / why these tests exist
----------------------------------
execute_complete_move has three exits: the normal success path (which calls
move_state.reset()), a game-over guard, and an illegal-move guard. Originally
only the success path reset move_state, so the two guard exits could leave stale
in-progress lift tracking (source_square, legal_destination_squares, capture
events). The next physical event reads that stale state and can mis-attribute a
place to the wrong source.

The illegal-move guard checks legality before the push. A pending move from a
player can be stale by the time it executes; on_player_move proves legality
itself. These tests pin the contract: every rejected attempt must (a) reset
move_state and (b) recover via correction mode + guidance, mirroring the
illegal-move handling in on_player_move. A failure inside the push of a legal
move (an observer of the position change) is a defect and raises: the board has
already taken the move, so treating it as a rejection would correct the pieces
against a position the game has left.

The game-over guard reads the authoritative ChessGameState.is_game_over (board
terminal OR external result such as a time forfeit / resignation / draw
agreement), NOT chess.Board.is_game_over(). A time forfeit leaves the board
playable (legal moves still exist), so a board-only check would let moves and
engine replies continue after the flag fell -- the exact bug these tests guard.
"""

import logging

import chess
import pytest

from universalchess.managers.game.player_moves import (
    PlayerMoveContext,
    execute_complete_move,
)
from universalchess.utils.led import LedCallbacks

# Checkmate position (1.f3 e5 2.g4 Qh4#): white to move, board.outcome() is not
# None, so the position is terminal on the board itself.
CHECKMATE_FEN = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"


class _FakeBoard:
    """Records beep calls and reports a (fake) physical board state."""

    SOUND_GENERAL = "general"
    SOUND_WRONG_MOVE = "wrong"

    def __init__(self):
        self.beeps = []

    def beep(self, sound, event_type=None):
        self.beeps.append((sound, event_type))

    def getChessState(self):
        # Non-None so the guidance branch is exercised.
        return [0] * 64


class _RecordingMoveState:
    """Records reset() calls so cleanup-on-every-exit can be asserted."""

    def __init__(self):
        self.reset_count = 0

    def reset(self):
        self.reset_count += 1


class _InProgressGameState:
    """game_state for a game in progress, recording every push."""

    is_game_over = False
    result = None
    termination = None

    def __init__(self):
        self.pushed = []

    def push_move(self, move):
        self.pushed.append(move)


class _FailingPushGameState(_InProgressGameState):
    """game_state whose push_move raises ``error``, as a failing observer would."""

    def __init__(self, error: BaseException):
        super().__init__()
        self._error = error

    def push_move(self, _move):
        raise self._error


class _EndedGameState:
    """game_state that reports the game is over via the authoritative property.

    push_move records any call so the game-over guard can be proven to short
    circuit before a push is ever attempted. Model both endings the guard must
    catch: a board-terminal ending and an external result (time forfeit) that
    leaves the board playable.
    """

    def __init__(self, result: str, termination: str):
        self.result = result
        self.termination = termination
        self.pushed = []

    @property
    def is_game_over(self) -> bool:
        return True

    def push_move(self, move):
        self.pushed.append(move)


def _noop_led():
    return LedCallbacks(
        from_to=lambda *_a, **_k: None,
        array=lambda *_a, **_k: None,
        single=lambda *_a, **_k: None,
        off=lambda *_a, **_k: None,
        from_to_hint=lambda *_a, **_k: None,
        array_hint=lambda *_a, **_k: None,
        array_fast=lambda *_a, **_k: None,
        from_to_fast=lambda *_a, **_k: None,
        single_fast=lambda *_a, **_k: None,
    )


def _context(chess_board, game_state, fake_board, move_state, recorder):
    return PlayerMoveContext(
        chess_board=chess_board,
        game_state=game_state,
        move_state=move_state,
        board_module=fake_board,
        led=_noop_led(),
        move_made_led=_noop_led(),
        get_game_db_id_fn=lambda: -1,
        switch_turn_with_event_fn=lambda: recorder["turn_switched"].append(True),
        enqueue_post_move_tasks_fn=lambda **k: recorder["post_move"].append(k),
        enter_correction_mode_fn=lambda: recorder["correction_entered"].append(True),
        chess_board_to_state_fn=lambda _b: [0] * 64,
        provide_correction_guidance_fn=lambda a, b: recorder["guidance"].append((a, b)),
        set_is_showing_promotion_fn=lambda _v: None,
        on_promotion_needed_fn=None,
    )


def _fresh_recorder():
    return {
        "turn_switched": [],
        "post_move": [],
        "correction_entered": [],
        "guidance": [],
    }


def test_illegal_move_is_rejected_before_the_push_and_enters_correction(caplog):
    """An illegal move must clean up and recover, not just beep-and-return.

    Why: the move leaves a piece on a square the logical board never accepted
    and leaves in-progress lift tracking populated. Without reset() the next
    physical event mis-reads source_square; without correction mode the player
    gets no guidance to restore the board. A stale move is an expected outcome,
    so it is one warning naming the move, without a traceback.

    How the regression manifests: if the guard reverts to beep+return,
    reset_count stays 0 and correction_entered stays empty; if legality is left
    to push_move, the move reaches it (pushed is non-empty); a record at ERROR,
    or with a traceback, reports a rejection as a fault.
    """
    game_state = _InProgressGameState()
    fake_board = _FakeBoard()
    move_state = _RecordingMoveState()
    recorder = _fresh_recorder()
    # From the opening, the e2 pawn cannot reach e5, so the game-over guard is
    # passed and the illegal-move guard is the exit under test.
    ctx = _context(chess.Board(), game_state, fake_board, move_state, recorder)

    execute_complete_move(ctx, chess.Move.from_uci("e2e5"))

    assert game_state.pushed == []
    assert move_state.reset_count == 1
    assert recorder["correction_entered"] == [True]
    assert recorder["guidance"] == [([0] * 64, [0] * 64)]
    assert ("wrong", "error") in fake_board.beeps
    # The attempt was rejected: no turn switch, no post-move tasks enqueued.
    assert recorder["turn_switched"] == []
    assert recorder["post_move"] == []
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [r.levelno for r in warnings] == [logging.WARNING]
    assert warnings[0].exc_info is None
    assert "e2e5" in warnings[0].getMessage()


def test_a_failure_inside_the_push_of_a_legal_move_raises():
    """An error raised by push_move for a legal move reaches the caller untouched.

    Why: push_move notifies observers after the board has taken the move, so an
    error there is a defect, not a rejection. Handling it as a rejection logged
    one line without a traceback and ran correction mode against the position
    the game had left. How the regression manifests: the error is swallowed and
    correction mode is entered.
    """
    defect = ValueError("observer defect")
    game_state = _FailingPushGameState(defect)
    move_state = _RecordingMoveState()
    recorder = _fresh_recorder()
    ctx = _context(chess.Board(), game_state, _FakeBoard(), move_state, recorder)

    with pytest.raises(ValueError, match="observer defect") as raised:
        execute_complete_move(ctx, chess.Move.from_uci("e2e4"))

    assert raised.value is defect
    assert recorder["correction_entered"] == []
    assert move_state.reset_count == 0


def test_game_over_guard_resets_move_state_and_enters_correction():
    """A move arriving after a board-terminal game end must clean up and recover.

    Why: the same cleanup gap exists in the game-over guard. A disturbed physical
    board after the game ended needs reconciliation, and stale move_state must not
    bleed into later events.

    How the regression manifests: if the guard reverts to beep+return, reset_count
    stays 0 and correction_entered stays empty.
    """
    # Board is terminal (checkmate) and the game state reports it via the
    # authoritative property, matching how a real ChessGameState behaves.
    game_state = _EndedGameState("0-1", "Termination.CHECKMATE")
    fake_board = _FakeBoard()
    move_state = _RecordingMoveState()
    recorder = _fresh_recorder()
    ctx = _context(chess.Board(CHECKMATE_FEN), game_state, fake_board, move_state, recorder)

    execute_complete_move(ctx, chess.Move.from_uci("e1e2"))

    assert move_state.reset_count == 1
    assert recorder["correction_entered"] == [True]
    assert recorder["guidance"] == [([0] * 64, [0] * 64)]
    assert ("wrong", "error") in fake_board.beeps
    assert recorder["turn_switched"] == []
    assert recorder["post_move"] == []
    # The guard must short-circuit before the push is attempted.
    assert game_state.pushed == []


def test_time_forfeit_rejects_move_on_playable_board():
    """A move after a time forfeit must be rejected even though the board is legal.

    Why this test exists: a time forfeit ends the game via an external result
    (ChessGameState.set_result), which leaves the board fully playable --
    chess.Board.is_game_over()/outcome() stay false and the attempted move is
    legal. The guard MUST consult the authoritative game_state.is_game_over, not
    the board, otherwise the flagged game keeps accepting moves and the engine
    keeps replying (the reported bug).

    How the regression manifests: if the guard checks board outcome only, the
    legal move is pushed (game_state.pushed is non-empty) and the turn switches
    (turn_switched non-empty) instead of the move being aborted into correction
    mode that insists on the final position.
    """
    # Standard opening position: not terminal, e2e4 is a legal move.
    game_state = _EndedGameState("1-0", "Termination.TIME_FORFEIT")
    fake_board = _FakeBoard()
    move_state = _RecordingMoveState()
    recorder = _fresh_recorder()
    ctx = _context(chess.Board(), game_state, fake_board, move_state, recorder)

    execute_complete_move(ctx, chess.Move.from_uci("e2e4"))

    # Move rejected: never pushed, turn never switched, no post-move tasks.
    assert game_state.pushed == []
    assert recorder["turn_switched"] == []
    assert recorder["post_move"] == []
    # Only correction mode is allowed after game over: it must insist on the
    # final position via guidance.
    assert move_state.reset_count == 1
    assert recorder["correction_entered"] == [True]
    assert recorder["guidance"] == [([0] * 64, [0] * 64)]
    assert ("wrong", "error") in fake_board.beeps
