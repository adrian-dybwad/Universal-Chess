# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for piece type re-selection in reverse Hand+Brain mode.

When a piece is "bumped" (lifted and replaced on the same square) in reverse
hand-brain mode, it selects the piece type. This test verifies that a second
bump changes the selection while the engine is still computing. Once the move
is found it is handed to the game at once, as every non-human seat's move is,
so there is no later phase in which to reselect.
"""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import chess

from universalchess.players.base import PlayerState

# Import directly from the module file to avoid package __init__ import chain
# which tries to import LichessPlayer and other modules with hardware dependencies
from universalchess.players.hand_brain import (
    HandBrainConfig,
    HandBrainMode,
    HandBrainPhase,
)
from universalchess.tests.engine_fixture import engine_binary, wait_until
from universalchess.tests.hand_brain_fixture import start_on

GATE_TIMEOUT_SECONDS = 5.0


def _game_plays_it(_move: chess.Move) -> bool:
    """An indicated-move callback for a game that plays every move it is handed."""
    return True


class MockEngine:
    """Mock UCI engine that returns configurable moves."""

    def __init__(self):
        self.play_results = []  # List of moves to return, in order
        self.play_call_count = 0
        self.configure_called = False
        self._configured_options = {}
        # When set, play() waits for it: an engine still computing.
        self.gate: threading.Event | None = None

    def play(self, board, _limit, root_moves=None):
        """Return the next configured move or first legal move, once ``gate`` opens."""
        self.play_call_count += 1
        if self.gate is not None:
            self.gate.wait(timeout=GATE_TIMEOUT_SECONDS)

        result = MagicMock()
        if self.play_results and self.play_call_count <= len(self.play_results):
            result.move = self.play_results[self.play_call_count - 1]
        elif root_moves:
            result.move = root_moves[0]
        else:
            result.move = list(board.legal_moves)[0] if board.legal_moves else None
        return result

    def configure(self, options):
        self.configure_called = True
        self._configured_options = options

    def analyse(self, _board, _limit):
        return {
            "score": MagicMock(
                white=MagicMock(
                    return_value=MagicMock(
                        is_mate=MagicMock(return_value=False), score=MagicMock(return_value=0)
                    )
                )
            )
        }

    def quit(self):
        pass


class MockEngineHandle:
    """Mock EngineHandle that wraps a MockEngine for testing.

    Provides the same interface as EngineHandle from the registry.
    """

    def __init__(self, engine: MockEngine = None):
        self.engine = engine or MockEngine()
        self.lock = MagicMock()
        self.lock.locked.return_value = False
        self.path = "/mock/engine"
        self.ref_count = 1

    def configure(self, options):
        self.engine.configure(options)

    def play(self, board, limit, options=None, root_moves=None):
        if options:
            self.engine.configure(options)
        return self.engine.play(board, limit, root_moves=root_moves)

    def analyse(self, board, limit, _multipv=1):
        return self.engine.analyse(board, limit)


class _StartedOnMockEngine(unittest.TestCase):
    """Starts each player on ``self.handle`` through a fake engine registry."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine_path = str(engine_binary(Path(directory.name)))
        self.handle = MockEngineHandle()

    def _hold_engine(self) -> threading.Event:
        """Keep every search running until the returned event is set (set on cleanup)."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.handle.engine.gate = gate
        return gate


class TestReverseModeReselection(_StartedOnMockEngine):
    """Test cases for piece type re-selection in reverse hand-brain mode."""

    def _create_player(self):
        """Create a HandBrainPlayer in REVERSE mode with mock engine."""
        config = HandBrainConfig(
            name="Test Reverse H+B",
            color=chess.WHITE,
            mode=HandBrainMode.REVERSE,
            time_limit_seconds=0.1,
            engine_name="mock_engine",
            engine_path=self.engine_path,
        )
        return start_on(self.handle, config)

    def test_reselection_during_computing_move_changes_piece_type(self):
        """Bumping a bishop while the knight's move is computed plays a bishop move.

        Reselection is possible only while the engine computes, since the move
        found is handed to the game at once. The engine is held mid-search so
        the bishop bump lands in COMPUTING_MOVE. Regression: the selection stays
        knight, or the knight search's stale result is handed to the game
        (``indicated`` holds a knight move, or two moves).
        """
        player = self._create_player()
        indicated = []
        player.set_indicated_move_callback(lambda move: indicated.append(move) or True)
        player.set_piece_squares_led_callback(MagicMock())
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))
        board.set_piece_at(chess.C4, chess.Piece(chess.BISHOP, chess.WHITE))
        gate = self._hold_engine()

        player._do_request_move(board)
        player.on_piece_event("lift", chess.E4, board)
        player.on_piece_event("place", chess.E4, board)
        assert player._phase == HandBrainPhase.COMPUTING_MOVE
        player.on_piece_event("lift", chess.C4, board)
        player.on_piece_event("place", chess.C4, board)
        assert player._selected_piece_type == chess.BISHOP
        gate.set()
        wait_until(lambda: indicated)

        assert len(indicated) == 1
        assert board.piece_type_at(indicated[0].from_square) == chess.BISHOP

    def test_the_computed_move_is_handed_to_the_game_as_soon_as_it_is_found(self):
        """REVERSE's move for the bumped knight goes to the game when the engine finds it.

        Every non-human seat's move now enters the game when it is indicated
        and correction guides the pieces after it, so REVERSE no longer holds
        its move while the user makes it, and reselection is possible only
        while the engine computes. Regression: ``indicated`` stays empty (the
        move is still held as the seat's pending move), holds the move more
        than once, or the engine is asked for a second move.
        """
        player = self._create_player()
        indicated = []
        player.set_indicated_move_callback(indicated.append)
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        board = chess.Board("8/8/8/8/4N3/8/8/R3K2R w KQ - 0 1")
        knight_move = chess.Move(chess.E4, chess.F6)
        self.handle.engine.play_results = [knight_move]

        player._do_request_move(board)
        player.on_piece_event("lift", chess.E4, board)
        player.on_piece_event("place", chess.E4, board)
        wait_until(lambda: indicated)

        assert indicated == [knight_move]
        assert self.handle.engine.play_call_count == 1

    def test_a_move_the_game_refuses_leaves_the_selection_open(self):
        """The game refusing REVERSE's move lets the user select a piece again.

        The game refuses a move it cannot play now (the game ended meanwhile,
        or the previous move is still being shown). Regression: the phase stays
        IDLE and the turn is stuck with no move and no way to select one.
        """
        player = self._create_player()
        handed = []
        player.set_indicated_move_callback(lambda move: handed.append(move) and False)
        player.set_piece_squares_led_callback(MagicMock())
        player.set_status_callback(MagicMock())
        board = chess.Board("8/8/8/8/4N3/8/8/R3K2R w KQ - 0 1")
        knight_move = chess.Move(chess.E4, chess.F6)
        self.handle.engine.play_results = [knight_move]

        player._do_request_move(board)
        player.on_piece_event("lift", chess.E4, board)
        player.on_piece_event("place", chess.E4, board)
        wait_until(lambda: handed)

        assert handed == [knight_move]
        assert player._phase == HandBrainPhase.WAITING_PIECE_SELECTION
        assert player._state == PlayerState.THINKING


class TestReverseModeReselectionEdgeCases(_StartedOnMockEngine):
    """Edge cases for piece type re-selection."""

    def _create_player(self):
        """Create a HandBrainPlayer in REVERSE mode with mock engine."""
        config = HandBrainConfig(
            name="Test Reverse H+B",
            color=chess.WHITE,
            mode=HandBrainMode.REVERSE,
            time_limit_seconds=0.1,
            engine_name="mock_engine",
            engine_path=self.engine_path,
        )
        return start_on(self.handle, config)

    def test_lift_different_piece_during_computing_resets_selection(self):
        """Test that lifting a different piece type during computing shows its LEDs.

        When user lifts a different piece type during COMPUTING_MOVE, the LEDs
        should update to show all pieces of the new type.

        Expected: LED callback called with squares of the new piece type.
        Failure: LEDs not updated for the new piece type.
        """
        from universalchess.players.hand_brain import HandBrainPhase

        player = self._create_player()

        led_squares_received = []

        def led_callback(squares):
            led_squares_received.append(squares)

        player.set_piece_squares_led_callback(led_callback)
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        # Position: knight on e4, two bishops on c4 and f4
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))
        board.set_piece_at(chess.C4, chess.Piece(chess.BISHOP, chess.WHITE))
        board.set_piece_at(chess.F4, chess.Piece(chess.BISHOP, chess.WHITE))

        self._hold_engine()
        player._do_request_move(board)

        # Select knight first
        player.on_piece_event("lift", chess.E4, board)
        player.on_piece_event("place", chess.E4, board)
        assert player._phase == HandBrainPhase.COMPUTING_MOVE

        led_squares_received.clear()

        # Lift bishop during computing
        player.on_piece_event("lift", chess.C4, board)

        # LED callback should be called with both bishop squares
        assert len(led_squares_received) > 0, "LED callback not called when lifting new piece type"
        assert chess.C4 in led_squares_received[-1], "c4 not in LED squares"
        assert chess.F4 in led_squares_received[-1], "f4 not in LED squares"

    def test_opponent_piece_during_reselection_ignored(self):
        """Test that bumping opponent's piece during re-selection is ignored.

        If user accidentally bumps an opponent's piece while the engine computes
        the selected type's move, it should not affect the current selection.

        Expected: selected_piece_type unchanged.
        Failure: Selection changed to the opponent's piece type.
        """
        from universalchess.players.hand_brain import HandBrainPhase

        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        status_messages = []

        def status_callback(msg):
            status_messages.append(msg)

        player.set_status_callback(status_callback)

        # Position: white knight on e4, black bishop on d5
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))
        board.set_piece_at(chess.D5, chess.Piece(chess.BISHOP, chess.BLACK))

        self._hold_engine()
        player._do_request_move(board)

        # Select knight
        player.on_piece_event("lift", chess.E4, board)
        player.on_piece_event("place", chess.E4, board)
        assert player._phase == HandBrainPhase.COMPUTING_MOVE

        # Try to bump opponent's bishop
        player.on_piece_event("lift", chess.D5, board)
        player.on_piece_event("place", chess.D5, board)

        # Selection should remain knight
        assert player._selected_piece_type == chess.KNIGHT, (
            "Selection changed after bumping opponent's piece"
        )

    def test_piece_placed_on_wrong_square_triggers_correction_mode(self):
        """Test that moving a piece to a different square triggers correction mode.

        In REVERSE mode, when a user lifts a piece for selection but places it
        on a different square (not the original square), this creates a physical
        board inconsistency. The player should report an error to trigger
        correction mode in the GameManager.

        Expected: _report_error("move_mismatch") is called.
        Failure: Error not triggered; board would be out of sync.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        errors_received = []

        def error_callback(error_type):
            errors_received.append(error_type)

        player.set_error_callback(error_callback)

        # Position: white knight on e4
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))

        player._do_request_move(board)

        # User lifts knight from e4
        player.on_piece_event("lift", chess.E4, board)

        # User places it on a different square (not e4) - this is wrong
        # Simulate the board change
        board.remove_piece_at(chess.E4)
        board.set_piece_at(chess.F6, chess.Piece(chess.KNIGHT, chess.WHITE))
        player.on_piece_event("place", chess.F6, board)

        # Error should have been reported
        assert len(errors_received) == 1, (
            f"Expected 1 error, got {len(errors_received)}: {errors_received}"
        )
        assert errors_received[0] == "move_mismatch", (
            f"Expected 'move_mismatch' error, got '{errors_received[0]}'"
        )

    def test_correction_mode_exit_restores_waiting_piece_selection_status(self):
        """Test that on_correction_mode_exit restores status in WAITING_PIECE_SELECTION.

        When correction mode exits while the player is waiting for piece selection,
        the status message should be restored to guide the user.

        Expected: Status message "Lift piece to select type" is shown.
        Failure: No status message or wrong message shown.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        status_messages = []

        def status_callback(msg):
            status_messages.append(msg)

        player.set_status_callback(status_callback)

        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))

        player._do_request_move(board)

        # Player should be in WAITING_PIECE_SELECTION
        assert player._phase == HandBrainPhase.WAITING_PIECE_SELECTION

        # Clear status messages
        status_messages.clear()

        # Simulate correction mode exit
        player.on_correction_mode_exit()

        # Status should be restored
        assert len(status_messages) == 1, f"Expected 1 status message, got {len(status_messages)}"
        assert status_messages[0] == "Lift piece to select type", (
            f"Expected 'Lift piece to select type', got '{status_messages[0]}'"
        )

    def test_opponent_piece_lift_triggers_correction_mode(self):
        """Test that lifting an opponent's piece triggers correction mode immediately.

        When a user lifts an opponent's piece, the physical board becomes
        inconsistent with the logical board (piece is off the board). Correction
        mode should be entered immediately on lift.

        Expected: _report_error("move_mismatch") is called on lift.
        Failure: Error not triggered; board would be out of sync.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        errors_received = []

        def error_callback(error_type):
            errors_received.append(error_type)

        player.set_error_callback(error_callback)

        # Position: white knight on e4, black bishop on d5
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))
        board.set_piece_at(chess.D5, chess.Piece(chess.BISHOP, chess.BLACK))

        player._do_request_move(board)

        # User lifts opponent's bishop from d5 - should immediately trigger correction mode
        player.on_piece_event("lift", chess.D5, board)

        # Error should have been reported immediately on lift
        assert len(errors_received) == 1, (
            f"Expected 1 error on lift, got {len(errors_received)}: {errors_received}"
        )
        assert errors_received[0] == "move_mismatch", (
            f"Expected 'move_mismatch' error, got '{errors_received[0]}'"
        )

    def test_opponent_piece_returned_correction_mode_exits(self):
        """Test that returning an opponent's piece allows correction mode to exit.

        Lifting an opponent's piece enters correction mode. Placing it back
        allows correction mode to exit (GameManager will detect board match).
        The player reports an error on lift, but placing back clears the
        opponent tracking so no additional error is reported.

        Expected: One error on lift, no additional error on place-back.
        Failure: Multiple errors reported or tracking not cleared.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        errors_received = []

        def error_callback(error_type):
            errors_received.append(error_type)

        player.set_error_callback(error_callback)

        # Position: white knight on e4, black bishop on d5
        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))
        board.set_piece_at(chess.D5, chess.Piece(chess.BISHOP, chess.BLACK))

        player._do_request_move(board)

        # User lifts opponent's bishop from d5 - enters correction mode
        player.on_piece_event("lift", chess.D5, board)

        # Should have one error from lift
        assert len(errors_received) == 1, (
            f"Expected 1 error after lift, got {len(errors_received)}: {errors_received}"
        )

        # User puts it back on the same square - no additional error
        player.on_piece_event("place", chess.D5, board)

        # Still only one error (from lift)
        assert len(errors_received) == 1, (
            f"Expected still 1 error after place-back, got {len(errors_received)}: {errors_received}"
        )

        # Opponent tracking should be cleared
        assert player._opponent_lifted_square is None, (
            "Opponent lifted square should be cleared after place-back"
        )

    def test_invalid_selection_flashes_leds(self):
        """Test that selecting a piece type with no legal moves flashes LEDs.

        When the user selects a piece type that has no legal moves,
        the invalid_selection_flash_callback should be called
        with the piece squares and flash count of 3.

        Expected: Callback called with squares and flash_count=3.
        Failure: Callback not called or called with wrong parameters.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)
        player.set_status_callback(MagicMock())

        flash_calls = []

        def flash_callback(squares, flash_count):
            flash_calls.append((squares, flash_count))

        player.set_invalid_selection_flash_callback(flash_callback)

        # Position: white rook on h1, but completely blocked by own pieces
        # Use a custom position where rook has no legal moves
        # King on e1, rook on h1, pieces blocking all rook moves
        board = chess.Board(fen=None)  # Empty board
        board.set_piece_at(chess.E1, chess.Piece(chess.KING, chess.WHITE))
        board.set_piece_at(chess.H1, chess.Piece(chess.ROOK, chess.WHITE))
        # Block rook horizontally: g1, f1 with pawns
        board.set_piece_at(chess.G1, chess.Piece(chess.PAWN, chess.WHITE))
        board.set_piece_at(chess.F1, chess.Piece(chess.PAWN, chess.WHITE))
        # Block rook vertically: h2 with pawn
        board.set_piece_at(chess.H2, chess.Piece(chess.PAWN, chess.WHITE))
        # Need black king
        board.set_piece_at(chess.E8, chess.Piece(chess.KING, chess.BLACK))

        player._do_request_move(board)

        # Clear any initial LED calls
        flash_calls.clear()

        # Select the blocked rook
        player.on_piece_event("lift", chess.H1, board)
        player.on_piece_event("place", chess.H1, board)

        # Flash callback should have been called with the rook square and count=3
        assert len(flash_calls) == 1, f"Expected 1 flash callback, got {len(flash_calls)}"
        squares, count = flash_calls[0]
        assert chess.H1 in squares, (
            f"Expected h1 in flash squares, got {[chess.square_name(s) for s in squares]}"
        )
        assert count == 3, f"Expected flash count 3, got {count}"

        # Player should be back in WAITING_PIECE_SELECTION
        assert player._phase == HandBrainPhase.WAITING_PIECE_SELECTION, (
            f"Expected WAITING_PIECE_SELECTION, got {player._phase.name}"
        )

    def test_on_new_game_resets_state_to_ready(self):
        """Test that on_new_game resets state from THINKING to READY.

        When a new game starts (starting position detected), the player must
        be in READY state so that request_move() can be called to start
        piece selection in REVERSE mode.

        Expected: State changes from THINKING to READY after on_new_game.
        Failure: State remains THINKING, blocking request_move calls.
        """
        player = self._create_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_indicated_move_callback(_game_plays_it)

        board = chess.Board()
        board.set_piece_at(chess.E4, chess.Piece(chess.KNIGHT, chess.WHITE))

        # Start a turn to put player in THINKING state
        player._do_request_move(board)
        assert player._state == PlayerState.THINKING, (
            f"Expected THINKING state after request_move, got {player._state.name}"
        )

        # Simulate new game (starting position detected)
        player.on_new_game()

        # State should now be READY
        assert player._state == PlayerState.READY, (
            f"Expected READY state after on_new_game, got {player._state.name}"
        )

        # Phase should be IDLE
        assert player._phase == HandBrainPhase.IDLE, (
            f"Expected IDLE phase after on_new_game, got {player._phase.name}"
        )


