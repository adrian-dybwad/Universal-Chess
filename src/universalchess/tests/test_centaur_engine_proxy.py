# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Centaur UCI engine proxy.

The proxy replaces the modified Stockfish Centaur ships: it forwards UCI to any
configured UC engine, enforces a memory-safety floor on Hash, injects
configured options, and reconstructs+records Centaur's games into UC's database.

These tests pin each layer: the pure option/position transforms, the DB recorder
(against an in-memory database), and the end-to-end stream wiring (with fake
Centaur/engine streams) using a transcript shaped like Centaur's real output.
"""

import contextlib
import json
import logging
import sys
import threading
import types

import pytest

pytest.importorskip("chess")
pytest.importorskip("sqlalchemy")

from sqlalchemy import text

from universalchess.db import uri as db_uri
from universalchess.services.centaur_engine_proxy import (
    CentaurStatePublisher,
    GameRecorder,
    PositionTracker,
    ProxyConfig,
    build_config_setoptions,
    load_proxy_config,
    parse_position_command,
    rewrite_setoption_line,
    run_proxy,
)
from universalchess.services.centaur_engine_proxy.config import resolve_engine_command
from universalchess.services.centaur_engine_proxy.failure import (
    ENGINE_FAILED_COMMAND,
    EXIT_STATUS_PARAM,
)
from universalchess.services.centaur_engine_proxy.hook import render_launcher
from universalchess.services.centaur_engine_proxy.options import (
    CENTAUR_FACE_OPTION_LINES,
    CENTAUR_REQUESTED_LIMITS,
    MEMORY_SAFE_HASH_MAX_MB,
    MEMORY_SAFE_LIMITS,
    allows_setoption,
    ensure_info_multipv,
    info_line_has_pv,
    is_uci_engine_output_line,
    memory_limits_for,
    parse_advertised_option_name,
    parse_bestmove,
    synthetic_info_for_move,
)
from universalchess.services.centaur_engine_proxy.proxy import (
    build_publisher,
    build_recorder,
)
from universalchess.services.centaur_engine_proxy.proxy import main as proxy_main
from universalchess.services.centaur_engine_proxy.tracker import START_FEN
from universalchess.services.dgt_stockfish import DGT_STOCKFISH_ENGINE_NAME

# ---------------------------------------------------------------------------
# Option rewriting (memory-safety floor)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line,expected",
    [
        # Hash above the cap is clamped; this is the crash the floor prevents
        # (Centaur asks for 128 MB, which OOMs NNUE Stockfish on the board).
        ("setoption name Hash value 128", f"setoption name Hash value {MEMORY_SAFE_HASH_MAX_MB}"),
        # MultiPV is Centaur's per-level choice and costs depth, not memory, so
        # it passes through unchanged.
        ("setoption name MultiPV value 10", "setoption name MultiPV value 10"),
        # A value already within the cap is preserved (no needless rewrite).
        ("setoption name Hash value 8", "setoption name Hash value 8"),
        # Case-insensitive: Centaur's casing must not let an oversized value pass.
        ("setoption name hash value 256", f"setoption name hash value {MEMORY_SAFE_HASH_MAX_MB}"),
        # Unrelated options pass through untouched.
        ("setoption name Threads value 4", "setoption name Threads value 4"),
        # Non-setoption lines are returned verbatim.
        ("position startpos moves e2e4", "position startpos moves e2e4"),
    ],
)
def test_rewrite_setoption_enforces_memory_floor(line, expected):
    # Guards the memory-safety contract: only Hash is capped, only when over the
    # cap, regardless of casing; everything else, MultiPV included, is untouched.
    assert rewrite_setoption_line(line) == expected


def test_build_config_setoptions_renders_clamps_and_skips_none():
    # Config options become sorted setoption lines: booleans lowercased, Hash
    # clamped to the floor even from config, None skipped. Sorted order makes the
    # injected sequence deterministic.
    options = {"UCI_LimitStrength": True, "UCI_Elo": 1500, "Hash": 999, "Threads": None}
    lines = build_config_setoptions(options)
    assert f"setoption name Hash value {MEMORY_SAFE_HASH_MAX_MB}" in lines
    assert "setoption name UCI_Elo value 1500" in lines
    assert "setoption name UCI_LimitStrength value true" in lines
    assert "setoption name Threads value 1" in lines


def test_build_config_setoptions_injects_syzygy_path(monkeypatch):
    """Centaur's injected options include the shared tablebase folder when on.

    Why: Original Centaur talks to the engine through this proxy, not
    EngineHandle, so play-time merge in the registry would not reach it. How a
    regression manifests: the forwarded setoptions omit SyzygyPath while tables
    are enabled and ready.
    """
    from universalchess.services import syzygy as syzygy_service

    monkeypatch.setattr(syzygy_service, "is_enabled", lambda: True)
    monkeypatch.setattr(syzygy_service, "is_ready", lambda _directory=None: True)
    monkeypatch.setattr(syzygy_service, "table_dir", lambda: "/opt/universalchess/syzygy")
    lines = build_config_setoptions({"Threads": 1})
    assert "setoption name SyzygyPath value /opt/universalchess/syzygy" in lines
    assert "setoption name Threads value 1" in lines


# ---------------------------------------------------------------------------
# Position parsing + game reconstruction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line,expected",
    [
        ("position startpos moves e2e4 e7e5", (None, ["e2e4", "e7e5"])),
        ("position startpos", (None, [])),
        (
            "position fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 moves e2e4",
            ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", ["e2e4"]),
        ),
        ("isready", None),
        # Malformed fen (fewer than 6 fields) is rejected, not mis-parsed.
        ("position fen rnbqkbnr w KQkq - 0", None),
    ],
)
def test_parse_position_command(line, expected):
    # The recorder depends on exact (start_fen, moves) parsing; a wrong split
    # would record the wrong game. None for non/!malformed-position lines.
    assert parse_position_command(line) == expected


def test_tracker_records_incremental_moves_with_fens():
    """A growing move list yields only the newly appended moves each time.

    Centaur resends the full move list every turn; the tracker must emit only the
    delta (with the FEN after each new move) so the recorder does not duplicate
    earlier moves. If it emitted the whole list each time, move rows would
    multiply.
    """
    tracker = PositionTracker()

    first = tracker.update(None, ["e2e4"])
    assert first.is_new_game is True
    assert first.start_fen == START_FEN
    assert [m for m, _ in first.moves_added] == ["e2e4"]
    assert first.total_moves == 1

    second = tracker.update(None, ["e2e4", "e7e5"])
    assert second.is_new_game is False
    assert [m for m, _ in second.moves_added] == ["e7e5"]
    assert second.total_moves == 2
    # The FEN after 1...e5 must reflect black having moved.
    assert " w " in second.moves_added[0][1]  # white to move after black's reply


def test_tracker_rebranches_when_startpos_list_diverges_without_new_game():
    """A divergent startpos list without ucinewgame is a rebranch, not a new game.

    Why this test exists: after e4 e5 Nf3, a ``position startpos moves d2d4``
    shares the start position, so it is the same game rewound to the opening and
    replayed down a different line -- the tracker truncates the old moves and
    appends the new one. Only ucinewgame (mark_new_game) starts a fresh game; a
    bare divergent list must not, or every rewind-and-rethink would fragment the
    record. Origin-off-the-mainline divergence is covered separately below.

    How a regression manifests: is_new_game flips True (fragmenting the game) or
    the old moves are not removed (illegal e4 e5 Nf3 d4 record).
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4", "e7e5", "g1f3"])
    again = tracker.update(None, ["d2d4"])
    assert again.is_new_game is False
    assert again.moves_removed == 3
    assert [m for m, _ in again.moves_added] == ["d2d4"]
    assert again.total_moves == 1
    assert [m.uci() for m in tracker.board.move_stack] == ["d2d4"]


