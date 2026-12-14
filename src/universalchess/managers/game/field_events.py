# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Field event routing for GameManager.

This module extracts the orchestration of physical board field events (LIFT/PLACE)
from `GameManager._process_field_event` while preserving behavior.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import chess

from universalchess.board.logging import log
from universalchess.managers.events import EVENT_LIFT_PIECE, EVENT_PLACE_PIECE
from universalchess.players.base import PlayerType
from universalchess.state.chess_game import ChessGameState
from universalchess.utils.led import LedCallbacks

from .move_state import INVALID_SQUARE


def find_legal_move_matching_occupancy(
    board: chess.Board,
    physical_state,
    chess_board_to_state_fn: Callable[[chess.Board], bytearray | None],
    *,
    from_square: int | None = None,
    prefer_to_square: int | None = None,
) -> chess.Move | None:
    """Return the unique legal move whose resulting occupancy matches ``physical_state``.

    Presence-only boards cannot distinguish promotions of the same from-to: all
    four share one occupancy, so a match is returned *without* a promotion piece
    and the chooser in ``on_player_move`` decides. Distinct from-to pairs have
    distinct occupancy (quiet vs capture vs en passant vs castling), so a unique
    match is the move that produced the layout.

    ``prefer_to_square`` selects among matches when more than one from-to
    compares equal (sensor ghosts). It does not reject a unique match whose
    destination differs from the PLACE square: a knight slid along an L emits
    PLACE on intermediates that are never legal destinations, while occupancy
    already (or finally) shows the L destination.

    Returns None when occupancy matches no legal move, or when two from-to
    pairs match and ``prefer_to_square`` does not name exactly one of them.
    """
    if physical_state is None:
        return None
    if from_square is not None and from_square == INVALID_SQUARE:
        from_square = None

    matches: dict[tuple[int, int], chess.Move] = {}
    for move in board.legal_moves:
        if from_square is not None and move.from_square != from_square:
            continue
        key = (move.from_square, move.to_square)
        if key in matches:
            continue
        after = board.copy(stack=False)
        after.push(move)
        expected = chess_board_to_state_fn(after)
        if expected is not None and ChessGameState.states_match(physical_state, expected):
            matches[key] = move

    if not matches:
        return None

    chosen: chess.Move | None = None
    if prefer_to_square is not None:
        preferred = [move for (_, to_sq), move in matches.items() if to_sq == prefer_to_square]
        if len(preferred) == 1:
            chosen = preferred[0]
        elif len(preferred) > 1:
            return None
    if chosen is None:
        if len(matches) != 1:
            return None
        chosen = next(iter(matches.values()))

    if chosen.promotion is not None:
        return chess.Move(chosen.from_square, chosen.to_square)
    return chosen


def _side_to_move_forms_own_moves(ctx: FieldEventContext) -> bool:
    """True when occupancy of a legal resulting position is this side's own ply.

    Engine and remote (Lichess) turns wait for a server or engine move.
    Occupancy that happens to match a legal layout is not that ply -- it is a
    displaced piece. Stubs without ``get_current_player`` keep the occupancy
    shortcut so human-style tests stay unchanged.
    """
    getter = getattr(ctx.player_manager, "get_current_player", None)
    if getter is None:
        return True
    player = getter(ctx.chess_board)
    ptype = getattr(player, "player_type", None)
    if ptype is None:
        return True
    return ptype == PlayerType.HUMAN