class TestHandBrainHint(_StartedOnMockEngine):
    """Test the ? key hint functionality for Hand+Brain modes."""

    def _create_player(self, mode: HandBrainMode):
        config = HandBrainConfig(
            mode=mode,
            engine_name="stockfish",
            time_limit_seconds=0.1,
            engine_path=self.engine_path,
        )
        return start_on(self.handle, config)

    def _create_normal_player(self):
        """Create a NORMAL mode Hand+Brain player with mock engine."""
        return self._create_player(HandBrainMode.NORMAL)

    def _create_reverse_player(self):
        """Create a REVERSE mode Hand+Brain player with mock engine."""
        return self._create_player(HandBrainMode.REVERSE)

    def test_normal_mode_hint_returns_stored_best_move(self):
        """Test that get_hint in NORMAL mode returns the stored best move.

        In NORMAL mode, the engine computes the best move to derive the piece
        type suggestion. The ? key should return this stored move.

        Expected: get_hint returns the same move that was computed for the suggestion.
        """
        player = self._create_normal_player()
        player.set_piece_squares_led_callback(MagicMock())
        player.set_move_callback(MagicMock())
        player.set_brain_hint_callback(MagicMock())
        player.set_status_callback(MagicMock())

        board = chess.Board()
        # Configure engine to return e2e4
        self.handle.engine.play_results = [chess.Move.from_uci("e2e4")]

        # Start the turn (computes suggestion)
        player._do_request_move(board)

        # Wait for computation to complete
        wait_until(lambda: player._suggested_best_move is not None)

        # Now get_hint should return the stored best move
        hint = player.get_hint(board)

        assert hint is not None, "Expected hint to be available after suggestion computed"
        assert hint.uci() == "e2e4", f"Expected hint to be e2e4, got {hint.uci()}"

    def test_reverse_mode_hint_computes_and_shows_piece_type(self):
        """Test that get_hint in REVERSE mode computes best move and shows piece type.

        In REVERSE mode, the ? key should compute the engine's best move and
        light up all squares with that piece type (like NORMAL mode does automatically).

        Expected: get_hint returns the computed move and triggers LED callback.
        """
        player = self._create_reverse_player()

        led_calls = []

        def led_callback(squares):
            led_calls.append(squares)

        player.set_piece_squares_led_callback(led_callback)
        player.set_move_callback(MagicMock())
        player.set_status_callback(MagicMock())

        board = chess.Board()
        # Configure engine to return e2e4 (pawn move)
        self.handle.engine.play_results = [chess.Move.from_uci("e2e4")]

        # Get hint
        hint = player.get_hint(board)

        assert hint is not None, "Expected hint to be available"
        assert hint.uci() == "e2e4", f"Expected hint to be e2e4, got {hint.uci()}"

        # LED callback should have been called with pawn squares
        assert len(led_calls) == 1, (
            f"Expected LED callback to be called once, called {len(led_calls)} times"
        )

        # All white pawns should be lit (a2-h2)
        pawn_squares = [
            chess.A2,
            chess.B2,
            chess.C2,
            chess.D2,
            chess.E2,
            chess.F2,
            chess.G2,
            chess.H2,
        ]
        assert set(led_calls[0]) == set(pawn_squares), (
            f"Expected pawn squares, got {[chess.square_name(s) for s in led_calls[0]]}"
        )

    def test_normal_mode_hint_returns_none_before_suggestion(self):
        """Test that get_hint returns None before suggestion is computed.

        Expected: get_hint returns None if called before the engine has finished.
        """
        player = self._create_normal_player()

        board = chess.Board()

        # Don't start the turn - no suggestion computed yet
        hint = player.get_hint(board)

        assert hint is None, "Expected hint to be None before suggestion computed"

    def test_bind_board_cues_wires_hint_and_led_callbacks(self):
        """The game must not isinstance HandBrainPlayer to attach cues.

        Failure: bind_board_cues is missing or a no-op, so NORMAL hints never
        reach the clock and REVERSE never lights piece squares.
        """
        player = self._create_normal_player()
        hints = []
        leds = []
        flashes = []
        player.bind_board_cues(
            brain_hint=lambda color, symbol: hints.append((color, symbol)),
            piece_squares_led=lambda squares: leds.append(list(squares)),
            invalid_selection_flash=lambda squares, count: flashes.append((list(squares), count)),
        )
        player._brain_hint_callback("white", "N")
        player._piece_squares_led_callback([chess.E2])
        player._invalid_selection_flash_callback([chess.E2], 2)
        assert hints == [("white", "N")]
        assert leds == [[chess.E2]]
        assert flashes == [([chess.E2], 2)]

    def test_help_key_result_normal_shows_stored_move(self):
        """NORMAL ? must return the stored move so the board paints it.

        Failure: None (standard analysis hint runs) or show_move is None.
        """
        player = self._create_normal_player()
        move = chess.Move.from_uci("e2e4")
        player._suggested_best_move = move
        result = player.help_key_result(chess.Board())
        assert result is not None
        assert result.show_move == move

    def test_help_key_result_reverse_consumes_key_without_board_arrow(self):
        """REVERSE ? lights LEDs inside get_hint; the board must not also arrow.

        Failure: show_move is set, so main paints a full-move hint on reverse.
        """
        player = self._create_reverse_player()
        result = player.help_key_result(chess.Board())
        assert result is not None
        assert result.show_move is None


if __name__ == "__main__":
    unittest.main()
