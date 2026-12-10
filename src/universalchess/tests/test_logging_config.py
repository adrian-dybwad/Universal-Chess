# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the persistent, size-bounded debug-log configuration.

Why these tests exist:
  The board runs as a long-lived, systemd-restarted service. The debug log used
  to open with mode="w", so (a) nothing survived a restart -- the log was wiped
  every process start, destroying the evidence of anything that happened before
  the last boot -- and (b) the only thing bounding growth was that truncation.
  The handler is now an appending, size-rotated handler, and the two app
  processes (main + Flask web) write to separate files so a shared rotating
  handler can't race on rollover. These tests guard all three properties.
"""

import contextlib
import io
import logging

import pytest

import universalchess.board.logging as board_logging


def _restore_root_logger():
    """Detach handlers added to the shared root logger during a test."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        # A close failure must not mask the assertion result: an I/O error, or a
        # ValueError from flushing a stream that is already closed.
        with contextlib.suppress(OSError, ValueError):
            handler.close()


def test_debug_log_appends_across_restarts(tmp_path):
    """A second setup_logging (simulating a restart) must not wipe the log.

    Regression manifestation: reverting to mode="w" makes the second call
    truncate the file, so the "before restart" line disappears and only the
    post-restart line remains -- exactly the evidence loss this change fixes.
    """
    log_path = tmp_path / "debug.log"
    try:
        board_logging.setup_logging(str(log_path))
        logging.getLogger().info("before restart")
        _restore_root_logger()

        board_logging.setup_logging(str(log_path))
        logging.getLogger().info("after restart")
        _restore_root_logger()

        contents = log_path.read_text()
        assert "before restart" in contents
        assert "after restart" in contents
    finally:
        _restore_root_logger()


def test_debug_log_is_size_bounded(tmp_path, monkeypatch):
    """Total on-disk size is capped at (backup_count + 1) * max_bytes.

    Regression manifestation: a plain FileHandler (no rotation) grows without
    limit while the service runs, so this asserts rotation actually happens and
    the number of retained files is bounded. Uses tiny limits so a handful of
    lines forces several rollovers.
    """
    max_bytes = 200
    backup_count = 2
    monkeypatch.setattr(board_logging, "DEBUG_LOG_MAX_BYTES", max_bytes)
    monkeypatch.setattr(board_logging, "DEBUG_LOG_BACKUP_COUNT", backup_count)

    log_path = tmp_path / "debug.log"
    try:
        board_logging.setup_logging(str(log_path))
        root = logging.getLogger()
        # Each record is well over max_bytes worth once formatted across many
        # writes, forcing multiple rollovers.
        for i in range(100):
            root.info("log line %d padding-padding-padding-padding", i)
        _restore_root_logger()

        rotated = sorted(tmp_path.glob("debug.log*"))
        # Current file + at most backup_count rotations, nothing more retained.
        assert len(rotated) <= backup_count + 1
        # Rotation actually occurred (not a single unbounded file).
        assert (tmp_path / "debug.log.1").exists()
        # Every retained file honors the per-file size cap (small slack for the
        # final record that triggers the next rollover check).
        for path in rotated:
            assert path.stat().st_size <= max_bytes * 2
    finally:
        _restore_root_logger()


def _setup_with_console(log_file_path):
    """Run setup_logging with an in-memory console, returning that console."""
    console = io.StringIO()
    board_logging.setup_logging(log_file_path, console_stream=console)
    return console


def test_an_unwritable_debug_log_is_a_console_warning_and_logging_goes_on(tmp_path):
    """A debug log that cannot be opened is a console warning; the console still logs.

    Why: the failure was swallowed silently, so a board with an unwritable home
    ran with no debug log and nothing said why.

    How a regression manifests: no warning naming the path, setup raising, or
    the console handler missing after the failure.
    """
    log_path = tmp_path / "missing-dir" / "debug.log"
    try:
        console = _setup_with_console(str(log_path))
        logging.getLogger().info("still logging")
    finally:
        _restore_root_logger()

    lines = console.getvalue().splitlines()
    warnings = [line for line in lines if "WARNING" in line]
    assert len(warnings) == 1
    assert str(log_path) in warnings[0]
    assert any("still logging" in line for line in lines)


def test_a_defect_configuring_the_debug_log_raises():
    """A log path that is not a path is a caller defect and raises.

    Why: every exception was swallowed, so a defect in the caller read as a
    log file that could not be opened, with no trace at all.

    How a regression manifests: no exception.
    """
    not_a_path = 7
    try:
        with pytest.raises(TypeError):
            _setup_with_console(not_a_path)
    finally:
        _restore_root_logger()


def _text_stdout(monkeypatch):
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(board_logging.sys, "stdout", stdout)
    return stdout


def test_setup_line_buffers_stdout(monkeypatch):
    """stdout is line-buffered once logging is set up.

    Why: lines printed from several threads interleave in a block-buffered
    stdout; the line buffering moved into setup so its failure can be logged.

    How a regression manifests: stdout still block-buffered after setup.
    """
    stdout = _text_stdout(monkeypatch)
    try:
        _setup_with_console("")
    finally:
        _restore_root_logger()

    assert stdout.line_buffering is True


def test_a_stdout_that_refuses_line_buffering_is_a_console_warning(monkeypatch):
    """A closed stdout refusing line buffering is a warning, and setup completes.

    Why: the failure was swallowed silently before logging existed to report it.

    How a regression manifests: setup raising, or no warning naming stdout.
    """
    _text_stdout(monkeypatch).close()
    try:
        console = _setup_with_console("")
    finally:
        _restore_root_logger()

    warnings = [line for line in console.getvalue().splitlines() if "WARNING" in line]
    assert len(warnings) == 1
    assert "stdout" in warnings[0]


class _TerminalConsole(io.StringIO):
    def isatty(self):
        return True


def test_console_colors_follow_the_console_stream_not_stdout(monkeypatch):
    """A console on a terminal gets colored levels even when stdout is not a terminal.

    Why: the color decision read sys.stdout, so a process logging to stderr
    (the engine subprocess, whose stdout is the UCI pipe) decided on the
    wrong stream, and a closed stdout made setup raise.

    How a regression manifests: no ANSI color code in the console output.
    """
    _text_stdout(monkeypatch)
    console = _TerminalConsole()
    try:
        board_logging.setup_logging("", console_stream=console)
        logging.getLogger().warning("colored")
    finally:
        _restore_root_logger()

    assert board_logging.ColoredFormatter.COLORS["WARNING"] in console.getvalue()


def test_default_log_path_is_per_process(monkeypatch, tmp_path):
    """Main gets ~/debug.log; the Flask web process gets its own file.

    Regression manifestation: if both processes resolved to ~/debug.log they
    would share one RotatingFileHandler and race on rollover (one renames the
    file the other still holds open), losing lines and defeating the cap. The
    web process is distinguished by the FLASK_RUN_PORT its unit sets.
    """
    monkeypatch.setattr(board_logging.Path, "home", classmethod(lambda _cls: tmp_path))

    monkeypatch.delenv("FLASK_RUN_PORT", raising=False)
    assert board_logging._default_log_path() == str(tmp_path / "debug.log")

    monkeypatch.setenv("FLASK_RUN_PORT", "5000")
    assert board_logging._default_log_path() == str(tmp_path / "debug-web.log")
