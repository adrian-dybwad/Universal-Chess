# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Correction mode must not abandon a remote game that is already at start.

Why these tests exist
---------------------
Starting-position detection ran before the physical==logical match check.
A Lichess game that connected at ply 0, then entered correction while the
pieces were unset, treated the completed starting setup as a new game.
Local matching start must still reset (takeback to ply 0 with the clock
running), and a finished opening at start must reset rather than exit.
"""

from unittest.mock import MagicMock

import chess

from universalchess.managers.game.correction_flow import handle_field_event_in_correction_mode
from universalchess.state.chess_game import ChessGameState

START = ChessGameState.STARTING_POSITION_STATE


def _occupancy(board: chess.Board) -> bytearray:
    state = bytearray(64)
    for square in chess.SQUARES:
        state[square] = 1 if board.piece_at(square) is not None else 0
    return state


def _run(
    *,
    chess_board,
    physical,
    monkeypatch,
    game_is_over=False,
    allow_matching_continue=False,
):
    monkeypatch.setattr(
        "universalchess.managers.game.correction_flow.time.sleep", lambda *_a, **_k: None
    )
    board_module = MagicMock()
    board_module.getChessState.return_value = physical
    reset = MagicMock()
    exit_correction = MagicMock()
    handle_field_event_in_correction_mode(
        piece_event=1,
        board_module=board_module,
        board_size=64,
        chess_board=chess_board,
        chess_board_to_state_fn=_occupancy,
        reset_game_fn=reset,
        exit_correction_mode_fn=exit_correction,
        provide_correction_guidance_fn=MagicMock(),
        game_is_over=game_is_over,
        allow_matching_continue=allow_matching_continue,
    )
    return reset, exit_correction


def test_correction_at_remote_live_start_exits_instead_of_abandoning(monkeypatch):
    """Remote ply-0 catch-up must leave correction and keep the game.

    How the regression manifests: reset_game_fn runs and exit_correction does not.
    """
    reset, exit_correction = _run(
        chess_board=chess.Board(),
        physical=START,
        monkeypatch=monkeypatch,
        allow_matching_continue=True,
    )
    reset.assert_not_called()
    exit_correction.assert_called_once()


def test_correction_at_local_live_start_resets(monkeypatch):
    """Local matching start must reset, not exit correction alone.

    Why: takeback to ply 0 with the clock still running left occupancy at start.
    Catch-up continue exited correction with no double beep and the clock kept
    counting.

    How the regression manifests: exit_correction runs and reset_game_fn does not.
    """
    reset, exit_correction = _run(
        chess_board=chess.Board(),
        physical=START,
        monkeypatch=monkeypatch,
        allow_matching_continue=False,
    )
    reset.assert_called_once()
    exit_correction.assert_not_called()


def test_correction_start_still_abandons_a_game_in_progress(monkeypatch):
    """Physical start during a midgame must still abandon.

    How the regression manifests: reset_game_fn is not called after e4.
    """
    board = chess.Board()
    board.push_san("e4")
    reset, exit_correction = _run(chess_board=board, physical=START, monkeypatch=monkeypatch)
    reset.assert_called_once()
    exit_correction.assert_not_called()


def test_correction_at_finished_start_resets_instead_of_exiting(monkeypatch):
    """Matching start after a flag/resign must reset, not exit correction alone.

    Why: takeback to ply 0 then TIME_FORFEIT leaves occupancy at start with
    ``is_game_over`` set. Match-first exit left the finished result in place.

    How the regression manifests: exit_correction runs and reset_game_fn does not.
    """
    reset, exit_correction = _run(
        chess_board=chess.Board(),
        physical=START,
        monkeypatch=monkeypatch,
        game_is_over=True,
        allow_matching_continue=True,
    )
    reset.assert_called_once()
    exit_correction.assert_not_called()