@dataclass(frozen=True)
class FieldEventContext:
    chess_board: chess.Board
    move_state: object
    correction_mode: object
    player_manager: object
    board_module: object
    led: LedCallbacks

    # Callbacks
    event_callback: Callable | None
    enter_correction_mode_fn: Callable[[], None]
    provide_correction_guidance_fn: Callable[[object, object], None]
    handle_field_event_in_correction_mode_fn: Callable[[int, int], None]  # (piece_event, field)
    handle_piece_event_without_player_fn: Callable[[int], None]
    on_piece_event_fn: Callable[[str, int, chess.Board], None]
    on_player_move_fn: Callable[[chess.Move], bool]
    handle_king_lift_resign_fn: Callable[[int], None]
    check_takeback_fn: Callable[[], bool]

    # Menu state and callbacks
    get_kings_in_center_menu_active_fn: Callable[[], bool]
    set_kings_in_center_menu_active_fn: Callable[[bool], None]
    on_kings_in_center_cancel_fn: Callable[[], None] | None

    get_king_lift_resign_menu_active_fn: Callable[[], bool]
    set_king_lift_resign_menu_active_fn: Callable[[bool], None]
    on_king_lift_resign_cancel_fn: Callable[[], None] | None

    # Expected state helper
    chess_board_to_state_fn: Callable[[chess.Board], bytearray | None]

    # Setup mode (Chessnut): when active, the emulator tracks lift/place as a board
    # setup (relocations), so this module must NOT interpret them as chess moves.
    setup_mode_active_fn: Callable[[], bool] = lambda: False

    # Whether putting the pieces back may undo the last move
    # (GameManager._physical_takeback_allowed).
    physical_takeback_allowed_fn: Callable[[], bool] = lambda: False

    # Called when the board shows a legal move for a turn that waits for its
    # move. True when that is the user's opening against a connected app and
    # the app's seat moved to the other colour
    # (GameManager._seat_app_against_users_opening).
    seat_app_against_users_opening_fn: Callable[[], bool] = lambda: False


def _users_opening_seats_the_app(ctx: FieldEventContext, placed_square: int) -> bool:
    """Whether the board shows a legal move that seats a connected app on the other colour.

    Only a legal layout is offered: a displaced piece must still be refused,
    not move the app's seat.
    """
    move = find_legal_move_matching_occupancy(
        ctx.chess_board,
        ctx.board_module.getChessState(),
        ctx.chess_board_to_state_fn,
        from_square=getattr(ctx.move_state, "source_square", INVALID_SQUARE),
        prefer_to_square=placed_square,
    )
    return move is not None and ctx.seat_app_against_users_opening_fn()


def _enter_physical_correction(ctx: FieldEventContext) -> None:
    """Beep and enter correction mode with guidance toward the game position."""
    ctx.board_module.beep(ctx.board_module.SOUND_WRONG_MOVE, event_type="error")
    ctx.enter_correction_mode_fn()
    current_state = ctx.board_module.getChessState()
    expected_state = ctx.chess_board_to_state_fn(ctx.chess_board)
    if current_state is not None and expected_state is not None:
        ctx.provide_correction_guidance_fn(current_state, expected_state)


def _last_move_origins(board: chess.Board) -> dict[int, int]:
    """Map each square the last move landed a piece on to the square it came from.

    One entry per moved piece: the king and the rook for a castle, the moving
    piece otherwise. Empty when no move has been played.
    """
    if not board.move_stack:
        return {}
    move = board.peek()
    before = board.copy(stack=1)
    before.pop()
    origins = {move.to_square: move.from_square}
    if before.is_castling(move):
        rank = chess.square_rank(move.from_square)
        rook_from, rook_to = (7, 5) if before.is_kingside_castling(move) else (0, 3)
        origins[chess.square(rook_to, rank)] = chess.square(rook_from, rank)
    return origins


def _lift_may_begin_takeback(
    ctx: FieldEventContext,
    field: int,
    piece_color: chess.Color | None,
) -> bool:
    """Whether this lift is the last move's piece, lifted as the first step of a takeback.

    Not when a move is under way (the side to move lifted its piece, so this is
    the piece it captures), and not when no physical takeback is allowed.
    """
    if piece_color is None or piece_color == ctx.chess_board.turn:
        return False
    if field not in _last_move_origins(ctx.chess_board):
        return False
    if getattr(ctx.move_state, "source_square", INVALID_SQUARE) != INVALID_SQUARE:
        return False
    return ctx.physical_takeback_allowed_fn()


