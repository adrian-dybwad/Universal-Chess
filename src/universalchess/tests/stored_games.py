# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Store games in a test database the way GameManager does, one move at a time."""

import chess

from universalchess.managers.game.move_persistence import persist_move_and_maybe_create_game

PRACTICE_FEN = "8/P7/8/8/8/8/8/4K2k w - - 0 1"
PRACTICE_MOVES = ("a7a8q",)
REAL_GAME_MOVES = ("e2e4", "e7e5")


def store_game(session, *, start_fen: str, moves, practice: bool | None = None) -> int:
    """Persist ``moves`` from ``start_fen`` as one in-progress game and return its id.

    ``practice=None`` omits the argument, as every caller written before the
    practice flag existed does.
    """
    board = chess.Board(start_fen)
    game_db_id = -1
    extra = {} if practice is None else {"practice": practice}
    for index, uci in enumerate(moves):
        fen_before = board.fen()
        board.push_uci(uci)
        game_db_id, committed = persist_move_and_maybe_create_game(
            session=session,
            is_first_move=index == 0,
            current_game_db_id=game_db_id,
            source_file="test",
            game_info={},
            fen_before_move=fen_before,
            move_uci=uci,
            fen_after_move=board.fen(),
            white_clock=None,
            black_clock=None,
            **extra,
        )
        assert committed, uci
    return game_db_id


def store_real_game(session) -> int:
    """A recorded game in progress, as a game paused behind practice is."""
    return store_game(session, start_fen=chess.STARTING_FEN, moves=REAL_GAME_MOVES)


def store_practice_game(session) -> int:
    """A practice game with one move played."""
    return store_game(session, start_fen=PRACTICE_FEN, moves=PRACTICE_MOVES, practice=True)