def test_tracker_starts_new_game_when_origin_off_mainline():
    """A command whose origin is not on the current mainline starts a new game.

    Why this test exists: the safety net for a position the tracker has never
    seen (e.g. Centaur jumps to an unrelated setup). With no shared position to
    rejoin, reconciling would be meaningless, so a fresh game is the only correct
    response. Uses a custom FEN that does not occur in the e4 e5 mainline.

    How a regression manifests: is_new_game stays False and the unrelated moves
    are grafted onto the previous game's record.
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4", "e7e5"])
    # A position unreachable in the e4/e5 line (different pawn structure).
    unrelated = "rnbqkbnr/pppp1ppp/8/4p3/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1"
    fresh = tracker.update(unrelated, [])
    assert fresh.is_new_game is True
    assert fresh.total_moves == 0
    assert tracker.board.fen() == unrelated


def test_tracker_treats_rolling_fen_delta_as_one_continuous_game():
    """Centaur's rolling ``fen <board> moves <delta>`` extends the game.

    Why this test exists: the first captured stream was ``position startpos moves
    e2e4`` then ``position fen <board-after-e4> moves d7d5``. The second command
    restates a prior board as a FEN and appends the new move. The bug was that a
    changed start_fen looked like a new game, fragmenting the record and
    reverting the web view. This pins continuation: one game, both moves.

    How a regression manifests: ``is_new_game`` flips back to True and
    ``total_moves`` drops to 1 (only the delta).
    """
    tracker = PositionTracker()
    tracker.update(None, [])  # position startpos (game init, no moves)
    tracker.update(None, ["e2e4"])  # position startpos moves e2e4

    fen_after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    rolling = tracker.update(fen_after_e4, ["d7d5"])  # fen <after e4> moves d7d5

    assert rolling.is_new_game is False
    assert [m for m, _ in rolling.moves_added] == ["d7d5"]
    assert rolling.total_moves == 2
    # The cumulative board carries both moves, so PGN/FEN are whole (not just d5).
    assert tracker.board.move_stack[0].uci() == "e2e4"
    assert tracker.board.move_stack[1].uci() == "d7d5"
    assert tracker.board.fen().startswith("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w ")


def test_tracker_extends_when_fixed_origin_move_list_grows():
    """A fixed-origin command whose tail grows past the tip extends the game.

    Why this test exists: this is the exact move-3 reset captured on hardware.
    Centaur kept the origin FEN fixed at ``after e4 c5`` and grew the tail:
    ``moves c2c4`` (tip becomes e4 c5 c4), then ``moves c2c4 b8c6``. The current
    tip (after c4) lies one move into the second command's path, so only b8c6 is
    new. The bug treated the second command as a new game (origin != tip and not
    a startpos extension), collapsing the move list to [c2c4, b8c6] from a
    mid-game FEN -- exactly the "third move resets the live board" report.

    How a regression manifests: the final update is is_new_game=True with
    total_moves=2 instead of a single appended b8c6 reaching total_moves=4.
    """
    tracker = PositionTracker()
    tracker.update(None, [])
    tracker.update(None, ["e2e4"])
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    tracker.update(after_e4, ["c7c5"])  # tip: e4 c5
    after_e4_c5 = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    tracker.update(after_e4_c5, ["c2c4"])  # tip: e4 c5 c4 (total 3)

    grown = tracker.update(after_e4_c5, ["c2c4", "b8c6"])  # fixed origin, longer tail

    assert grown.is_new_game is False
    assert [m for m, _ in grown.moves_added] == ["b8c6"]
    assert grown.total_moves == 4
    assert [m.uci() for m in tracker.board.move_stack] == ["e2e4", "c7c5", "c2c4", "b8c6"]


def test_tracker_truncates_line_on_takeback():
    """A command restating a position behind the tip is a takeback: shorten it.

    Why this test exists: this is the exact two-takeback stream captured on
    hardware. The line reached e4 e6 c4 d5 (total 4); Centaur then sent
    ``fen <after e4 e6> moves c2c4`` (d5 taken back -> total 3) and ``fen <after
    e4> moves e7e6`` (c4 taken back -> total 2). The physical board went back but
    the web stayed at d5, because the tracker ignored behind-restatements. This
    pins that each takeback removes the trailing move(s) and the board regresses.

    How a regression manifests: moves_removed stays 0 and total_moves stays 4
    (web frozen ahead of the board), or is_new_game flips True (reset).
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4"])
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    tracker.update(after_e4, ["e7e6"])
    after_e4_e6 = "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    tracker.update(after_e4_e6, ["c2c4"])
    after_e4_e6_c4 = "rnbqkbnr/pppp1ppp/4p3/8/2P1P3/8/PP1P1PPP/RNBQKBNR b KQkq - 0 2"
    tracker.update(after_e4_e6_c4, ["d7d5"])  # tip: e4 e6 c4 d5 (total 4)

    takeback_d5 = tracker.update(after_e4_e6, ["c2c4"])  # d5 taken back
    assert takeback_d5.is_new_game is False
    assert takeback_d5.moves_added == []
    assert takeback_d5.moves_removed == 1
    assert takeback_d5.total_moves == 3
    assert [m.uci() for m in tracker.board.move_stack] == ["e2e4", "e7e6", "c2c4"]

    takeback_c4 = tracker.update(after_e4, ["e7e6"])  # c4 taken back
    assert takeback_c4.is_new_game is False
    assert takeback_c4.moves_added == []
    assert takeback_c4.moves_removed == 1
    assert takeback_c4.total_moves == 2
    assert [m.uci() for m in tracker.board.move_stack] == ["e2e4", "e7e6"]


def test_tracker_takeback_then_new_continuation_truncates_and_appends():
    """A takeback that continues down a different line truncates then appends.

    Why this test exists: after taking a move back the player usually plays a
    *different* move. One command then both removes the old tail and adds the new
    move (``fen <after e4 e6> moves d2d4`` when the line was e4 e6 c4). The single
    update must report both the removal and the addition so the record matches.

    How a regression manifests: the new move is appended without removing the
    taken-back one, leaving an illegal e4 e6 c4 d4 sequence in the record.
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4"])
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    tracker.update(after_e4, ["e7e6"])
    after_e4_e6 = "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    tracker.update(after_e4_e6, ["c2c4"])  # tip: e4 e6 c4 (total 3)

    diverge = tracker.update(after_e4_e6, ["d2d4"])  # take back c4, play d4

    assert diverge.is_new_game is False
    assert diverge.moves_removed == 1
    assert [m for m, _ in diverge.moves_added] == ["d2d4"]
    assert diverge.total_moves == 3
    assert [m.uci() for m in tracker.board.move_stack] == ["e2e4", "e7e6", "d2d4"]


def test_tracker_mark_new_game_forces_fresh_game_not_takeback():
    """ucinewgame starts a fresh game even when the position rewinds to start.

    Why this test exists: a bare ``position startpos`` is ambiguous -- it could be
    a new game or a full takeback to the opening of the current one. ``ucinewgame``
    disambiguates: mark_new_game() must force is_new_game on the next position so
    a genuine new game opens a new record instead of truncating the old one.

    How a regression manifests: is_new_game stays False after ucinewgame, so the
    new game's moves accrue onto (or truncate) the previous game's record.
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4", "e7e5"])  # a game is in progress

    tracker.mark_new_game()
    fresh = tracker.update(None, [])  # position startpos for the new game

    assert fresh.is_new_game is True
    assert fresh.total_moves == 0
    assert tracker.board.fen() == START_FEN


def test_tracker_ignores_requery_of_current_position():
    """Re-sending the current position (eval re-query) adds no moves.

    Why this test exists: Centaur may restate the same position to ask for an
    eval again. That must not duplicate move rows or emit a spurious delta. Uses
    the rolling form resolving to the position we are already at.

    How a regression manifests: moves_added is non-empty (duplicate move row) or
    is_new_game flips True, corrupting the record.
    """
    tracker = PositionTracker()
    tracker.update(None, ["e2e4", "e7e5"])  # after 1.e4 e5
    fen_after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"

    requery = tracker.update(fen_after_e4, ["e7e5"])  # resolves to the same board

    assert requery.is_new_game is False
    assert requery.moves_added == []
    assert requery.total_moves == 2


def test_recorder_keeps_rolling_fen_delta_in_one_game(db):
    """The recorder appends rolling-form moves to one game, not a game per move.

    Why this test exists: the reported DB symptom was ``game N=[e4]``,
    ``game N+1=[d5]`` -- one game per move -- because the rolling fen+delta form
    was misread as a new game each time. This asserts a single game accrues the
    initial row plus both moves.

    How a regression manifests: two Game rows appear (one per move) instead of
    one game with ['', 'e2e4', 'd7d5'].
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)

    recorder.apply(tracker.update(None, []))  # position startpos -> opens game
    recorder.apply(tracker.update(None, ["e2e4"]))  # startpos moves e2e4
    fen_after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    recorder.apply(tracker.update(fen_after_e4, ["d7d5"]))  # rolling fen+delta

    games = session.query(models.Game).all()
    assert len(games) == 1
    moves = session.query(models.GameMove).order_by(models.GameMove.id).all()
    assert [m.move for m in moves] == ["", "e2e4", "d7d5"]


def test_tracker_sets_result_on_checkmate():
    """Reaching checkmate populates result/termination from the replayed board.

    The engine never tells the proxy the result, so the proxy derives it from the
    reconstructed position. Fool's mate (1.f3 e5 2.g4 Qh4#) ends 0-1 by
    checkmate. If outcome detection regressed, result would stay None and the
    recorded game would have no result.
    """
    tracker = PositionTracker()
    update = tracker.update(None, ["f2f3", "e7e5", "g2g4", "d8h4"])
    assert update.result == "0-1"
    assert update.termination == "checkmate"


# ---------------------------------------------------------------------------
# Recorder (in-memory database)
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    """In-memory database with the UC schema, plus a session and the models.

    Binds a fresh in-memory engine so the recorder writes are isolated and
    assertable.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from universalchess.db import models

    # StaticPool + check_same_thread=False so a single in-memory database is
    # shared across threads (the default per-thread pool would hand each thread
    # its own empty DB). This mirrors the proxy's recorder, whose game state is
    # mutated from the position (main) thread and the terminal-bestmove (pump)
    # thread, serialized by run_proxy's lock -- never truly concurrent.
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    models.Base.metadata.create_all(engine)
    session = Session(bind=engine)
    yield session, models
    session.close()