def _continue_physical_takeback(ctx: FieldEventContext, field: int) -> None:
    """Read the placement after a takeback's first lift; the completed takeback was already popped.

    Back where it was lifted from, the piece changes nothing. On its origin with
    a captured piece or the castling rook still to return, correction guides
    that piece without a sound. Anywhere else the lift was not a takeback, and
    the misplaced piece is signalled as any other.
    """
    lifted_square = ctx.move_state.takeback_lift_square
    ctx.move_state.takeback_lift_square = INVALID_SQUARE
    current_state = ctx.board_module.getChessState()
    expected_state = ctx.chess_board_to_state_fn(ctx.chess_board)
    if current_state is not None and ChessGameState.states_match(current_state, expected_state):
        log.info(
            "[GameManager.receive_field] Last-moved piece put back on %s - no takeback",
            chess.square_name(lifted_square),
        )
        return
    if field == _last_move_origins(ctx.chess_board).get(lifted_square):
        log.info(
            "[GameManager.receive_field] Takeback under way from %s - "
            "guiding the pieces still to return",
            chess.square_name(lifted_square),
        )
        ctx.enter_correction_mode_fn()
        if current_state is not None:
            ctx.provide_correction_guidance_fn(current_state, expected_state)
        return
    log.warning(
        "[GameManager.receive_field] Last-moved piece from %s placed on %s, "
        "not its origin - entering correction mode",
        chess.square_name(lifted_square),
        chess.square_name(field),
    )
    _enter_physical_correction(ctx)


def _place_is_noise_on_matching_board(ctx: FieldEventContext) -> bool:
    """Return True when a PLACE cannot be a move: occupancy already matches and nothing is in progress.

    Used to drop reed-bounce and trailing-duplicate PLACE events that would
    otherwise become destination-only moves and enter correction mode. Returns
    False when occupancy cannot be read, so a failed state query does not
    swallow a real PLACE.
    """
    if getattr(ctx.move_state, "source_square", INVALID_SQUARE) != INVALID_SQUARE:
        return False
    expected_state = ctx.chess_board_to_state_fn(ctx.chess_board)
    physical_state = ctx.board_module.getChessState()
    if expected_state is None or physical_state is None:
        return False
    try:
        physical_len = len(physical_state)
    except TypeError:
        # Unreadable occupancy (tests, a failed state query) must not swallow a PLACE.
        return False
    if physical_len != 64:
        return False
    return ChessGameState.states_match(physical_state, expected_state)


