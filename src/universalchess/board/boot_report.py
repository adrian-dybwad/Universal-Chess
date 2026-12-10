# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Record how the previous session ended, before any hardware is touched.

The DGT controller is the board's power manager: sleeping it cuts power to the
Pi, and it can do so before the filesystem has finished unmounting. The evidence
of that is written to the OS logs at the next boot and nowhere else, so this
audit reads them at the very start of startup -- before the controller is
initialised, because initialising it is what eventually removes the power again.

The verdict is module state rather than a return value because the consumer is
far away in time: the About screen shows the warning whenever the user opens it,
long after the audit ran. It lives here rather than on the entry point so that
reading it costs an import of this module, not an import of ``main`` (which
boots the board as a side effect of being imported).

Everything else the audit collects is written to the log for a human reading a
support bundle. Only filesystem errors set the verdict, and only real errors:
"orphan cleanup on readonly fs" appears on every healthy boot, cleaning up files
that were open when the previous session ended, so treating it as damage would
show the warning permanently and train the user to ignore it.
"""

import logging
import subprocess  # nosec B404 - used only for fixed, trusted system tools below

from universalchess.board.logging import log
from universalchess.utils.holders import Cell

_shutdown_was_incomplete: Cell[bool] = Cell(initial=False)


def shutdown_was_incomplete() -> bool:
    """Return whether the previous session ended with filesystem damage.

    False until :func:`audit_previous_shutdown` has run and found evidence, so a
    process that never audits (a widget preview, the web service) reports a
    clean board rather than accusing one on no evidence.
    """
    return _shutdown_was_incomplete.get()


def reset() -> None:
    """Clear the verdict. For tests; the audit is a once-per-boot reading."""
    _shutdown_was_incomplete.set(False)


def audit_previous_shutdown() -> bool:
    """Log every OS-level indicator of how the previous session ended.

    Captures whether the previous shutdown was clean or power was removed
    unexpectedly (typically the controller's sleep command cutting power before
    the Pi finished shutting down). Checks, in order: filesystem recovery
    messages in dmesg, the recent boot list, shutdown/reboot history from wtmp,
    and the previous boot's final journal messages.

    A tool that cannot be run is logged and skipped: an unreadable log is not
    evidence of damage. Any other failure is logged with its traceback and ends
    the audit without raising, because it runs first at boot and only feeds the
    About screen.

    Returns:
        Whether filesystem errors were found, which is also recorded for
        :func:`shutdown_was_incomplete`.

    """
    log.info("=" * 70)
    log.info("[Startup] PREVIOUS SHUTDOWN ANALYSIS - Checking OS indicators")
    log.info("=" * 70)

    try:
        if _dmesg_shows_filesystem_errors():
            _shutdown_was_incomplete.set(True)
        _log_recent_boots()
        _log_shutdown_history()
        _log_previous_boot_ending()
    except Exception:
        # Boundary: diagnostics run before the board starts; boot must go on.
        log.exception("[Startup] Previous shutdown analysis failed")

    log.info("=" * 70)
    log.info("[Startup] PREVIOUS SHUTDOWN ANALYSIS COMPLETE")
    log.info("=" * 70)

    return _shutdown_was_incomplete.get()


def _run_probe(
    argv: list[str], timeout_seconds: int, failure_level: int
) -> subprocess.CompletedProcess | None:
    """Run one diagnostic tool, or return None when it cannot be run.

    A missing tool, a refused exec, or a timeout is logged at ``failure_level``
    without a traceback; those are conditions of the system, not defects.
    """
    try:
        # Fixed, trusted system tools and the service runs with a controlled
        # PATH; the partial-path / no-shell findings are accepted.
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            argv, capture_output=True, text=True, timeout=timeout_seconds, check=False
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.log(failure_level, "[Startup] Could not run %s: %s", " ".join(argv), e)
        return None


def _dmesg_shows_filesystem_errors() -> bool:
    """Log and report filesystem ERROR messages in dmesg (not routine cleanup)."""
    result = _run_probe(["dmesg"], 5, logging.WARNING)
    if result is None or result.returncode != 0:
        return False
    error_indicators = []
    for line in result.stdout.split("\n"):
        line_lower = line.lower()
        # Actual errors that indicate problems
        if "ext4-fs error" in line_lower or "ext4_error" in line_lower or "unclean" in line_lower:
            error_indicators.append(line.strip())
        elif "recovering journal" in line_lower:
            # Journal recovery with actual data loss indication
            error_indicators.append(line.strip())
    if not error_indicators:
        log.info("[Startup] DMESG: No filesystem errors found (clean)")
        return False
    log.warning("[Startup] DMESG: Filesystem errors detected (possible unclean shutdown):")
    for indicator in error_indicators[:10]:
        log.warning(f"[Startup] DMESG:   {indicator}")
    return True


def _log_recent_boots() -> None:
    """Log the journal's recent boot list."""
    result = _run_probe(["journalctl", "--list-boots", "-n", "5"], 5, logging.DEBUG)
    if result is None or result.returncode != 0:
        return
    log.info("[Startup] JOURNALCTL: Recent boots:")
    for line in result.stdout.strip().split("\n")[:5]:
        if line.strip():
            log.info(f"[Startup] JOURNALCTL:   {line.strip()}")


def _log_shutdown_history() -> None:
    """Log shutdown/reboot/crash entries from ``last -x``."""
    result = _run_probe(["last", "-x", "-n", "10"], 5, logging.DEBUG)
    if result is None or result.returncode != 0:
        return
    log.info("[Startup] LAST -x: Recent shutdown/reboot entries:")
    for line in result.stdout.strip().split("\n")[:10]:
        if line.strip() and (
            "shutdown" in line.lower() or "reboot" in line.lower() or "crash" in line.lower()
        ):
            log.info(f"[Startup] LAST:   {line.strip()}")


def _log_previous_boot_ending() -> None:
    """Log the previous boot's final journal messages and whether it shut down cleanly."""
    result = _run_probe(["journalctl", "-b", "-1", "-n", "20", "--no-pager"], 10, logging.DEBUG)
    if result is None:
        return
    if result.returncode != 0 or not result.stdout.strip():
        log.info(
            "[Startup] JOURNALCTL: No previous boot journal available (first boot or journal rotated)"
        )
        return
    log.info("[Startup] JOURNALCTL: Last 20 messages from PREVIOUS boot:")
    for line in result.stdout.strip().split("\n"):
        if line.strip():
            log.info(f"[Startup] PREV_BOOT:   {line.strip()}")

    # Check if it reached Power-Off target (clean shutdown)
    if "Reached target Power-Off" in result.stdout or "Reached target Reboot" in result.stdout:
        log.info(
            "[Startup] PREV_BOOT: Previous boot reached Power-Off/Reboot target (CLEAN shutdown)"
        )
    elif "Stopping" in result.stdout and "systemd" in result.stdout.lower():
        log.info("[Startup] PREV_BOOT: Previous boot was in shutdown sequence")
    else:
        log.warning("[Startup] PREV_BOOT: No Power-Off target reached - possible abrupt power loss")