def test_recorder_writes_game_initial_position_and_moves(db):
    """A new-game update creates a game with an initial-position row, then moves.

    Asserts the full recorded shape (source, an empty-move start row, one row per
    move with the resulting FEN, in order) -- the same shape UC records for its
    own games, so Centaur games show up identically. A presence-only check would
    miss a missing initial row or a wrong/duplicated move.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)

    recorder.apply(tracker.update(None, ["e2e4"]))
    recorder.apply(tracker.update(None, ["e2e4", "e7e5"]))

    games = session.query(models.Game).all()
    assert len(games) == 1
    assert games[0].source == "centaur"

    moves = session.query(models.GameMove).order_by(models.GameMove.id).all()
    assert [m.move for m in moves] == ["", "e2e4", "e7e5"]
    assert moves[0].fen == START_FEN
    # Each move row carries the FEN *after* that move (white to move after black).
    assert " b " in moves[1].fen  # black to move after 1.e4
    assert " w " in moves[2].fen  # white to move after 1...e5


def test_recorder_stamps_result_once_and_starts_second_game(db):
    """A checkmate stamps the game result, and ucinewgame opens a second game.

    Guards two things at once: the result is written to the right game, and a new
    game (signaled by mark_new_game, i.e. Centaur's ucinewgame) gets its own row
    rather than rebranching the previous one. If new-game handling regressed, both
    games' moves would collapse into one record.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)

    recorder.apply(tracker.update(None, ["f2f3", "e7e5", "g2g4", "d8h4"]))
    first_games = session.query(models.Game).all()
    assert len(first_games) == 1
    assert first_games[0].result == "0-1"

    tracker.mark_new_game()
    recorder.apply(tracker.update(None, ["d2d4"]))
    games = session.query(models.Game).order_by(models.Game.id).all()
    assert len(games) == 2
    # Second game has its own move rows (initial + the one move).
    second_moves = session.query(models.GameMove).filter_by(gameid=games[1].id).all()
    assert [m.move for m in second_moves] == ["", "d2d4"]


def test_recorder_deletes_trailing_rows_on_takeback(db):
    """A takeback update deletes the trailing move rows it removed.

    Why this test exists: the recorded game must match what is actually on the
    board after a takeback (the captured two-takeback stream). After e4 e6 c4 d5,
    taking back d5 then c4 must leave the game as ['', e4, e6], not keep the
    taken-back rows. The initial empty-move row must always survive.

    How a regression manifests: the d5/c4 rows linger (record longer than the
    board) or the initial start-FEN row is deleted by an over-broad delete.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)

    recorder.apply(tracker.update(None, ["e2e4"]))
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    recorder.apply(tracker.update(after_e4, ["e7e6"]))
    after_e4_e6 = "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    recorder.apply(tracker.update(after_e4_e6, ["c2c4"]))
    after_e4_e6_c4 = "rnbqkbnr/pppp1ppp/4p3/8/2P1P3/8/PP1P1PPP/RNBQKBNR b KQkq - 0 2"
    recorder.apply(tracker.update(after_e4_e6_c4, ["d7d5"]))  # ['', e4, e6, c4, d5]

    recorder.apply(tracker.update(after_e4_e6, ["c2c4"]))  # take back d5
    recorder.apply(tracker.update(after_e4, ["e7e6"]))  # take back c4

    games = session.query(models.Game).all()
    assert len(games) == 1
    moves = session.query(models.GameMove).order_by(models.GameMove.id).all()
    assert [m.move for m in moves] == ["", "e2e4", "e7e6"]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def test_load_proxy_config_parses_engine_and_options():
    # The card persists engine + JSON options; the proxy must read them back.
    store = {
        ("centaur_engine", "engine"): "maia",
        ("centaur_engine", "options"): json.dumps({"UCI_Elo": 1200}),
    }
    cfg = load_proxy_config(lambda s, k, d: store.get((s, k), d))
    assert cfg == ProxyConfig(engine_name="maia", options={"UCI_Elo": 1200})


def test_load_proxy_config_tolerates_bad_options_json():
    # A corrupt options value must not break launch; it yields no options so the
    # engine runs at defaults (still under the memory floor).
    cfg = load_proxy_config(lambda _s, k, d: "not json" if k == "options" else d)
    assert cfg.engine_name == "stockfish"
    assert cfg.options == {}


# ---------------------------------------------------------------------------
# End-to-end stream wiring
# ---------------------------------------------------------------------------


class _Capture:
    """Writable stream that records lines and tolerates close() (unlike a closed
    StringIO, whose getvalue() would raise after run_proxy closes engine stdin)."""

    def __init__(self):
        self.lines = []

    def write(self, s):
        self.lines.append(s)

    def flush(self):
        pass

    def close(self):
        pass

    def text(self):
        return "".join(self.lines)


def test_run_proxy_forwards_rewrites_injects_and_records(db):
    """Full pass: Centaur's stream is forwarded with the floor + injected options,
    the engine's replies reach Centaur, and the game is recorded.

    This is the spike in test form -- it exercises the same path Centaur drives:
    uci/isready handshake, an oversized Hash setoption, a position, then go. It
    asserts (1) the engine receives the clamped Hash and the injected option
    placed immediately before go, (2) Centaur receives the engine's bestmove, and
    (3) the move is recorded. A regression in any of the three shows here.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)

    centaur_in = [
        "uci\n",
        "setoption name Hash value 128\n",
        "isready\n",
        "position startpos moves e2e4\n",
        "go movetime 100\n",
    ]
    engine_out = ["uciok\n", "readyok\n", "bestmove e7e5\n"]
    engine_in = _Capture()
    centaur_out = _Capture()

    run_proxy(
        centaur_in,
        centaur_out,
        engine_in,
        engine_out,
        tracker=tracker,
        recorder=recorder,
        inject_options=["setoption name UCI_Elo value 1500"],
    )

    forwarded = engine_in.text()
    # Hash clamped to the floor on the way to the engine.
    assert f"setoption name Hash value {MEMORY_SAFE_HASH_MAX_MB}" in forwarded
    assert "setoption name Hash value 128" not in forwarded
    # Injected option appears immediately before the first go.
    assert "setoption name UCI_Elo value 1500\ngo movetime 100\n" in forwarded
    # Position forwarded verbatim.
    assert "position startpos moves e2e4\n" in forwarded

    # Engine replies are pumped back to Centaur.
    assert "bestmove e7e5" in centaur_out.text()
    assert "uciok" in centaur_out.text()

    # The move was recorded.
    moves = session.query(models.GameMove).order_by(models.GameMove.id).all()
    assert [m.move for m in moves] == ["", "e2e4"]


@pytest.mark.parametrize(
    "line,expected",
    [
        ("id name ct800", True),
        ("option name Hash type spin default 16", True),
        ("uciok", True),
        ("info depth 1 score cp 12", True),
        ("bestmove e7e5", True),
        ("Starting engine...", False),
        ("No such option: MultiPV", False),
        ("optionally logging", False),
        ("", False),
    ],
)
def test_is_uci_engine_output_line(line, expected):
    """Only UCI tokens may be forwarded to Centaur.

    Why this test exists: non-Stockfish engines print banners and "No such
    option" on stdout; Centaur was written against Stockfish and dies on those
    lines. How the regression manifests: a banner is classified True (forwarded)
    or a real ``info``/``uciok`` is classified False (Centaur never handshakes).
    """
    assert is_uci_engine_output_line(line) is expected


def test_parse_advertised_option_name_handles_spaces():
    """UCI option names may contain spaces; the name stops at `` type ``.

    Why this test exists: ``Skill Level`` must be recorded as that name, not
    ``Skill``. How the regression manifests: the parsed name is truncated or
    a non-option line returns a string instead of None.
    """
    assert (
        parse_advertised_option_name("option name Skill Level type spin default 20")
        == "Skill Level"
    )
    assert parse_advertised_option_name("uciok") is None


def test_allows_setoption_drops_unknown_names_once_engine_advertised():
    """Centaur's Stockfish setoptions must not reach an engine that lacks them.

    Why this test exists: Original Centaur always sends Hash/MultiPV/Skill;
    engines that do not implement those options have been observed to exit,
    taking the session down. An empty advertised set must still forward (the
    handshake was not observed -- existing stream tests send only uciok).
    How the regression manifests: MultiPV is allowed for an engine that only
    advertised Hash, or Hash is dropped when nothing was advertised.
    """
    advertised = {"hash"}
    assert allows_setoption(advertised, "setoption name Hash value 16") is True
    assert allows_setoption(advertised, "setoption name MultiPV value 1") is False
    assert allows_setoption(set(), "setoption name MultiPV value 1") is True


def test_run_proxy_drops_unknown_setoptions_and_engine_banners():
    """A non-Stockfish engine must not see Stockfish-only setoptions or banners.

    Why this test exists: this is the Original Centaur "any engine other than
    Stockfish crashes" failure. The engine advertises only Hash; Centaur still
    sends MultiPV. The banner must not reach Centaur; MultiPV must not reach
    the engine; Hash still must (clamped). How the regression manifests: MultiPV
    appears in engine_in, or the banner appears in centaur_out.
    """
    centaur_in = [
        "uci\n",
        "setoption name Hash value 128\n",
        "setoption name MultiPV value 10\n",
        "isready\n",
        "go movetime 100\n",
    ]
    engine_out = [
        "Starting up...\n",
        "id name ct800\n",
        "option name Hash type spin default 16 min 1 max 128\n",
        "uciok\n",
        "readyok\n",
        "bestmove e7e5\n",
    ]
    engine_in = _Capture()
    centaur_out = _Capture()

    run_proxy(
        centaur_in,
        centaur_out,
        engine_in,
        engine_out,
        inject_options=["setoption name UCI_Elo value 1500"],
    )

    forwarded = engine_in.text()
    assert f"setoption name Hash value {MEMORY_SAFE_HASH_MAX_MB}" in forwarded
    assert "MultiPV" not in forwarded
    assert "UCI_Elo" not in forwarded

    to_centaur = centaur_out.text()
    assert "Starting up" not in to_centaur
    assert "id name ct800" in to_centaur
    assert "uciok" in to_centaur
    assert "bestmove e7e5" in to_centaur
    # Centaur sees the Stockfish-shaped option list, not the engine's Hash line
    # as the only advertisement -- Skill Level is required for its setoption.
    for face_line in CENTAUR_FACE_OPTION_LINES:
        assert face_line in to_centaur


