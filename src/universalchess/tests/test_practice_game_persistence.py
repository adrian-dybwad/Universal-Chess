# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Practice games are stored like any other game, marked as practice.

Why these tests exist
---------------------
A practice game started from the Positions menu was never written to the
database, so a restart had nothing to resume and the game was lost. It is now
stored like any local game, with ``Game.practice`` set so the Games list can
mark it. The board also learns each change of the game's id -- the first move
creating the row, a physical reset leaving it -- so a restart resumes the game
on screen and not some other game left paused.
"""

import pytest
from sqlalchemy import create_engine, inspect, text

from universalchess.db import models
from universalchess.managers.game import game_manager as game_manager_module
from universalchess.managers.game.game_manager import GameManager
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.chess_game import reset_chess_game
from universalchess.tests.physical_pieces import ImmediateTaskWorker
from universalchess.tests.stored_games import (
    PRACTICE_FEN,
    PRACTICE_MOVES,
    REAL_GAME_MOVES,
    store_game,
)
from universalchess.utils.led import LedCallbacks


def _move_count(session, game_db_id) -> int:
    return session.query(models.GameMove).filter_by(gameid=game_db_id).count()


@pytest.mark.parametrize(
    ("practice", "stored"),
    [
        pytest.param(True, True, id="practice"),
        pytest.param(False, False, id="recorded"),
        pytest.param(None, False, id="default"),
    ],
)
def test_the_practice_flag_is_stored_on_the_game(private_db_session, practice, stored):
    """The first move creates the game with the practice flag the caller passed.

    Why: the flag is the only thing separating a practice row from a game the
    player recorded; the Games list marks it and a resume starts it as practice.
    The default case guards every existing caller, which passes nothing and must
    keep producing recorded games.

    How the regression manifests: practice is stored as False (the Games list
    does not mark it and it resumes as a recorded game), or default/recorded is
    stored as True (a real game is marked and resumed as practice).
    """
    game_db_id = store_game(
        private_db_session, start_fen=PRACTICE_FEN, moves=PRACTICE_MOVES, practice=practice
    )

    game = private_db_session.get(models.Game, game_db_id)
    assert bool(game.practice) is stored
    assert game.start_fen == PRACTICE_FEN
    assert game.result is None
    assert _move_count(private_db_session, game_db_id) == 1 + len(
        PRACTICE_MOVES
    )  # start row + the moves


def test_migration_adds_the_practice_column_to_an_existing_database(tmp_path):
    """An upgraded database gains game.practice, idempotently.

    Why: create_all() only creates missing tables, so without a migration entry
    the first practice move on an existing install raises "no such column" and
    the practice game is not saved. The second run guards the existence check.

    How the regression manifests: the column is absent after migration, or the
    second run raises "duplicate column".
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE TABLE game (id INTEGER PRIMARY KEY, created_at DATETIME, "
                "source VARCHAR(255), result VARCHAR(255))"
            )
        )
        conn.commit()

    for _ in range(2):
        models.apply_pending_migrations(engine)
        assert "practice" in [c["name"] for c in inspect(engine).get_columns("game")]


START_OCCUPANCY = bytearray([1] * 16 + [0] * 32 + [1] * 16)


def _noop(*_args, **_kwargs) -> None:
    return None


def _noop_led() -> LedCallbacks:
    return LedCallbacks(
        from_to=_noop,
        array=_noop,
        single=_noop,
        off=_noop,
        from_to_hint=_noop,
        array_hint=_noop,
        array_fast=_noop,
        from_to_fast=_noop,
        single_fast=_noop,
    )


@pytest.fixture
def board_stubbed(mock_controller, monkeypatch):
    """Board calls answered by a mock controller, with the start position on the squares."""
    assert mock_controller is not None
    board = game_manager_module.board
    monkeypatch.setattr(board, "ledsOff", lambda: None)
    monkeypatch.setattr(board, "beep", lambda *_a, **_k: None)
    monkeypatch.setattr(board, "getChessState", lambda: bytearray(START_OCCUPANCY))


@pytest.fixture
def clock_service():
    reset_chess_clock()
    service = ChessClockService()
    yield service
    service.stop()


def _saving_manager(session, clock_service, *, practice=False) -> GameManager:
    """A GameManager that saves its moves to ``session`` as soon as they are played."""
    reset_chess_game()
    manager = GameManager(
        save_to_database=False,
        practice=practice,
        task_worker=ImmediateTaskWorker(),
        clock_service=clock_service,
    )
    manager.set_led_callbacks(_noop_led())
    manager.database_session = session
    return manager


@pytest.mark.usefixtures("board_stubbed")
@pytest.mark.parametrize("practice", [True, False])
def test_the_game_manager_stores_its_game_with_its_practice_flag(
    private_db_session, clock_service, practice
):
    """A move played in a practice GameManager stores a practice game.

    Why: the board builds a practice game's GameManager with the flag; if the
    manager does not forward it to the move it persists, every practice game is
    stored as a recorded game. The move is played
    through submit_web_move, the public path that runs the same post-move save
    as a move on the pieces.

    How the regression manifests: the stored game has practice False for a
    practice manager, or True for a recorded one, or no game is stored.
    """
    manager = _saving_manager(private_db_session, clock_service, practice=practice)
    try:
        assert manager.submit_web_move(REAL_GAME_MOVES[0])
    finally:
        manager.unsubscribe_game()

    games = private_db_session.query(models.Game).all()
    assert len(games) == 1
    assert bool(games[0].practice) is practice
    assert games[0].id == manager.game_db_id


@pytest.mark.usefixtures("board_stubbed")
def test_the_game_manager_reports_its_game_id_once_the_first_move_creates_it(
    private_db_session, clock_service
):
    """on_game_id_changed gets the new game's id when the first move stores it, and only then.

    Why: the board records this id in the session snapshot, which is how a
    restart knows which game was on screen. Without it the snapshot held 0 until
    the game was suspended or ended, and a restart fell back to "the newest game
    in progress" -- which, now that leaving a game pauses it, can be a game the
    player paused and left.

    How the regression manifests: no id is reported (the snapshot keeps 0), the
    reported id is not the stored game's, or the second move reports it again.
    """
    manager = _saving_manager(private_db_session, clock_service)
    changes = []
    manager.on_game_id_changed = changes.append
    try:
        for uci in REAL_GAME_MOVES:
            assert manager.submit_web_move(uci)
    finally:
        manager.unsubscribe_game()

    games = private_db_session.query(models.Game).all()
    assert len(games) == 1
    assert changes == [games[0].id]


@pytest.mark.usefixtures("board_stubbed")
def test_the_game_manager_stores_its_game_with_the_local_source(private_db_session, clock_service):
    """A game played on the board is stored with source "local".

    Why: the web's game list and the WebDAV PGN names ({id}_local_{event}.pgn)
    show this label. It used to be the absolute path of whichever module called
    subscribe_game, found by inspecting the caller's stack frame, so the label
    depended on that file's name and the install path was written to the
    database. A manager that was never subscribed stored an empty source.

    How the regression manifests: the stored source is "" (not subscribed), a
    filesystem path, or another label, which renames the game in the list and
    its PGN file.
    """
    manager = _saving_manager(private_db_session, clock_service)
    try:
        assert manager.submit_web_move(REAL_GAME_MOVES[0])
    finally:
        manager.unsubscribe_game()

    games = private_db_session.query(models.Game).all()
    assert [game.source for game in games] == ["local"]
