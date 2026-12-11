# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The Centaur UCI proxy: sit between Centaur and any UC engine.

Centaur execs ``engines/stockfish_pi`` and speaks UCI to it. This proxy takes
that path: it forwards UCI both ways to a configured UC engine, enforces the
memory-safety floor on Hash (for every engine but Original DGT Stockfish, see
``memory_limits_for``) while passing Centaur's per-level MultiPV through,
injects the user's configured options, and
reconstructs+records the game from Centaur's ``position`` stream -- so Centaur
can use any engine with no modified binary and its games land in UC's database.

``run_proxy`` is stream-oriented (Centaur in/out and engine in/out are injected)
so it can be unit-tested with in-memory streams and a fake engine; ``main`` wires
it to real stdio and a real engine subprocess on the board.
"""

import contextlib
import logging
import sys
import threading
from collections.abc import Callable, Iterable

from sqlalchemy.exc import SQLAlchemyError

from universalchess.board.logging import log, setup_logging
from universalchess.services.centaur_engine_proxy.failure import (
    ENGINE_FAILED_COMMAND,
    EXIT_STATUS_PARAM,
)
from universalchess.services.centaur_engine_proxy.options import (
    CENTAUR_FACE_OPTION_LINES,
    MEMORY_SAFE_LIMITS,
    MemoryLimits,
    allows_setoption,
    build_config_setoptions,
    ensure_info_multipv,
    info_line_has_pv,
    is_uci_engine_output_line,
    memory_limits_for,
    parse_advertised_option_name,
    parse_bestmove,
    rewrite_setoption_line,
    synthetic_info_for_move,
)
from universalchess.services.centaur_engine_proxy.recorder import (
    GameRecorder,
    RecordingStoppedError,
)
from universalchess.services.centaur_engine_proxy.tracker import (
    PositionTracker,
    parse_position_command,
)
from universalchess.services.centaur_engine_proxy.web_publisher import CentaurStatePublisher

# How long the failure report waits for an engine whose output has ended to
# exit, so the report can carry its status. An engine closes its output as it
# exits, so the wait is normally immediate.
ENGINE_EXIT_WAIT_SECONDS = 2


def _write_line(stream, line: str) -> None:
    stream.write(line if line.endswith("\n") else line + "\n")
    stream.flush()


def run_proxy(
    centaur_in: Iterable[str],
    centaur_out,
    engine_in,
    engine_out: Iterable[str],
    *,
    tracker: PositionTracker | None = None,
    recorder=None,
    publisher=None,
    inject_options: Iterable[str] = (),
    debug: bool = False,
    memory_limits: MemoryLimits = MEMORY_SAFE_LIMITS,
    on_engine_exit: Callable[[], None] | None = None,
) -> None:
    """Forward UCI between Centaur and the engine, recording the game.

    - engine output is pumped to Centaur on a background thread (so a long search
      does not block reading Centaur's input);
    - the configured options are injected once, immediately before the first
      ``go`` (valid UCI: after Centaur's own setoptions, so the clamped/config
      values win and the memory floor holds);
    - each ``position`` is parsed and folded into the tracker/recorder, then the
      reconstructed board is mirrored to the web via ``publisher`` (fen.log +
      broadcast); a recording or publish failure is logged and swallowed so it
      never breaks play;
    - Centaur's ``setoption`` lines are rewritten to ``memory_limits`` (the
      memory floor unless the engine is exempt) before
      forwarding; names the engine did not advertise in its ``uci`` handshake
      are dropped (Centaur always sends Stockfish's options; other engines exit
      on them). Engine stdout that is not UCI (banners, "No such option") is
      not forwarded to Centaur. The real engine's ``option`` advertisements are
      replaced with a Stockfish-shaped Hash/MultiPV/Skill Level list so
      Centaur's python-chess 0.x handshake succeeds; ``info`` lines without
      ``multipv`` get it inserted, and a bare ``bestmove`` is preceded by a
      dummy MultiPV ``info`` so ``magic_choose`` has a candidate. Everything
      else passes through verbatim.

    The engine's ``bestmove`` is also watched: when it ends the game (the player
    is about to make the mating/stalemating move and Centaur will send no further
    ``position``), that final move is committed to the tracker/recorder/publisher
    so it is recorded and shown -- otherwise the last move of a Centaur-won game
    is lost. Mid-game bestmoves are ignored (they re-arrive via the next
    ``position``). Engine output is read on the pump thread while ``position`` is
    read on the main thread, so a lock serializes all tracker/recorder/publisher
    access between them.

    When ``debug`` is set, every ``position`` command and the resulting tracker
    classification (new-game / appended / removed moves / total / FEN) is logged
    at info level. It is off by default (it is per-move noise) and exists to
    validate Centaur's position-stream forms -- e.g. takebacks -- against the
    tracker without redeploying; enable it with ``UC_CENTAUR_PROXY_DEBUG`` (see
    ``main``).

    ``on_engine_exit`` is called once if the engine exits before Centaur is
    done with it -- before Centaur sends ``quit`` or closes its input. Two
    signs are watched because either can come alone: a write that meets a
    broken pipe (Centaur sent a command), and the engine's output ending
    (Centaur is waiting for a reply and sends nothing). The DGT software does
    not exit when its engine does, so this report is what lets the board end
    the session.

    Returns when Centaur closes its input, or at once if the engine has exited;
    the engine's stdin is then closed so it exits, and the pump thread is
    drained.
    """
    inject_options = list(inject_options)
    # Set before the engine is told to stop, so the exit that follows is not
    # taken for a failure.
    centaur_finished = threading.Event()
    engine_exit_lock = threading.Lock()
    engine_exit_noted = False

    def note_engine_exit() -> None:
        """Log and report, once, an engine that exited before Centaur finished."""
        nonlocal engine_exit_noted
        with engine_exit_lock:
            if engine_exit_noted or centaur_finished.is_set():
                return
            engine_exit_noted = True
        # No traceback: the reason the engine exited is on its stderr, which
        # main() logs; the proxy's stack says nothing about it.
        log.error("centaur-proxy: the engine exited before Centaur was done; ending the session")
        if on_engine_exit is not None:
            on_engine_exit()

    state_lock = threading.Lock()
    advertised_names: set = set()
    advertised_lock = threading.Lock()
    uciok_seen = threading.Event()
    # Search-info tracking: Centaur's magic_choose needs at least one MultiPV
    # candidate. Set when a PV info line is forwarded; if still false at
    # bestmove, a dummy info line is synthesized. Cleared after each bestmove
    # so the next search starts clean (not on ``go``, which races the pump).
    search_lock = threading.Lock()
    saw_pv_info = False

    def record(update) -> None:
        try:
            recorder.apply(update)
        except RecordingStoppedError as exc:
            log.warning("centaur-proxy: recording stopped until the next game: %s", exc)
        except Exception:
            # Boundary: recording runs beside UCI forwarding, which must continue.
            log.exception("centaur-proxy: recording failed")

    def commit_update(update, source_desc: str) -> None:
        """Fan one tracker update out to the recorder, publisher, and debug log.

        Shared by the ``position`` path and the terminal-``bestmove`` path so both
        record, mirror to the web, and trace identically. Callers hold
        ``state_lock``. A recording failure is logged and does not hold back the
        web update for the same position; the publisher handles its own failures.
        """
        if recorder is not None:
            record(update)
        if publisher is not None:
            publisher.publish(tracker.board)
        if debug and tracker.board is not None:
            log.info(
                "centaur-proxy[debug] %s -> newgame=%s added=%s removed=%s total=%s fen=%s",
                source_desc,
                update.is_new_game,
                [m for m, _ in update.moves_added],
                update.moves_removed,
                update.total_moves,
                tracker.board.fen(),
            )

    def follow(step: Callable[[], object], source_desc: str) -> None:
        """Run one tracker step and commit the update it returns, if any.

        Callers hold ``state_lock``. Following the game is a side channel on both
        threads: a position the tracker rejects (``ValueError``, the stream and
        the replay have diverged) is one warning, and a defect is logged with its
        traceback, so neither stops UCI forwarding.
        """
        try:
            update = step()
        except ValueError as exc:
            log.warning("centaur-proxy: not following %s: %s", source_desc, exc)
            return
        except Exception:
            # Boundary: following the game runs beside UCI forwarding, which must continue.
            log.exception("centaur-proxy: following %s failed", source_desc)
            return
        if update is not None:
            commit_update(update, source_desc)

    def pump_engine() -> None:
        nonlocal saw_pv_info
        for line in engine_out:
            text = line.rstrip("\n")
            option_name = parse_advertised_option_name(text)
            if option_name is not None:
                with advertised_lock:
                    advertised_names.add(option_name.lower())
                # Do not forward foreign option lists: Centaur's python-chess
                # 0.x handshake was written against Stockfish and aborts or
                # never starts search on combo/string/button names.
                continue
            if text.strip().lower() == "uciok":
                uciok_seen.set()
                for face_line in CENTAUR_FACE_OPTION_LINES:
                    _write_line(centaur_out, face_line)
                _write_line(centaur_out, text)
                continue
            if not is_uci_engine_output_line(text):
                continue
            lowered_out = text.strip().lower()
            if lowered_out.startswith("info"):
                text = ensure_info_multipv(text)
                if info_line_has_pv(text):
                    with search_lock:
                        saw_pv_info = True
            elif lowered_out.startswith("bestmove"):
                with search_lock:
                    need_synthetic = not saw_pv_info
                    saw_pv_info = False
                if need_synthetic:
                    move = parse_bestmove(text)
                    if move is not None:
                        _write_line(centaur_out, synthetic_info_for_move(move))
            _write_line(centaur_out, text)
            if tracker is None:
                continue
            if lowered_out.startswith("bestmove"):
                move = parse_bestmove(text)
                # "bestmove <uci> [ponder <uci>]"; "(none)"/"0000" mean no move.
                if move is not None:
                    with state_lock:
                        follow(
                            lambda move=move: tracker.apply_terminal_engine_move(move),
                            f"bestmove {move} (terminal)",
                        )
        # The engine's output ends only when the engine exits.
        note_engine_exit()

    injected = False

    def forward_centaur_line(raw: str) -> None:
        """Forward one Centaur command; raises BrokenPipeError once the engine has exited."""
        nonlocal injected
        line = raw.rstrip("\n")
        stripped = line.strip()
        lowered = stripped.lower()

        if lowered == "quit":
            centaur_finished.set()

        if not injected and lowered.startswith("go"):
            uciok_seen.wait(timeout=5.0)
            with advertised_lock:
                names = set(advertised_names)
            for option_line in inject_options:
                if allows_setoption(names, option_line):
                    _write_line(engine_in, option_line)
            injected = True

        if lowered.startswith("ucinewgame") and tracker is not None:
            # Explicit new-game delimiter: the next position starts a fresh game
            # rather than being read as a takeback to the opening of this one.
            with state_lock:
                tracker.mark_new_game()

        if lowered.startswith("position") and tracker is not None:
            parsed = parse_position_command(stripped)
            if parsed is not None:
                with state_lock:
                    follow(lambda parsed=parsed: tracker.update(*parsed), stripped)

        if lowered.startswith("setoption"):
            uciok_seen.wait(timeout=5.0)
            with advertised_lock:
                names = set(advertised_names)
            if not allows_setoption(names, line):
                return
            out_line = rewrite_setoption_line(line, memory_limits)
        else:
            out_line = line
        _write_line(engine_in, out_line)

    pump = threading.Thread(target=pump_engine, name="centaur-proxy-engine-pump", daemon=True)
    pump.start()

    try:
        for raw in centaur_in:
            forward_centaur_line(raw)
    except BrokenPipeError:
        # Every write while forwarding goes to the engine, so a broken pipe
        # means it has exited -- typically at startup. Nothing further Centaur
        # sends can be answered, so the session ends here.
        note_engine_exit()
    centaur_finished.set()

    # The engine may already have exited, so the final flush meets a broken pipe.
    with contextlib.suppress(BrokenPipeError):
        engine_in.close()
    pump.join(timeout=5)


def main() -> int:
    """Entry point invoked at the ``engines/stockfish_pi`` path Centaur execs.

    Loads the proxy config, starts the engine subprocess, and runs the proxy
    against real stdio. Recording uses a fresh DB session bound to UC's database;
    if it cannot be set up, the proxy still forwards UCI (play is never blocked by
    a recording problem).

    ``stdout`` is the UCI channel Centaur parses, and importing the application
    points the root logger at it (and at a rotating ``debug.log``). Logging is
    routed to stderr only, before anything else runs, so no record from any
    module can reach that stream.
    """
    import os
    import subprocess  # nosec B404 - launches the resolved UC engine path only

    setup_logging(log_file_path="", log_level=logging.INFO, console_stream=sys.stderr)

    from universalchess.board.settings import Settings
    from universalchess.services.centaur_engine_proxy.config import (
        load_proxy_config,
        resolve_engine_command,
    )

    # Opt-in per-move position-stream trace (off by default; see run_proxy). Set
    # UC_CENTAUR_PROXY_DEBUG=1 in Centaur's launch env to capture the stream for
    # validating tracker behavior (e.g. takebacks) without code changes.
    debug = os.environ.get("UC_CENTAUR_PROXY_DEBUG", "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )

    config = load_proxy_config(Settings.read)
    engine_cmd = resolve_engine_command(config)
    if engine_cmd is None:
        log.error("centaur-proxy: no engine available (configured '%s')", config.engine_name)
        return 1

    proc = subprocess.Popen(  # noqa: S603 - engine_cmd is a resolved trusted path  # nosec B603
        engine_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    def _drain_engine_stderr() -> None:
        if proc.stderr is None:
            return
        for err_line in proc.stderr:
            log.info("centaur-proxy[engine]: %s", err_line.rstrip())

    threading.Thread(
        target=_drain_engine_stderr, name="centaur-proxy-engine-stderr", daemon=True
    ).start()

    tracker = PositionTracker()
    recorder = build_recorder()
    publisher = build_publisher()
    memory_limits = memory_limits_for(config.engine_name)
    inject_options = build_config_setoptions(config.options, memory_limits)

    try:
        run_proxy(
            sys.stdin,
            sys.stdout,
            proc.stdin,
            proc.stdout,
            tracker=tracker,
            recorder=recorder,
            publisher=publisher,
            inject_options=inject_options,
            debug=debug,
            memory_limits=memory_limits,
            on_engine_exit=lambda: _report_engine_failure(proc),
        )
    finally:
        proc.wait()
    return proc.returncode or 0


def _report_engine_failure(proc) -> None:
    """Tell the board process that Centaur's engine has exited, with its status.

    Best-effort: if the board cannot be reached the session still ends when
    the user holds BACK, so a failed send is a warning and nothing more. The
    status is ``None`` when the engine closed its output but has not exited
    within ``ENGINE_EXIT_WAIT_SECONDS``.
    """
    import subprocess  # nosec B404 - only waits on the engine process already started

    from universalchess.services.game_broadcast import send_board_command

    try:
        exit_status = proc.wait(timeout=ENGINE_EXIT_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        exit_status = None
    if not send_board_command(ENGINE_FAILED_COMMAND, {EXIT_STATUS_PARAM: exit_status}):
        log.warning("centaur-proxy: could not tell the board that the engine exited")


def build_recorder() -> GameRecorder | None:
    """Build a DB-backed recorder, or None if the DB cannot be opened.

    Recording is best-effort: a DB problem must not stop Centaur from playing, so
    a failure here yields None and the proxy forwards UCI without recording.

    The session uses a dedicated engine rather than the shared ``models.engine``
    because the proxy records from two threads -- Centaur's position stream (main
    thread) and the engine's terminal bestmove (pump thread), serialized by
    run_proxy's state_lock. A SQLite connection is thread-affine
    (``check_same_thread``), so a single connection reused across those threads
    (StaticPool + check_same_thread=False) is what lets the game-ending move be
    recorded from the pump thread. Access is lock-serialized, never concurrent.
    The flags apply only to SQLite; any other configured backend is left as-is.

    A database SQLAlchemy cannot open or migrate is one warning; anything else is
    a defect and is logged with its traceback. Either way recording is off.
    """
    try:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from sqlalchemy.pool import StaticPool

        from universalchess.db.uri import get_database_uri

        uri = get_database_uri()
        engine_kwargs = {}
        if uri.startswith("sqlite"):
            engine_kwargs = {
                "connect_args": {"check_same_thread": False},
                "poolclass": StaticPool,
            }
        engine = create_engine(uri, **engine_kwargs)
        session = Session(bind=engine)
        return GameRecorder(session, source="centaur")
    except SQLAlchemyError as exc:
        log.warning("centaur-proxy: recording disabled (%s)", exc)
        return None
    except Exception:
        # Boundary: a secondary step before forwarding UCI, which must still start.
        log.exception("centaur-proxy: recording disabled")
        return None


def build_publisher() -> CentaurStatePublisher | None:
    """Build the web-state publisher, or None if its sinks cannot be wired.

    Mirrors recording: pushing live state to the web is best-effort, so a setup
    problem yields None and the proxy forwards UCI without web updates. The two
    sinks (fen.log writer and the broadcast socket function) are UC's own, the
    same ones ChessGameService uses for normal play. Building it only imports UC's
    own modules, so any failure is a defect and is logged with its traceback.
    """
    try:
        from universalchess.paths import write_fen_log
        from universalchess.services.game_broadcast import broadcast_game_state

        return CentaurStatePublisher(write_fen_log, broadcast_game_state)
    except Exception:
        # Boundary: a secondary step before forwarding UCI, which must still start.
        log.exception("centaur-proxy: web state disabled")
        return None