def test_ensure_info_multipv_inserts_only_when_pv_is_missing_the_index():
    """PV info without ``multipv`` must gain ``multipv 1``; other info is untouched.

    Why this test exists: Centaur's magic_choose reads python-chess's MultiPV
    map. Stockfish always emits ``multipv``; CT800 often does not, and a PV
    stored under no index is treated as no candidate so the computer never
    moves. How the regression manifests: a PV line is returned unchanged, or
    ``info string`` / a currmove line is rewritten.
    """
    pv = "info depth 8 score cp 25 nodes 100 pv e2e4 e7e5"
    assert ensure_info_multipv(pv) == ("info depth 8 score cp 25 nodes 100 multipv 1 pv e2e4 e7e5")
    already = "info depth 8 multipv 2 score cp 10 pv d2d4"
    assert ensure_info_multipv(already) == already
    assert ensure_info_multipv("info string hashing") == "info string hashing"
    assert ensure_info_multipv("info currmove e2e4") == "info currmove e2e4"
    assert info_line_has_pv(pv) is True
    assert info_line_has_pv("info currmove e2e4") is False
    assert parse_bestmove("bestmove e7e5 ponder e2e4") == "e7e5"
    assert parse_bestmove("bestmove (none)") is None
    assert "multipv 1 pv e7e5" in synthetic_info_for_move("e7e5")


def test_run_proxy_presents_stockfish_options_and_not_foreign_ones():
    """Centaur must see Hash/MultiPV/Skill Level, never the real engine's extras.

    Why this test exists: Original Centaur's python-chess 0.x ``Engine.uci()``
    parses option advertisements. CT800 advertises ``type combo`` / ``type
    string`` / bracketed names; that handshake does not start a search, so the
    computer never moves. The proxy swallows those lines and injects a
    Stockfish-shaped list before ``uciok``. How the regression manifests: a
    combo option reaches Centaur, or Skill Level is missing so setoption fails.
    """
    centaur_in = ["uci\n", "isready\n"]
    engine_out = [
        "id name CT800 V1.40 32 bit\n",
        "option name Hash type spin default 8 min 1 max 1024\n",
        "option name Show Current Move type combo default Every Second var Every Second var Continuously\n",
        "option name UCI_EngineAbout type string default The CT800 is free software\n",
        "option name Clear Hash type button\n",
        "uciok\n",
        "readyok\n",
    ]
    centaur_out = _Capture()
    run_proxy(centaur_in, centaur_out, _Capture(), engine_out)

    to_centaur = centaur_out.text()
    assert "Show Current Move" not in to_centaur
    assert "UCI_EngineAbout" not in to_centaur
    assert "Clear Hash" not in to_centaur
    for face_line in CENTAUR_FACE_OPTION_LINES:
        assert face_line in to_centaur
    # Face options must appear before uciok so python-chess records them during
    # the handshake, not as late advertisements.
    skill_at = to_centaur.find("option name Skill Level")
    uciok_at = to_centaur.find("uciok")
    assert skill_at != -1 and uciok_at != -1 and skill_at < uciok_at
    assert "id name CT800 V1.40 32 bit" in to_centaur


def test_run_proxy_synthesizes_multipv_info_for_bare_bestmove():
    """A bestmove with no preceding PV info must be preceded by a dummy MultiPV info.

    Why this test exists: Drawfish/Worstfish print only ``bestmove``. Centaur
    still runs magic_choose over the info map and will not play if that map is
    empty. How the regression manifests: centaur_out has bestmove with no
    ``multipv 1 pv`` line in front of it.
    """
    centaur_in = ["position startpos moves e2e4\n", "go movetime 100\n"]
    engine_out = ["uciok\n", "bestmove e7e5\n"]
    centaur_out = _Capture()
    run_proxy(centaur_in, centaur_out, _Capture(), engine_out)

    to_centaur = centaur_out.text()
    info = synthetic_info_for_move("e7e5")
    assert info in to_centaur
    assert to_centaur.index(info) < to_centaur.index("bestmove e7e5")


def test_run_proxy_does_not_synthesize_info_when_engine_already_sent_a_pv():
    """An engine that already emitted a PV info line must not get a dummy one.

    Why this test exists: synthesizing on top of a real PV would duplicate
    candidates and could make magic_choose pick the dummy 0-cp line. How the
    regression manifests: the dummy ``score cp 0 multipv 1 pv e7e5`` appears
    even though the engine sent a real PV.
    """
    centaur_in = ["go movetime 100\n"]
    engine_out = [
        "uciok\n",
        "info depth 4 score cp 30 pv e7e5\n",
        "bestmove e7e5\n",
    ]
    centaur_out = _Capture()
    run_proxy(centaur_in, centaur_out, _Capture(), engine_out)

    to_centaur = centaur_out.text()
    assert "multipv 1 pv e7e5" in to_centaur  # inserted on the real info line
    assert synthetic_info_for_move("e7e5") not in to_centaur
    assert "score cp 30" in to_centaur


# ---------------------------------------------------------------------------
# Per-engine memory limits (Original DGT Stockfish honours Centaur's request)
# ---------------------------------------------------------------------------

# What Centaur sends, captured on a board: Hash 128 when it starts the engine,
# and a MultiPV for each level -- 10 at Friendly and Challenging, 3 at Expert --
# sent again whenever the level changes.
CENTAUR_HASH_REQUEST = "setoption name Hash value 128"
CENTAUR_MULTIPV_REQUEST = "setoption name MultiPV value 10"
CENTAUR_EXPERT_MULTIPV_REQUEST = "setoption name MultiPV value 3"

# Engines that keep the memory floor. Stockfish is the NNUE build the floor was
# set for; ct800 and drawfish stand for a foreign engine and a derived one.
FLOORED_ENGINES = ["stockfish", "ct800", "drawfish"]


@pytest.mark.parametrize(
    ("engine_name", "expected"),
    [(DGT_STOCKFISH_ENGINE_NAME, CENTAUR_REQUESTED_LIMITS)]
    + [(name, MEMORY_SAFE_LIMITS) for name in FLOORED_ENGINES],
)
def test_only_the_original_dgt_engine_is_exempt_from_the_memory_floor(engine_name, expected):
    """The 2018 DGT Stockfish gets the Hash Centaur asks for; every other engine is floored.

    Why this test exists: the floor exists because modern NNUE Stockfish grows
    past the board's memory at Centaur's Hash 128. The DGT build is the engine
    the original software shipped with Hash 128, and it fits.

    How a regression manifests: the DGT engine's Hash arrives clamped, or
    another engine is unfloored (it can run the board out of memory).
    """
    assert memory_limits_for(engine_name) == expected


def test_run_proxy_forwards_centaurs_hash_and_multipv_unchanged_when_unfloored():
    """Under the DGT engine's limits, Centaur's Hash and MultiPV reach it as sent.

    Why this test exists: the limits only matter if the forwarding path applies
    them.

    How a regression manifests: either line arrives clamped.
    """
    centaur_in = [
        "uci\n",
        f"{CENTAUR_HASH_REQUEST}\n",
        f"{CENTAUR_MULTIPV_REQUEST}\n",
        "isready\n",
    ]
    engine_in = _Capture()

    run_proxy(
        centaur_in,
        _Capture(),
        engine_in,
        ["uciok\n", "readyok\n"],
        memory_limits=CENTAUR_REQUESTED_LIMITS,
    )

    forwarded = engine_in.text()
    assert f"{CENTAUR_HASH_REQUEST}\n" in forwarded
    assert f"{CENTAUR_MULTIPV_REQUEST}\n" in forwarded


def test_build_config_setoptions_leaves_configured_hash_unclamped_when_unfloored():
    """A profile's own Hash is not clamped for the DGT engine either.

    Why this test exists: the injected profile options go out after Centaur's
    setoptions, so a clamped profile value would override the unclamped one
    Centaur sent and bring the floor back by another route.

    How a regression manifests: the rendered Hash line carries the floor value.
    """
    lines = build_config_setoptions({"Hash": 128}, CENTAUR_REQUESTED_LIMITS)

    assert CENTAUR_HASH_REQUEST in lines


def _multipv_lines(lines) -> list:
    return [line for line in lines if line.lower().startswith("setoption name multipv")]


@pytest.mark.parametrize("engine_name", [DGT_STOCKFISH_ENGINE_NAME, *FLOORED_ENGINES])
def test_run_proxy_passes_centaurs_multipv_for_each_level_to_every_engine(engine_name):
    """Every MultiPV Centaur sends reaches the engine unchanged, in order.

    Why this test exists: Centaur picks MultiPV per level (10 at Friendly and
    Challenging, 3 at Expert) and resends it on each level change. Its hint
    shows the top lines and its Friendly and Challenging levels choose the
    computer's move among them, so the engine must search what Centaur asked
    for. MultiPV costs depth, not memory (peak RSS measured the same at 1 and 3
    on a Pi Zero 2 W), so no engine has it clamped. A profile MultiPV injected
    at the first ``go`` would replace Centaur's choice for the whole session.

    How a regression manifests: the engine sees a clamped value (1 or 3 where
    Centaur sent 10), the profile's MultiPV, or Expert's 3 is missing.
    """
    limits = memory_limits_for(engine_name)
    engine_in = _Capture()

    run_proxy(
        [
            "uci\n",
            f"{CENTAUR_MULTIPV_REQUEST}\n",
            "isready\n",
            "position startpos\n",
            "go movetime 2000\n",
            f"{CENTAUR_EXPERT_MULTIPV_REQUEST}\n",
            "isready\n",
        ],
        _Capture(),
        engine_in,
        ["uciok\n", "readyok\n", "readyok\n"],
        inject_options=build_config_setoptions({"MultiPV": 1}, limits),
        memory_limits=limits,
    )

    assert _multipv_lines(engine_in.text().splitlines()) == [
        CENTAUR_MULTIPV_REQUEST,
        CENTAUR_EXPERT_MULTIPV_REQUEST,
    ]


