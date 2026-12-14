# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Correction-mode flow helpers.

This module contains the correction-mode event processing rules. It is extracted from
`GameManager._handle_field_event_in_correction_mode` to reduce `GameManager` size and
make the correction subsystem more testable.
"""

import time
from collections.abc import Callable, Sequence

from universalchess.board.logging import log
from universalchess.state.chess_game import ChessGameState

from .correction_mode import CorrectionMode
from .starting_position import interpret_physical_start


def handle_field_event_in_correction_mode(
    *,
    piece_event: int,
    board_module,
    board_size: int,
    chess_board,
    chess_board_to_state_fn: Callable,
    reset_game_fn: Callable[[], None],
    exit_correction_mode_fn: Callable[[], None],
    provide_correction_guidance_fn: Callable[[Sequence[int], Sequence[int]], None],
    game_is_over: bool = False,
    allow_matching_continue: bool = False,
) -> None:
    """Handle field events while correction mode is active.

    Behavior preserved from prior inline implementation:
    - On PLACE events, delays briefly to let sensors settle (sliding pieces).
    - Reads current physical state.
    - If starting position is detected and the live game has left start, the
      live game has already ended while still at start, or matching start is a
      local new-game gesture, starts a new game in place (the current one is
      paused). Physical start that already
      matches an in-progress remote game (``allow_matching_continue``, a Lichess
      seek that connected before the pieces were set) exits correction instead.
    - Recomputes expected logical state from the authoritative chess board.
    - If physical matches expected, exits correction mode.
    - Otherwise updates guidance LEDs.

    Args:
        piece_event: 0=LIFT, 1=PLACE
        board_module: universalchess.board.board module (or compatible stub)
        board_size: Expected board size (64)
        chess_board: Current authoritative chess.Board
        chess_board_to_state_fn: Function to compute expected state from chess board
        reset_game_fn: Callback that pauses the current game and starts a new one
        exit_correction_mode_fn: Callback to exit correction mode
        provide_correction_guidance_fn: Callback to update LEDs for correction guidance
        game_is_over: When True, matching start is a new-game reset (clear finished
            result), not board catch-up
        allow_matching_continue: When True (remote ply-0 catch-up), matching start
            exits correction instead of resetting

    """
    # Small delay to allow sensors to settle after piece placement (sliding pieces).
    is_place = piece_event == 1
    if is_place:
        time.sleep(0.05)

    current_physical_state = board_module.getChessState()

    expected_state = chess_board_to_state_fn(chess_board)
    if expected_state is None:
        log.error(
            "[GameManager._handle_field_event_in_correction_mode] Cannot validate: failed to get logical board state"
        )
        return

    # Start gesture before the match exit so a finished game still at home
    # ranks is reset instead of treated as a successful correction.
    start_action = interpret_physical_start(
        current_state=current_physical_state,
        board_size=board_size,
        expected_logical_state=expected_state,
        game_is_over=game_is_over,
        allow_matching_continue=allow_matching_continue,
    )
    if start_action == "new_game":
        log.warning(
            "[GameManager._handle_field_event_in_correction_mode] Starting position detected during "
            "correction mode - pausing current game and starting new game"
        )
        reset_game_fn()
        return
    if start_action == "continue":
        log.info(
            "[GameManager._handle_field_event_in_correction_mode] Starting setup matches the live "
            "game, exiting correction mode"
        )
        board_module.beep(board_module.SOUND_GENERAL, event_type="game_event")
        exit_correction_mode_fn()
        return

    if current_physical_state is not None and ChessGameState.states_match(
        current_physical_state, expected_state
    ):
        log.info(
            "[GameManager._handle_field_event_in_correction_mode] Physical board now matches logical board, "
            "exiting correction mode"
        )
        board_module.beep(board_module.SOUND_GENERAL, event_type="game_event")
        exit_correction_mode_fn()
        return

    # Still incorrect → update guidance LEDs based on latest logical state.
    if current_physical_state is not None:
        current_expected_state = chess_board_to_state_fn(chess_board)
        if current_expected_state is not None:
            provide_correction_guidance_fn(current_physical_state, current_expected_state)


def handle_field_event_in_transcription(  # noqa: PLR0913 - keyword-only; each collaborator is injected
    *,
    piece_event: int,
    field: int,
    correction_mode: CorrectionMode,
    board_module: object,
    reset_game_fn: Callable[[], None],
    complete_fn: Callable[[], None],
    guide_fn: Callable[[Sequence[int]], None],
    game_is_over: bool = False,
) -> None:
    """Follow the pieces toward the move correction is showing.

    The move is complete once the board shows it and each of its pieces was
    set down where it lands (see ``Transcription.is_complete``); ``complete_fn``
    then ends the correction. Until then ``guide_fn`` lights the next step, or
    the pieces off the move first. A piece set down off the move where none
    belongs sounds the wrong-move tone once, until the board is back on the
    move. The pieces set out in the starting position start a new game, as in
    any correction.
    """
    transcription = correction_mode.transcription
    is_place = piece_event == 1
    if is_place:
        time.sleep(0.05)

    occupancy = board_module.getChessState()
    board_size = len(transcription.after_occupancy)
    if occupancy is None or len(occupancy) != board_size:
        return

    start_action = interpret_physical_start(
        current_state=occupancy,
        board_size=board_size,
        expected_logical_state=bytearray(transcription.after_occupancy),
        game_is_over=game_is_over,
    )
    if start_action == "new_game":
        log.warning(
            "[GameManager.transcription] Starting position set up while showing %s"
            " - starting a new game",
            transcription.move.uci(),
        )
        reset_game_fn()
        return

    if is_place:
        transcription.record_placement(field, occupancy)
    if transcription.is_complete(occupancy):
        complete_fn()
        return

    missing, extra = transcription.strays(occupancy)
    if not (missing or extra):
        correction_mode.error_signalled = False
    elif is_place and field in extra and not correction_mode.error_signalled:
        board_module.beep(board_module.SOUND_WRONG_MOVE, event_type="error")
        correction_mode.error_signalled = True
    guide_fn(occupancy)


__all__ = ["handle_field_event_in_correction_mode", "handle_field_event_in_transcription"]