def process_field_event(
    ctx: FieldEventContext, piece_event: int, field: int, time_in_seconds: float
) -> None:
    """Process one field event (LIFT=0, PLACE=1)."""
    field_name = chess.square_name(field)

    # Piece color selection rules:
    # - LIFT: use color_at(field)
    # - PLACE: use stored source_piece_color (captures), fallback to color_at(field)
    if piece_event == 0:
        if ctx.event_callback is not None:
            ctx.event_callback(EVENT_LIFT_PIECE, piece_event, field, time_in_seconds)
        piece_color = ctx.chess_board.color_at(field)
    else:
        if ctx.event_callback is not None:
            ctx.event_callback(EVENT_PLACE_PIECE, piece_event, field, time_in_seconds)
        if getattr(ctx.move_state, "source_piece_color", None) is not None:
            piece_color = ctx.move_state.source_piece_color
        else:
            piece_color = ctx.chess_board.color_at(field)

    # In setup mode the emulator has already been notified above (event_callback)
    # and is tracking this lift/place as a board-setup relocation. Suppress all
    # move interpretation so arbitrary setup manipulation is never read as a move.
    if ctx.setup_mode_active_fn():
        log.debug(
            f"[GameManager.receive_field] setup mode active - suppressing move "
            f"interpretation for {'LIFT' if piece_event == 0 else 'PLACE'} {field_name}"
        )
        return

    log.info(
        f"[GameManager.receive_field] piece_event={piece_event} field={field} fieldname={field_name} "
        f"color_at={'White' if piece_color else 'Black'} time_in_seconds={time_in_seconds}"
    )

    is_lift = piece_event == 0

    # ===========================================================================
    # KING LIFT RESIGN: Always handle this gesture, even during correction mode
    # or Hand+Brain mode. This is a board-level safety mechanism.
    # ===========================================================================
    if is_lift:
        # Check if a king was lifted - triggers resign timer
        ctx.handle_king_lift_resign_fn(field)
    # Cancel king-lift resign timer on any piece placement
    elif ctx.move_state.king_lift_timer is not None:
        ctx.move_state.forget_king_lift()
        log.debug("[process_field_event] Cancelled king-lift resign timer on PLACE")

        if ctx.get_king_lift_resign_menu_active_fn():
            log.info("[process_field_event] King placed - cancelling resign menu")
            ctx.set_king_lift_resign_menu_active_fn(False)
            if ctx.on_king_lift_resign_cancel_fn:
                ctx.on_king_lift_resign_cancel_fn()

    # ===========================================================================
    # TAKEBACK DETECTION: After every PLACE event, check if the physical board
    # matches the position before the last move. This catches takebacks regardless
    # of how the pieces were moved (any order, with or without preceding LIFTs).
    # ===========================================================================
    if not is_lift and len(ctx.chess_board.move_stack) > 0:
        if ctx.check_takeback_fn():
            log.info("[process_field_event] Takeback detected and executed")
            return

    # ===========================================================================
    # CASTLING ROOK-FOLLOW: after the king's two-square move the rook must be
    # physically moved to its castling square. That follow-up is the completion of
    # the castle, not a new move - recognise it here (before the no-legal-moves
    # guard, which would otherwise see the rook as an illegal piece on the
    # opponent's turn). Any interaction other than the expected rook move is
    # treated as invalid and handed to correction mode. A reply indicated before
    # the rook moved takes the rook into the move it guides (see
    # GameManager._take_castling_rook_still_to_move), so this is not armed then.
    # ===========================================================================
    rook_pending = getattr(ctx.move_state, "castling_rook_pending", None)
    if rook_pending is not None:
        rook_from, rook_to = rook_pending
        if is_lift:
            if field == rook_from:
                return  # expected: wait for the rook to be placed on its castling square
            log.warning(
                f"[process_field_event] Expected castling rook from "
                f"{chess.square_name(rook_from)}, but {chess.square_name(field)} was lifted - "
                "entering correction mode"
            )
        elif field == rook_to:
            ctx.move_state.castling_rook_pending = None
            log.info(
                f"[process_field_event] Castling completed: rook placed on {chess.square_name(rook_to)}"
            )
            if ctx.correction_mode.is_active:
                # A correction began before the rook moved; the placed rook
                # may be all it awaits.
                ctx.handle_field_event_in_correction_mode_fn(piece_event, field)
                return
            ctx.board_module.beep(ctx.board_module.SOUND_GENERAL, event_type="piece_event")
            ctx.led.off()
            ctx.led.single_fast(rook_to, repeat=1)
            return
        else:
            log.warning(
                f"[process_field_event] Castling rook expected on {chess.square_name(rook_to)}, "
                f"but placed on {chess.square_name(field)} - entering correction mode"
            )

        # Anything other than the expected rook move invalidates the rook-follow;
        # hand off to correction mode for full board reconciliation.
        ctx.move_state.castling_rook_pending = None
        _enter_physical_correction(ctx)
        return

    def _try_execute_normal_move_from_physical_state(*, placed_square: int) -> bool:
        """Attempt to execute the side to move's own move based on physical board state.

        Occupancy of a unique legal resulting position from the lifted source is
        accepted even when ``placed_square`` is a path square rather than the
        destination (knight L-slides, slider detours). ``placed_square`` is only
        used to break a tie when two from-to pairs match the same occupancy.
        """
        source_square = getattr(ctx.move_state, "source_square", INVALID_SQUARE)
        if source_square == INVALID_SQUARE:
            return False

        current_physical_state = ctx.board_module.getChessState()
        if current_physical_state is None:
            return False

        # If the player put the lifted piece back on its source square and the physical board
        # matches the logical board, treat this as a cancelled move and clear the source square.
        expected_state_now = ctx.chess_board_to_state_fn(ctx.chess_board)
        if expected_state_now is not None and ChessGameState.states_match(
            current_physical_state, expected_state_now
        ):
            if placed_square == source_square:
                ctx.move_state.source_square = INVALID_SQUARE
            return False

        # Occupancy of a unique legal resulting position is the board layout, not
        # the PLACE square. Knights slid along an L PLACE on intermediates that
        # are never legal destinations; requiring placed_square to be the dest
        # rejected those layouts even when occupancy already matched the L move.
        # prefer_to_square still wins when two from-to pairs match (sensor
        # ghosts); a unique match whose dest differs from the PLACE is accepted.
        submitted_move = find_legal_move_matching_occupancy(
            ctx.chess_board,
            current_physical_state,
            ctx.chess_board_to_state_fn,
            from_square=source_square,
            prefer_to_square=placed_square,
        )
        if submitted_move is None:
            return False

        log.info(
            f"[GameManager.receive_field] Physical board matches expected state after {submitted_move.uci()} - "
            f"accepting normal move {submitted_move.uci()} directly"
        )
        accepted = bool(ctx.on_player_move_fn(submitted_move))
        # Defensive: clear the source square on acceptance so subsequent PLACE events
        # during a noisy sequence don't attempt to "re-accept" the same move.
        if accepted:
            ctx.move_state.source_square = INVALID_SQUARE
        return accepted

    # When a resign menu is active (kings-in-center or king-lift), check for:
    # 1. Board corrected (pieces returned to position) → cancel menu
    # 2. LIFT event → cancel menu and enter correction mode to guide pieces back
    if ctx.get_kings_in_center_menu_active_fn() or ctx.get_king_lift_resign_menu_active_fn():
        expected_state = ctx.chess_board_to_state_fn(ctx.chess_board)
        current_state = ctx.board_module.getChessState()

        if current_state is not None and expected_state is not None:
            if ChessGameState.states_match(current_state, expected_state):
                log.info(
                    "[GameManager.receive_field] Board corrected while resign menu active - cancelling menu"
                )
                if ctx.get_kings_in_center_menu_active_fn():
                    ctx.set_kings_in_center_menu_active_fn(False)
                    if ctx.on_kings_in_center_cancel_fn:
                        ctx.on_kings_in_center_cancel_fn()
                if ctx.get_king_lift_resign_menu_active_fn():
                    ctx.set_king_lift_resign_menu_active_fn(False)
                    ctx.move_state.forget_king_lift()
                    if ctx.on_king_lift_resign_cancel_fn:
                        ctx.on_king_lift_resign_cancel_fn()
                return

        if is_lift:
            log.info(
                "[GameManager.receive_field] Piece lifted while resign menu active - cancelling menu and entering correction mode"
            )
            if ctx.get_kings_in_center_menu_active_fn():
                ctx.set_kings_in_center_menu_active_fn(False)
                if ctx.on_kings_in_center_cancel_fn:
                    ctx.on_kings_in_center_cancel_fn()
            if ctx.get_king_lift_resign_menu_active_fn():
                ctx.set_king_lift_resign_menu_active_fn(False)
                ctx.move_state.forget_king_lift()
                if ctx.on_king_lift_resign_cancel_fn:
                    ctx.on_king_lift_resign_cancel_fn()
            ctx.enter_correction_mode_fn()
            if current_state is not None and expected_state is not None:
                ctx.provide_correction_guidance_fn(current_state, expected_state)
            return

        return  # Skip all other processing while menu is active (PLACE events)

    # Handle correction mode - piece events help correct the board
    if ctx.correction_mode.is_active:
        # The pieces follow a move the game already played (an engine's, a
        # remote opponent's or an app's): every event is a step toward it or a
        # piece off it, never the side to move's own move.
        if getattr(ctx.correction_mode, "transcription", None) is not None:
            ctx.handle_field_event_in_correction_mode_fn(piece_event, field)
            return

        # Human move: occupancy that uniquely matches a legal resulting
        # position is a completed move, even if this PLACE is on a path square
        # that is not a legal destination. Not for an engine, Lichess or app
        # turn still waiting for its move: a refused d7d5 for a ChessLink app's
        # seat, set down on d5 again, was played here though the app never lit
        # it (the same guard as the wait check below). Exit correction here
        # rather than via GameManager._exit_correction_mode: that helper
        # re-prompts the side to move, and execute_complete_move already
        # switched the turn.
        if piece_event == 1 and _side_to_move_forms_own_moves(ctx):
            source_square = getattr(ctx.move_state, "source_square", INVALID_SQUARE)
            submitted_move = find_legal_move_matching_occupancy(
                ctx.chess_board,
                ctx.board_module.getChessState(),
                ctx.chess_board_to_state_fn,
                from_square=source_square if source_square != INVALID_SQUARE else None,
                prefer_to_square=field,
            )
            if submitted_move is not None:
                log.info(
                    f"[GameManager.receive_field] (correction_mode) Physical board matches expected state "
                    f"after {submitted_move.uci()} - accepting legal occupancy as the move"
                )
                accepted = bool(ctx.on_player_move_fn(submitted_move))
                if accepted and getattr(ctx.correction_mode, "transcription", None) is None:
                    ctx.correction_mode.exit()
                    ctx.move_state.source_square = INVALID_SQUARE
                return

        ctx.handle_field_event_in_correction_mode_fn(piece_event, field)
        return

    # If no PlayerManager, handle piece events directly
    if not ctx.player_manager:
        if not is_lift:
            ctx.handle_piece_event_without_player_fn(field)
        return

    # PHYSICAL TAKEBACK: the last move's piece lifted while a takeback is allowed
    # is held as a possible takeback, without a sound or light; the placement
    # that follows decides (_continue_physical_takeback). Any other lift means a
    # capture of that piece, so the possible takeback is dropped.
    if is_lift:
        if _lift_may_begin_takeback(ctx, field, piece_color):
            ctx.move_state.takeback_lift_square = field
            log.info(
                "[GameManager.receive_field] Last-moved piece lifted from %s - possible takeback",
                field_name,
            )
            return
        ctx.move_state.takeback_lift_square = INVALID_SQUARE
    elif ctx.move_state.takeback_lift_square != INVALID_SQUARE:
        _continue_physical_takeback(ctx, field)
        return

    # Track normal move source square on LIFT so bumps can be tolerated and the final board state can be used.
    if (
        is_lift
        and piece_color is not None
        and piece_color == ctx.chess_board.turn
        and getattr(ctx.move_state, "source_square", INVALID_SQUARE) == INVALID_SQUARE
    ):
        # Only treat this as a move start if the square has at least one legal move.
        if any(move.from_square == field for move in ctx.chess_board.legal_moves):
            ctx.move_state.source_square = field

    # PLACE with no move in progress on a board that already matches: reed bounce,
    # trailing duplicate after occupancy already accepted the move, or a ghost
    # PLACE on an occupied square. Forming a destination-only move from this
    # enters correction mode. A real missed-lift move vacates a source square, so occupancy
    # no longer matches and this guard does not fire. Checked before
    # _try_execute_normal_move_from_physical_state, which clears source_square
    # on a put-back; that PLACE must still reach the player so the lift buffer
    # is cleared.
    if not is_lift and _place_is_noise_on_matching_board(ctx):
        log.info(
            f"[GameManager.receive_field] PLACE {field_name} while physical board already "
            "matches logical position and no move is in progress - ignoring"
        )
        return

    # Waiting for engine/Lichess: occupancy of a legal layout is not that ply.
    # Accepting it locally desyncs from the server, and the indicated move
    # would then be refused. A connected app's seat is the exception at the
    # start of a game: an app on Black lights nothing until White moves, so the
    # user's legal opening is what shows the app's seat is the other colour;
    # once it moves there, the move is the user's own and is played below.
    if (
        not is_lift
        and not _side_to_move_forms_own_moves(ctx)
        and not _users_opening_seats_the_app(ctx, field)
    ):
        expected_state = ctx.chess_board_to_state_fn(ctx.chess_board)
        physical_state = ctx.board_module.getChessState()
        if expected_state is not None and physical_state is not None:
            try:
                physical_len = len(physical_state)
            except TypeError:
                physical_len = 0
            if physical_len == 64 and not ChessGameState.states_match(
                physical_state, expected_state
            ):
                log.warning(
                    "[GameManager.receive_field] Physical board does not match while "
                    "waiting for a remote/engine move - entering correction mode"
                )
                ctx.board_module.beep(ctx.board_module.SOUND_WRONG_MOVE, event_type="error")
                ctx.enter_correction_mode_fn()
                ctx.provide_correction_guidance_fn(physical_state, expected_state)
                return

    # BOARD STATE VALIDATION FOR NORMAL MOVES (must happen BEFORE forwarding to player)
    if not is_lift:
        if _try_execute_normal_move_from_physical_state(placed_square=field):
            return

    # Check for "piece with no legal moves" on LIFT events
    # ANY piece lifted without valid moves should trigger correction mode - not just
    # the current player's piece. This handles:
    # - Current player lifting a blocked/pinned piece
    # - Player lifting opponent's piece (which has no legal moves since it's not their turn)
    # - Lifting an empty square (piece_color is None, handled separately)
    if is_lift and piece_color is not None:
        # If the lifted piece is the opponent's piece, this is often the first step of a legal capture
        # (players frequently lift the captured piece before moving their own piece).
        #
        # Do not enter correction mode just because the opponent piece has no legal moves on this turn;
        # instead, only treat it as an error if there is no legal capture to this square.
        # If a normal move is already in progress (source lifted), tolerate bumps without
        # forcing correction mode due to turn-dependent legal move evaluation.
        skip_no_legal_moves_check = (
            getattr(ctx.move_state, "source_square", INVALID_SQUARE) != INVALID_SQUARE
        )
        if not skip_no_legal_moves_check and piece_color != ctx.chess_board.turn:
            has_legal_capture_to_square = any(
                (move.to_square == field and ctx.chess_board.is_capture(move))
                for move in ctx.chess_board.legal_moves
            )
            if has_legal_capture_to_square:
                skip_no_legal_moves_check = True

        if not skip_no_legal_moves_check:
            # Check if this piece has any legal moves from this square (turn-dependent).
            has_legal_moves = any(move.from_square == field for move in ctx.chess_board.legal_moves)
            if not has_legal_moves:
                log.warning(
                    f"[GameManager.receive_field] Piece at {chess.square_name(field)} has no legal moves - "
                    "entering correction mode"
                )
                _enter_physical_correction(ctx)
                return

    # Forward to player manager (after board state validation to avoid incorrect move formation)
    ctx.on_piece_event_fn("lift" if is_lift else "place", field, ctx.chess_board)

    # Note: King lift resign is now handled at the start of process_field_event
    # to ensure it works even during correction mode or Hand+Brain mode.


__all__ = [
    "FieldEventContext",
    "find_legal_move_matching_occupancy",
    "process_field_event",
]