@pytest.mark.parametrize("limits", [MEMORY_SAFE_LIMITS, CENTAUR_REQUESTED_LIMITS])
def test_build_config_setoptions_never_sends_a_configured_multipv(limits):
    """A MultiPV in the profile options is left out of the injected setoptions.

    Why this test exists: Centaur sets MultiPV for each level itself; the
    injected options go out after Centaur's own setoptions and would replace
    that choice. Other configured options are still sent.

    How a regression manifests: a MultiPV line appears in the output, or the
    other configured option is dropped with it.
    """
    lines = build_config_setoptions({"MultiPV": 5, "Threads": 2}, limits)

    assert _multipv_lines(lines) == []
    assert "setoption name Threads value 2" in lines


class _FakeEngineProcess:
    """Stands in for the engine subprocess ``main`` starts."""

    def __init__(self, *_args, **_kwargs) -> None:
        self.stdin = _Capture()
        self.stdout = iter(())
        self.stderr = iter(())
        self.returncode = 0

    def wait(self, timeout=None) -> int:  # noqa: ARG002 - Popen.wait's keyword, which the proxy passes
        return self.returncode


@pytest.mark.parametrize(
    ("engine_name", "expected_limits", "expected_hash_line"),
    [
        (DGT_STOCKFISH_ENGINE_NAME, CENTAUR_REQUESTED_LIMITS, CENTAUR_HASH_REQUEST),
        ("stockfish", MEMORY_SAFE_LIMITS, f"setoption name Hash value {MEMORY_SAFE_HASH_MAX_MB}"),
    ],
)
@pytest.mark.usefixtures("restored_root_logging")
def test_proxy_main_applies_the_configured_engines_memory_limits(
    monkeypatch, engine_name, expected_limits, expected_hash_line
):
    """``main`` picks the limits from the configured engine, for both input routes.

    Why this test exists: the limits are chosen per launch from the Original
    Centaur card's engine. If ``main`` passed the default to either Centaur's
    stream or the injected profile options, the DGT engine would still be
    floored on the board while every unit above passed.

    How a regression manifests: the limits handed to ``run_proxy`` or the
    injected Hash line do not match the configured engine.
    """
    proxy_module = "universalchess.services.centaur_engine_proxy.proxy"
    monkeypatch.setattr(
        "universalchess.services.centaur_engine_proxy.config.load_proxy_config",
        lambda _read: ProxyConfig(engine_name=engine_name, options={"Hash": 128}),
    )
    monkeypatch.setattr("universalchess.paths.get_engine_path", lambda _name: "/fake/engine")
    monkeypatch.setattr("subprocess.Popen", _FakeEngineProcess)
    monkeypatch.setattr(f"{proxy_module}.build_recorder", lambda: None)
    monkeypatch.setattr(f"{proxy_module}.build_publisher", lambda: None)
    runs = []
    monkeypatch.setattr(f"{proxy_module}.run_proxy", lambda *_args, **kwargs: runs.append(kwargs))

    assert proxy_main() == 0

    assert len(runs) == 1
    assert runs[0]["memory_limits"] == expected_limits
    assert expected_hash_line in runs[0]["inject_options"]


# What a shell reports for a program the loader could not start, as the DGT
# engine did without libstdc++.
ENGINE_COULD_NOT_START_STATUS = 127


class _BrokenPipe(_Capture):
    """Engine stdin after the engine has exited: every write raises."""

    def write(self, _s):
        raise BrokenPipeError(32, "Broken pipe")


class _EngineThatExited(_FakeEngineProcess):
    """An engine process that died at startup."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.stdin = _BrokenPipe()
        self.returncode = ENGINE_COULD_NOT_START_STATUS


# A crashed engine: the status a process killed by SIGSEGV reports.
ENGINE_CRASHED_STATUS = -11
# Upper bound on how long a fake stream waits for the event that ends it, so a
# regression fails the test instead of hanging the suite.
FAKE_STREAM_TIMEOUT_SECONDS = 5


def _silent_until(event: threading.Event):
    """Engine or Centaur stream that stays open, saying nothing, until ``event`` is set."""
    event.wait(timeout=FAKE_STREAM_TIMEOUT_SECONDS)
    yield from ()


class _EngineThatCrashed(_FakeEngineProcess):
    """An engine that died mid-search: its output ends, but writes still succeed."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.returncode = ENGINE_CRASHED_STATUS


class _StdinThatEnds(_Capture):
    """Engine stdin that sets ``ended`` when sent ``quit`` or closed."""

    def __init__(self, ended: threading.Event) -> None:
        super().__init__()
        self._ended = ended

    def write(self, s):
        super().write(s)
        if s.strip() == "quit":
            self._ended.set()

    def close(self):
        self._ended.set()


def _live_engine(output_lines=()):
    """Return engine stdin and stdout for an engine that runs until its stdin closes.

    A finished list as the engine's output reads as an engine that exited, so
    tests that count the proxy's log records use this to keep the engine alive
    until the proxy stops it.
    """
    ended = threading.Event()

    def _output():
        yield from output_lines
        yield from _silent_until(ended)

    return _StdinThatEnds(ended), _output()


