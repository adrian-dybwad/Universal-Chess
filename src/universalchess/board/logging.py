# Logging Configuration
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# This project started as a fork of DGTCentaur Mods by EdNekebno
# ( https://github.com/EdNekebno/DGTCentaur )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

import io
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import ClassVar

# Keep the on-disk debug log bounded so a long-running board never fills the
# disk, while retaining recent history across restarts. The old handler opened
# the file with mode="w", so every process start wiped the log (nothing survived
# a restart) and, being a systemd-restarted service, the only "protection"
# against unbounded growth was that truncation. Appending + rotation gives both
# properties the deployment needs: history persists across restarts AND total
# size is capped at (BACKUP_COUNT + 1) * MAX_BYTES.
DEBUG_LOG_MAX_BYTES = 5_000_000
DEBUG_LOG_BACKUP_COUNT = 3


class ColoredFormatter(logging.Formatter):
    """Formatter that adds colors to log levels for console output.

    ``use_colors`` is decided by the caller from the stream the handler writes
    to, which is not always stdout.
    """

    # ANSI color codes
    COLORS: ClassVar[dict[str, str]] = {
        "DEBUG": "\033[36m",  # Cyan
        "INFO": "\033[32m",  # Green
        "WARNING": "\033[33m",  # Yellow
        "ERROR": "\033[31m",  # Red
        "CRITICAL": "\033[35m",  # Magenta
    }
    RESET = "\033[0m"

    def __init__(self, *args, use_colors: bool, **kwargs):
        super().__init__(*args, **kwargs)
        self.use_colors = use_colors

    def format(self, record):
        if self.use_colors:
            original_levelname = record.levelname
            # Pad to 8 characters before adding color codes
            padded_levelname = f"{original_levelname:>8}"
            color = self.COLORS.get(original_levelname, "")
            record.levelname = f"{color}{padded_levelname}{self.RESET}"
            result = super().format(record)
            record.levelname = original_levelname
            return result
        return super().format(record)


def _default_log_path():
    """Resolve the per-process debug-log path under the service user's home.

    The app runs as two long-lived processes (``universalchess.main`` and the
    Flask web service). They must not share one file: a single
    ``RotatingFileHandler`` opened by two processes races on rollover -- one
    process renames the file the other still holds open, so lines are lost and
    the size cap is defeated. The main entrypoint keeps ``~/debug.log`` because
    the authenticated debug-download endpoint serves that exact path; the web
    service, identified by the ``FLASK_RUN_PORT`` its unit sets, writes
    ``~/debug-web.log``. Both remain bounded and survive restarts.
    """
    home = Path.home()
    if os.environ.get("FLASK_RUN_PORT"):
        return str(home / "debug-web.log")
    return str(home / "debug.log")


def setup_logging(log_file_path=None, log_level=logging.DEBUG, console_stream=None):
    """Configure logging with colored console output and file output.

    Args:
        log_file_path: Path to the log file. Defaults to the per-process path
                       from :func:`_default_log_path` (``~/debug.log`` for the
                       main process). If explicitly set to empty string, file
                       logging is skipped.
        log_level: Logging level to set (default: logging.DEBUG).
        console_stream: Stream the console handler writes to. Defaults to
                        ``sys.stdout``. A process whose ``stdout`` carries a
                        machine protocol (e.g. a UCI engine subprocess) must
                        pass ``sys.stderr`` here: any log line on ``stdout``
                        would corrupt that protocol stream for its reader.

    Returns:
        The configured logger instance.

    """
    if console_stream is None:
        console_stream = sys.stdout

    log = logging.getLogger()
    log.setLevel(log_level)
    log.handlers = []

    if log_file_path is None:
        log_file_path = _default_log_path()

    # Console handler with colored formatter, attached first so a failure
    # opening the log file below has somewhere to be reported.
    # Use '\r\n' terminator to ensure cursor returns to column 0 on all terminals.
    # Plain '\n' can cause staircase output when D-Bus/GLib callbacks log from
    # their mainloop thread, as some terminals only interpret '\n' as line feed
    # without carriage return.
    _ch = logging.StreamHandler(console_stream)
    _ch.terminator = "\r\n"
    _ch.setLevel(log_level)
    _ch.setFormatter(
        ColoredFormatter(
            "%(asctime)s.%(msecs)03d %(levelname)s [%(filename)s:%(lineno)d] %(message)s",
            "%Y-%m-%d %H:%M:%S",
            use_colors=console_stream.isatty(),
        )
    )
    log.addHandler(_ch)

    if log_file_path:
        _add_file_handler(log, log_file_path, log_level)

    _line_buffer_stdout(log)

    return log


def _add_file_handler(log: logging.Logger, log_file_path: str, log_level: int) -> None:
    """Attach the rotating debug-log file handler.

    A file that cannot be opened (missing directory, no permission, read-only
    filesystem) is a warning on the console: the board must still start.
    """
    try:
        # Append + rotate (not mode="w"): the log survives restarts and is
        # capped at (DEBUG_LOG_BACKUP_COUNT + 1) * DEBUG_LOG_MAX_BYTES.
        file_handler = RotatingFileHandler(
            log_file_path,
            maxBytes=DEBUG_LOG_MAX_BYTES,
            backupCount=DEBUG_LOG_BACKUP_COUNT,
        )
    except OSError as e:
        log.warning("[Logging] Could not open the debug log %s: %s", log_file_path, e)
        return
    file_handler.setLevel(log_level)
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s.%(msecs)03d %(levelname)-8s [%(filename)s:%(lineno)d] %(message)s",
            "%Y-%m-%d %H:%M:%S",
        )
    )
    log.addHandler(file_handler)


def _line_buffer_stdout(log: logging.Logger) -> None:
    """Make stdout line-buffered so lines printed by several threads do not interleave.

    A closed stdout (``ValueError``) or one whose flush fails (``OSError``) is
    a warning: the console handler may write elsewhere, and output still works.
    """
    if not isinstance(sys.stdout, io.TextIOWrapper):
        return
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (OSError, ValueError) as e:
        log.warning("[Logging] Could not line-buffer stdout: %s", e)


# Automatically configure and export log on module import
log = setup_logging()