class _EngineThatQuits(_FakeEngineProcess):
    """A healthy engine: its output stays open until it is sent ``quit`` or its stdin closes."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        ended = threading.Event()
        self.stdin = _StdinThatEnds(ended)
        self.stdout = _silent_until(ended)


def _run_proxy_main_against(monkeypatch, engine_process, centaur_lines, on_board_command=None):
    """Run ``main`` with the engine process faked; return Centaur's input and the board commands.

    The board-command socket is the boundary faked here: the list records each
    ``(command, params)`` the proxy sends to the board process, which in a real
    session is the only party that can end a Centaur that has stopped
    responding. ``on_board_command`` runs after each one is recorded, where the
    board would act on it.
    """
    proxy_module = "universalchess.services.centaur_engine_proxy.proxy"
    # main() replaces the root handlers, caplog's among them; where the
    # records go is covered by test_the_proxy_process_logs_to_stderr_only.
    monkeypatch.setattr(f"{proxy_module}.setup_logging", lambda **_kwargs: None)
    monkeypatch.setattr(
        "universalchess.services.centaur_engine_proxy.config.load_proxy_config",
        lambda _read: ProxyConfig(engine_name="stockfish", options={}),
    )
    monkeypatch.setattr("universalchess.paths.get_engine_path", lambda _name: "/fake/engine")
    monkeypatch.setattr("subprocess.Popen", engine_process)
    monkeypatch.setattr(f"{proxy_module}.build_recorder", lambda: None)
    monkeypatch.setattr(f"{proxy_module}.build_publisher", lambda: None)
    board_commands = []

    def _send(command, params=None):
        board_commands.append((command, params))
        if on_board_command is not None:
            on_board_command()
        return True

    monkeypatch.setattr("universalchess.services.game_broadcast.send_board_command", _send)
    centaur_in = iter(centaur_lines)
    monkeypatch.setattr("sys.stdin", centaur_in)
    monkeypatch.setattr("sys.stdout", _Capture())
    return centaur_in, board_commands


def test_proxy_main_ends_the_session_when_the_engine_has_exited(monkeypatch, caplog):
    """An engine that is gone ends the proxy with one error and the engine's status.

    Why this test exists: Centaur's first ``uci`` went to an engine that had
    already failed to load, and the write's ``BrokenPipeError`` escaped
    ``run_proxy`` as a traceback in Centaur's log, beside the engine's own
    loader error, with the proxy exiting 1 whatever the engine reported.

    How a regression manifests: ``main`` raises, returns something other than
    the engine's status, keeps reading Centaur's input after the pipe broke,
    or logs no error (or more than one) saying the engine exited.
    """
    centaur_in, _ = _run_proxy_main_against(monkeypatch, _EngineThatExited, ["uci\n", "isready\n"])

    with caplog.at_level(logging.ERROR):
        assert proxy_main() == ENGINE_COULD_NOT_START_STATUS

    assert next(centaur_in) == "isready\n"
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert "engine exited" in errors[0].getMessage()


def test_proxy_main_tells_the_board_when_the_engine_has_exited(monkeypatch):
    """An engine that died mid-session is reported to the board, with its status.

    Why this test exists: the DGT Centaur software does not exit when its
    engine does -- it waits, before painting anything, so the launch splash
    stayed on the panel with no way back but holding BACK. The proxy is the
    only process that sees the engine die, and the board process is the only
    one that can stop Centaur and put Universal Chess back; without this report
    the board never learns the session is dead.

    How a regression manifests: no command is sent (the splash sticks again),
    more than one is sent (the board stops Centaur twice), or the status is
    missing or wrong (the Event Log entry cannot say how the engine ended).
    """
    _, board_commands = _run_proxy_main_against(monkeypatch, _EngineThatExited, ["uci\n"])

    proxy_main()

    assert board_commands == [
        (ENGINE_FAILED_COMMAND, {EXIT_STATUS_PARAM: ENGINE_COULD_NOT_START_STATUS})
    ]


def test_proxy_main_tells_the_board_when_the_engine_crashes_while_centaur_waits(monkeypatch):
    """An engine whose output ends while Centaur waits is reported, though no write fails.

    Why this test exists: while Centaur waits for a reply (a ``bestmove``, a
    ``readyok``) it sends nothing, so an engine that crashes then never
    produces a broken pipe. The
    only sign is the engine's output ending. Centaur keeps waiting until the
    board stops it, which is what ends its input here.

    How a regression manifests: no report is sent and the fake Centaur input
    waits out its timeout (the board, in a real session, never learns the
    engine died), or the report is sent more than once or without the crash
    status.
    """
    board_stopped_centaur = threading.Event()

    def _centaur_waiting_for_a_reply():
        # isready, not go: the first go waits for uciok before injecting options.
        yield "isready\n"
        yield from _silent_until(board_stopped_centaur)

    _, board_commands = _run_proxy_main_against(
        monkeypatch,
        _EngineThatCrashed,
        _centaur_waiting_for_a_reply(),
        on_board_command=board_stopped_centaur.set,
    )

    proxy_main()

    assert board_commands == [(ENGINE_FAILED_COMMAND, {EXIT_STATUS_PARAM: ENGINE_CRASHED_STATUS})]


ENGINE_PUMP_THREAD = "centaur-proxy-engine-pump"


def _centaur_that_quits_and_waits():
    """Centaur sending ``quit``, then holding its input open until the engine output is drained.

    The input stays open until the proxy's engine-output thread has finished,
    so the engine's exit is seen while Centaur's input is still open, and only
    the ``quit`` can mark the exit as expected.
    """
    yield "uci\n"
    yield "quit\n"
    for thread in threading.enumerate():
        if thread.name == ENGINE_PUMP_THREAD:
            thread.join(timeout=FAKE_STREAM_TIMEOUT_SECONDS)


@pytest.mark.parametrize(
    "centaur_lines",
    [
        pytest.param(_centaur_that_quits_and_waits, id="centaur-sends-quit"),
        pytest.param(lambda: iter(["uci\n"]), id="centaur-closes-its-input"),
    ],
)
def test_proxy_main_reports_nothing_when_centaur_ends_the_session(monkeypatch, centaur_lines):
    """A session Centaur ended itself is not reported as an engine failure.

    Why this test exists: every normal exit from Original Centaur ends with
    Centaur sending ``quit`` or closing the proxy's input, after which the
    engine exits and its output ends. Reporting that as a failure would have
    the board stop a Centaur that is shutting down anyway and put an engine
    error on the panel and in the Event Log after every ordinary game.

    How a regression manifests: ``board_commands`` is not empty, because the
    report is sent whenever the engine's output ends instead of only when it
    ends before Centaur was done.
    """
    _, board_commands = _run_proxy_main_against(monkeypatch, _EngineThatQuits, centaur_lines())

    assert proxy_main() == 0

    assert board_commands == []


# ---------------------------------------------------------------------------
# Engine resolution (no SD fallback)
# ---------------------------------------------------------------------------


def test_resolve_engine_command_uses_configured_uc_engine(monkeypatch):
    """The proxy runs the configured UC engine when it resolves.

    The hook's purpose is that Centaur plays a UC engine; resolution must return
    the resolved path as the command to exec. A regression here would launch the
    wrong (or no) engine.
    """
    monkeypatch.setattr(
        "universalchess.paths.get_engine_path",
        lambda name: "/opt/universalchess/engines/stockfish" if name == "stockfish" else None,
    )
    cfg = ProxyConfig(engine_name="stockfish", options={})
    assert resolve_engine_command(cfg) == ["/opt/universalchess/engines/stockfish"]


def test_resolve_engine_command_returns_none_when_engine_missing(monkeypatch):
    """With no SD fallback, an unresolved engine yields None (caller fails loudly).

    The stockfish_pi.real fallback was removed on purpose: UC always ships
    Stockfish, so an unresolved engine means a real misconfiguration and must
    surface as a clear error, not silently play the SD's old engine. This pins
    that there is no fallback path -- if one were reintroduced, this returns a
    command instead of None and the test fails. The board's launch check calls
    the same function, so the two cannot disagree about whether the engine
    exists.
    """
    monkeypatch.setattr("universalchess.paths.get_engine_path", lambda _name: None)
    cfg = ProxyConfig(engine_name="does-not-exist", options={})
    assert resolve_engine_command(cfg) is None


# ---------------------------------------------------------------------------
# Engine hook launcher (env hygiene for Centaur's cwd)
# ---------------------------------------------------------------------------


def test_render_launcher_sets_pythonsafepath_and_strips_ld_preload():
    """The launcher must neutralize Centaur's cwd and inherited LD_PRELOAD.

    Why this test exists: Centaur execs the proxy with cwd ``~/centaur``, which
    holds the original app's Python 3.5 ``.so`` files. Without PYTHONSAFEPATH
    that cwd lands on sys.path and ``import sqlite3`` loads Centaur's 3.5
    ``_sqlite3.so``, which fails and silently disabled DB recording. LD_PRELOAD
    (the display shim) is likewise inherited and must be dropped for the engine.

    How a regression manifests: if either token is missing the launcher reverts
    to the broken behavior -- recording silently off (no PYTHONSAFEPATH) or the
    shim loaded into the engine/proxy (no ``-u LD_PRELOAD``).
    """
    script = render_launcher(python_bin="/venv/python", pythonpath="/opt")

    assert "PYTHONSAFEPATH=1" in script
    assert "-u LD_PRELOAD" in script
    # Still resolves the package and execs the proxy module under the venv python.
    assert 'PYTHONPATH="/opt"' in script
    assert "-m universalchess.services.centaur_engine_proxy" in script
    assert script.startswith("#!/bin/sh\n")
    assert "exec env" in script


# ---------------------------------------------------------------------------
# Web-state publisher (mirrors the reconstructed game to fen.log + broadcast)
# ---------------------------------------------------------------------------


class _PublishCapture:
    """Records the fen.log writes and broadcast payloads the publisher emits."""

    def __init__(self):
        self.fens = []
        self.broadcasts = []

    def write_fen_log(self, fen):
        self.fens.append(fen)

    def broadcast(self, **kwargs):
        self.broadcasts.append(kwargs)
        return True


def test_publisher_mirrors_board_to_fen_log_and_broadcast():
    """A reconstructed board is published as full FEN + derived game metadata.

    Why this test exists: this is the bridge that keeps the web control page in
    sync during Centaur play; nothing else feeds it. Asserts the full payload
    (FEN, turn, move number, last move) so a wrong derivation -- which would draw
    the wrong board or move list on the web -- is caught, not just presence.

    How a regression manifests: e.g. last_move drops or turn flips, so the web
    highlights the wrong move / side to move.
    """
    cap = _PublishCapture()
    publisher = CentaurStatePublisher(cap.write_fen_log, cap.broadcast)
    tracker = PositionTracker()
    tracker.update(None, ["e2e4", "e7e5"])  # 1.e4 e5, white to move on move 2

    publisher.publish(tracker.board)

    assert len(cap.fens) == 1
    # Full FEN (with fields) is written so /video and Chromecast get the position.
    assert cap.fens[0].startswith("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w ")
    assert len(cap.broadcasts) == 1
    payload = cap.broadcasts[0]
    assert payload["fen"].startswith("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w ")
    assert payload["turn"] == "w"
    assert payload["move_number"] == 2
    assert payload["last_move"] == "e7e5"
    assert payload["game_over"] is False
    assert payload["result"] is None
    # PGN is standard SAN (what the web move list renders), not UCI.
    assert "1. e4 e5" in payload["pgn"]


def test_publisher_reports_game_over_with_result_and_termination():
    """A terminal position publishes game_over with result and termination.

    Why this test exists: the web shows the end state for Centaur games too. Uses
    Fool's mate (1.f3 e5 2.g4 Qh4#), the same fixture the tracker test uses, so a
    regression in outcome plumbing surfaces here as a missing result/termination.

    How a regression manifests: game_over stays False or result is None, so the
    web never shows the Centaur game ending.
    """
    cap = _PublishCapture()
    publisher = CentaurStatePublisher(cap.write_fen_log, cap.broadcast)
    tracker = PositionTracker()
    tracker.update(None, ["f2f3", "e7e5", "g2g4", "d8h4"])

    publisher.publish(tracker.board)

    payload = cap.broadcasts[0]
    assert payload["game_over"] is True
    assert payload["result"] == "0-1"
    assert payload["termination"] == "checkmate"


def test_publisher_is_noop_without_a_board():
    """publish(None) does nothing (no position seen yet), emitting no side effects.

    Why this test exists: run_proxy calls publish(tracker.board) and the board is
    None before the first position; a no-op avoids a spurious empty broadcast.

    How a regression manifests: a None board would raise or broadcast garbage,
    pushing an invalid state to the web.
    """
    cap = _PublishCapture()
    publisher = CentaurStatePublisher(cap.write_fen_log, cap.broadcast)

    publisher.publish(None)

    assert cap.fens == []
    assert cap.broadcasts == []


class _SideChannelDefectError(Exception):
    """A failure no side channel of the proxy expects, standing in for a defect."""


def _proxy_records(caplog):
    return [r for r in caplog.records if r.getMessage().startswith("centaur-proxy")]


def _assert_traceback(record, has_traceback):
    """Assert a defect is an error with its traceback and an expected failure a warning."""
    if has_traceback:
        assert record.levelno == logging.ERROR
        assert record.exc_info is not None
        assert record.exc_info[0] is _SideChannelDefectError
    else:
        assert record.levelno == logging.WARNING
        assert record.exc_info is None


def _fen_log_that_is_full(_fen):
    raise OSError("disk full")


def _broadcast_with_a_defect(**_state):
    raise _SideChannelDefectError


def _keep_fen(_fen):
    return None


@pytest.mark.parametrize(
    ("write_fen_log", "broadcast", "has_traceback"),
    [
        (_fen_log_that_is_full, lambda **_state: True, False),
        (_keep_fen, _broadcast_with_a_defect, True),
    ],
    ids=["fen-log-unwritable", "defect"],
)
def test_publisher_logs_sink_errors_and_only_a_defect_carries_a_traceback(
    caplog, write_fen_log, broadcast, has_traceback
):
    """A sink failure is logged, not raised, so engine play is never hit.

    Why this test exists: the publisher runs inline on Centaur's UCI thread; a
    raised exception would propagate into run_proxy's loop. A ``fen.log`` that
    cannot be written is an expected condition and is one warning; anything else
    is a defect and is an error with its traceback, so the two can be told apart.

    How a regression manifests: publish raises; the unwritable file is logged
    with a traceback or more than once; or the defect is logged without one.
    """
    caplog.set_level(logging.INFO)
    publisher = CentaurStatePublisher(write_fen_log, broadcast)
    tracker = PositionTracker()
    tracker.update(None, ["e2e4"])

    publisher.publish(tracker.board)

    (record,) = _proxy_records(caplog)
    assert record.getMessage().startswith("centaur-proxy: web state publish error")
    _assert_traceback(record, has_traceback)


def test_run_proxy_publishes_after_each_position(db):
    """run_proxy feeds the reconstructed board to the publisher per position.

    Why this test exists: wiring is what actually keeps the web live; the
    publisher being correct is useless if run_proxy never calls it. Asserts a
    broadcast carrying the position after the forwarded move.

    How a regression manifests: dropping the publisher call (or calling it with
    the wrong board) leaves the web frozen exactly as the bug reported.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)
    cap = _PublishCapture()
    publisher = CentaurStatePublisher(cap.write_fen_log, cap.broadcast)

    centaur_in = ["position startpos moves e2e4\n", "go movetime 10\n"]
    engine_out = ["bestmove e7e5\n"]

    run_proxy(
        centaur_in,
        _Capture(),
        _Capture(),
        engine_out,
        tracker=tracker,
        recorder=recorder,
        publisher=publisher,
    )

    assert len(cap.broadcasts) == 1
    assert cap.broadcasts[0]["last_move"] == "e2e4"
    assert cap.broadcasts[0]["turn"] == "b"


@pytest.mark.parametrize("debug", [False, True])
def test_run_proxy_debug_traces_position_stream_only_when_enabled(caplog, debug):
    """The per-position debug trace is emitted only when debug=True.

    Why this test exists: the trace is the diagnostic kept in the code to validate
    Centaur's position forms (e.g. takebacks) on-device via UC_CENTAUR_PROXY_DEBUG.
    It must stay silent by default (it is per-move noise) and, when enabled, log
    the command with the tracker's classification. Parameterized over the flag so
    the on/off contract is pinned together.

    How a regression manifests: log lines appear with debug off (noise in the
    modmenu log) or are missing/incorrect with debug on (no diagnostic to read).
    """
    caplog.set_level(logging.INFO)

    run_proxy(
        ["position startpos moves e2e4\n", "isready\n"],
        _Capture(),
        _Capture(),
        [],
        tracker=PositionTracker(),
        debug=debug,
    )

    traces = [r.getMessage() for r in _proxy_records(caplog) if "[debug]" in r.getMessage()]
    if not debug:
        assert traces == []
        return
    (trace,) = traces
    assert "position startpos moves e2e4" in trace
    assert "added=['e2e4']" in trace
    assert "total=1" in trace


# ---------------------------------------------------------------------------
# Terminal engine move (the game-ending bestmove that gets no follow-up position)
# ---------------------------------------------------------------------------


def test_tracker_commits_engine_bestmove_only_when_it_ends_game():
    """A bestmove is committed to the mainline only if it ends the game.

    Why this test exists: this is the exact bug reported on hardware -- the
    engine's mating move (the player's final M1) was missing from the live board
    and the DB. Centaur sends no ``position`` after a game-ending move, so the
    tracker must commit that move from the engine's ``bestmove`` instead. A
    non-terminal bestmove must NOT be committed (it re-arrives in the next
    ``position``; committing early would diverge and double-count). Uses Fool's
    mate: after 1.f3 e5 2.g4 it is Black to move with Qh4#.

    How a regression manifests: the mating bestmove returns None (final move lost
    again) or a non-terminal bestmove is committed (total jumps / record diverges
    from the confirmed position stream).
    """
    tracker = PositionTracker()
    tracker.update(None, ["f2f3", "e7e5", "g2g4"])  # Black to move, Qh4 is mate

    # A legal but non-terminal reply must be ignored (handled via position stream).
    non_terminal = tracker.apply_terminal_engine_move("b8c6")
    assert non_terminal is None
    assert [m.uci() for m in tracker.board.move_stack] == ["f2f3", "e7e5", "g2g4"]

    # An illegal move (wrong side / not legal here) is ignored, not raised.
    assert tracker.apply_terminal_engine_move("e2e4") is None
    # A null/no-move token from the engine is ignored.
    assert tracker.apply_terminal_engine_move("0000") is None

    # The mating move ends the game, so it is committed with result/termination.
    mate = tracker.apply_terminal_engine_move("d8h4")
    assert mate is not None
    assert mate.is_new_game is False
    assert [m for m, _ in mate.moves_added] == ["d8h4"]
    assert mate.moves_removed == 0
    assert mate.total_moves == 4
    assert mate.result == "0-1"
    assert mate.termination == "checkmate"
    assert [m.uci() for m in tracker.board.move_stack] == ["f2f3", "e7e5", "g2g4", "d8h4"]


def test_tracker_apply_terminal_engine_move_noop_before_any_game():
    """Before a game starts, a bestmove cannot be committed (no board to apply to).

    Why this test exists: the pump thread may read engine output before the first
    position is processed; apply_terminal_engine_move must be a safe no-op then,
    not raise or fabricate a board.

    How a regression manifests: an AttributeError on the None board, or a spurious
    game being created from a stray bestmove.
    """
    tracker = PositionTracker()
    assert tracker.apply_terminal_engine_move("e2e4") is None
    assert tracker.board is None


def test_run_proxy_records_and_publishes_engine_mate(db):
    """run_proxy records + publishes the engine's mating move (no trailing position).

    Why this test exists: the end-to-end guard for the reported bug. Centaur sends
    the position before the mate and ``go``, the engine returns the mating
    ``bestmove``, and NO further position arrives (the game is over). The proxy
    must still record the final move and publish the terminal board. The engine
    stream is gated so the bestmove is only emitted after ``go`` is pulled (which
    happens only after the preceding position is fully processed), reproducing the
    real ordering deterministically without a sleep.

    How a regression manifests: the DB game stops at g2g4 (mate lost) exactly as
    reported, or no game-over broadcast is published to the web.
    """
    session, models = db
    tracker = PositionTracker()
    recorder = GameRecorder(session, source="centaur", models=models)
    cap = _PublishCapture()
    publisher = CentaurStatePublisher(cap.write_fen_log, cap.broadcast)

    go_pulled = threading.Event()

    def centaur_stream():
        yield "position startpos moves f2f3 e7e5 g2g4\n"
        # Reached only when the loop pulls the next line, i.e. after the position
        # above has been fully processed (tracker updated, recorded, published).
        go_pulled.set()
        yield "go movetime 10\n"

    def engine_stream():
        # Hold the mating bestmove until the position has been processed, matching
        # Centaur: the engine only answers a go that follows the position.
        assert go_pulled.wait(timeout=5)
        yield "bestmove d8h4\n"

    centaur_out = _Capture()
    run_proxy(
        centaur_stream(),
        centaur_out,
        _Capture(),
        engine_stream(),
        tracker=tracker,
        recorder=recorder,
        publisher=publisher,
    )

    # One game, ending on the engine's mate, with the result stamped.
    games = session.query(models.Game).all()
    assert len(games) == 1
    assert games[0].result == "0-1"
    moves = session.query(models.GameMove).order_by(models.GameMove.id).all()
    assert [m.move for m in moves] == ["", "f2f3", "e7e5", "g2g4", "d8h4"]

    # The terminal board is published to the web as game over.
    assert cap.broadcasts[-1]["last_move"] == "d8h4"
    assert cap.broadcasts[-1]["game_over"] is True
    assert cap.broadcasts[-1]["result"] == "0-1"
    # The bestmove is still forwarded to Centaur (recording is a side channel).
    assert "bestmove d8h4" in centaur_out.text()


# ---------------------------------------------------------------------------
# Failures in the side channels (recording, following, web state, shutdown)
# ---------------------------------------------------------------------------

REFUSED_MOVE = "e7e5"


def _refuse_recording_e7e5(session):
    """Make the database refuse to store ``REFUSED_MOVE``, as a full or locked file would."""
    session.execute(
        text(
            "CREATE TRIGGER refuse_move BEFORE INSERT ON gameMove "
            "WHEN NEW.move = 'e7e5' BEGIN SELECT RAISE(ABORT, 'refused'); END"
        )
    )
    session.commit()


def _moves_per_game(session, models):
    games = session.query(models.Game).order_by(models.Game.id).all()
    return [
        [
            row.move
            for row in session.query(models.GameMove)
            .filter_by(gameid=game.id)
            .order_by(models.GameMove.id)
        ]
        for game in games
    ]


def test_a_refused_database_write_stops_recording_only_until_the_next_game(caplog, db):
    """One failed write drops the rest of that game and nothing more.

    Why this test exists: the recorder committed without ever rolling back, so
    after one failed write the session refused every later statement
    (``PendingRollbackError``) and nothing more was recorded for the whole
    Centaur session, with an error line on every move. A failed write also
    skipped the web update for that position. The refused move is the second of
    game one; game two must still be recorded in full.

    How a regression manifests: game two is missing, game one gains a hole
    (e2e4 then g1f3), the log has a line per move, or a broadcast is missing.
    """
    session, models = db
    _refuse_recording_e7e5(session)
    cap = _PublishCapture()
    caplog.set_level(logging.INFO)

    run_proxy(
        [
            "position startpos moves e2e4\n",
            f"position startpos moves e2e4 {REFUSED_MOVE}\n",
            f"position startpos moves e2e4 {REFUSED_MOVE} g1f3\n",
            "ucinewgame\n",
            "position startpos moves d2d4\n",
        ],
        _Capture(),
        *_live_engine(),
        tracker=PositionTracker(),
        recorder=GameRecorder(session, source="centaur", models=models),
        publisher=CentaurStatePublisher(cap.write_fen_log, cap.broadcast),
    )

    assert _moves_per_game(session, models) == [["", "e2e4"], ["", "d2d4"]]
    assert [b["last_move"] for b in cap.broadcasts] == ["e2e4", REFUSED_MOVE, "g1f3", "d2d4"]
    (record,) = _proxy_records(caplog)
    assert record.getMessage().startswith("centaur-proxy: recording stopped until the next game: ")
    _assert_traceback(record, has_traceback=False)


class _TrackerWhoseUpdateRaises(PositionTracker):
    def update(self, _start_fen, _moves):
        raise _SideChannelDefectError


class _TrackerWhoseEngineMoveRaises(PositionTracker):
    def apply_terminal_engine_move(self, _uci):
        raise _SideChannelDefectError


ILLEGAL_POSITION = "position startpos moves e2e5"


@pytest.mark.parametrize(
    ("tracker_class", "expected_prefix", "has_traceback"),
    [
        (PositionTracker, f"centaur-proxy: not following {ILLEGAL_POSITION}: ", False),
        (_TrackerWhoseUpdateRaises, f"centaur-proxy: following {ILLEGAL_POSITION} failed", True),
    ],
    ids=["illegal-move", "defect"],
)
def test_a_position_that_cannot_be_followed_is_logged_and_still_forwarded(
    caplog, tracker_class, expected_prefix, has_traceback
):
    """A position the tracker cannot follow is one log record; play carries on.

    Why this test exists: an illegal move in Centaur's stream means the stream and
    the replay diverged, which is expected and is one warning. Anything else the
    tracker raises is a defect, and is an error with its traceback. Either way
    the position and what follows still reach the engine.

    How a regression manifests: run_proxy raises, the lines after the position
    are not forwarded, or the traceback is on the wrong one of the two.
    """
    engine_in, engine_out = _live_engine()
    caplog.set_level(logging.INFO)

    run_proxy(
        [f"{ILLEGAL_POSITION}\n", "isready\n"],
        _Capture(),
        engine_in,
        engine_out,
        tracker=tracker_class(),
    )

    assert f"{ILLEGAL_POSITION}\nisready\n" in engine_in.text()
    (record,) = _proxy_records(caplog)
    assert record.getMessage().startswith(expected_prefix)
    _assert_traceback(record, has_traceback)


def test_a_defect_following_the_engines_move_still_forwards_its_output(caplog):
    """A defect following a bestmove is logged, and engine output keeps flowing.

    Why this test exists: the engine-output thread follows each bestmove in case
    it ends the game, and nothing guarded that step. A defect there ended the
    thread, so Centaur received no further engine output and the game hung.

    How a regression manifests: ``readyok`` never reaches Centaur, or the defect
    is not logged with its traceback.
    """
    centaur_out = _Capture()
    caplog.set_level(logging.INFO)

    run_proxy(
        [],
        centaur_out,
        *_live_engine(["bestmove e7e5\n", "readyok\n"]),
        tracker=_TrackerWhoseEngineMoveRaises(),
    )

    # A bare bestmove is preceded by a synthetic MultiPV info line for Centaur.
    assert centaur_out.text().endswith("bestmove e7e5\nreadyok\n")
    (record,) = _proxy_records(caplog)
    assert record.getMessage() == "centaur-proxy: following bestmove e7e5 (terminal) failed"
    _assert_traceback(record, has_traceback=True)


class _EngineStdinWhoseCloseRaises(_Capture):
    def __init__(self, error):
        super().__init__()
        self._error = error

    def close(self):
        raise self._error


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (BrokenPipeError(), contextlib.nullcontext()),
        (_SideChannelDefectError(), pytest.raises(_SideChannelDefectError)),
    ],
    ids=["engine-already-exited", "defect"],
)
def test_closing_the_engine_input_ignores_only_an_engine_that_already_exited(error, outcome):
    """Closing the engine's stdin at the end tolerates a broken pipe and nothing else.

    Why this test exists: when Centaur closes its input the engine may already
    have exited, so the final flush meets a broken pipe; that is normal. Every
    other exception was discarded too, hiding a defect at shutdown.

    How a regression manifests: the broken pipe raises, or the defect does not.
    """
    with outcome:
        run_proxy(["isready\n"], _Capture(), _EngineStdinWhoseCloseRaises(error), [])


@pytest.fixture
def restored_root_logging():
    """Restore the root logger's handlers and level after a test reconfigures them."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield root
    root.handlers = handlers
    root.setLevel(level)


def test_the_proxy_process_logs_to_stderr_only(monkeypatch, restored_root_logging):
    """Every log record in the proxy process goes to stderr, none to stdout or a file.

    Why this test exists: stdout is the UCI stream Centaur parses, and importing
    the application points the root logger at stdout and a rotating debug.log.
    Any record from any module -- a corrupt-config warning from Settings, a
    migration warning from the database models -- would have been written into
    Centaur's engine stream, and a third process rotated a shared log file.
    ``main`` exits early here because no engine resolves.

    How a regression manifests: a root handler still writes to stdout, or a file
    handler is attached.
    """
    monkeypatch.setattr("universalchess.paths.get_engine_path", lambda _name: None)

    assert proxy_main() == 1

    handlers = restored_root_logging.handlers
    assert handlers
    assert all(type(h) is logging.StreamHandler for h in handlers)
    assert all(h.stream is sys.stderr for h in handlers)


def _read_an_unknown_database_dialect(_section, _key, _default):
    return "nosuchdialect://board"


def _read_with_a_defect(_section, _key, _default):
    raise _SideChannelDefectError


@pytest.mark.parametrize(
    ("read", "has_traceback"),
    [(_read_an_unknown_database_dialect, False), (_read_with_a_defect, True)],
    ids=["database-unusable", "defect"],
)
def test_recording_that_cannot_be_set_up_is_disabled_with_one_record(
    caplog, monkeypatch, read, has_traceback
):
    """Recording that cannot be set up is off, and the proxy still starts.

    Why this test exists: play must never depend on recording. A configured
    database SQLAlchemy cannot use is expected and is one warning; anything else
    is a defect and is an error with its traceback, so the two can be told apart.
    ``Settings.read`` is replaced in ``sys.modules``, as in the database URI
    tests, because the URI is read from it.

    How a regression manifests: build_recorder raises or returns a recorder, or
    the traceback is on the wrong one of the two.
    """
    monkeypatch.delenv(db_uri.DATABASE_URI_ENV)
    settings = types.SimpleNamespace(Settings=types.SimpleNamespace(read=read))
    monkeypatch.setitem(sys.modules, "universalchess.board.settings", settings)
    caplog.set_level(logging.INFO)

    assert build_recorder() is None

    (record,) = _proxy_records(caplog)
    assert record.getMessage().startswith("centaur-proxy: recording disabled")
    _assert_traceback(record, has_traceback)


def test_a_defect_wiring_the_web_state_disables_it_with_its_traceback(caplog, monkeypatch):
    """A web publisher that cannot be built is off, with the cause in the log.

    Why this test exists: building the publisher only imports UC's own modules,
    so any failure is a defect; it must not stop the proxy, and was logged as one
    line without the traceback that would locate it. A ``None`` entry in
    ``sys.modules`` makes the import fail as a broken install would.

    How a regression manifests: build_publisher raises, or the record has no
    traceback.
    """
    monkeypatch.setitem(sys.modules, "universalchess.services.game_broadcast", None)
    caplog.set_level(logging.INFO)

    assert build_publisher() is None

    (record,) = _proxy_records(caplog)
    assert record.getMessage() == "centaur-proxy: web state disabled"
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert issubclass(record.exc_info[0], ImportError)
