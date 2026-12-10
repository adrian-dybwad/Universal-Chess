# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the previous-shutdown audit (``board/boot_report.py``).

Why this module exists
----------------------
The DGT controller is the board's power manager: sleeping it cuts power to the
Pi, and it can do so before the filesystem has finished unmounting. The only
evidence left behind is in the OS logs at the next boot, so the audit reads them
before anything touches the hardware, and the About screen reports the verdict.

The flag used to be ``main.incomplete_shutdown``, which meant the About widget
imported the entry point at render time to read it -- the one runtime import of
``main`` anywhere in the codebase, and one that boots the board as a side effect
of the import. These tests pin the behaviour in its own module so that import
could be removed.

Each test states the regression it guards and how it would surface.
"""

import subprocess  # nosec B404 - only TimeoutExpired, for a fake run
from unittest.mock import MagicMock

import pytest

from universalchess.board import boot_report
from universalchess.i18n import t
from universalchess.menus import about_menu
from universalchess.tests.log_records import records_carrying

# A real ext4 error line, and the routine cleanup line that looks like one.
EXT4_ERROR = "[   3.221] EXT4-fs error (device mmcblk0p2): ext4_lookup:1602: inode #12"
ORPHAN_CLEANUP = "[   3.100] EXT4-fs (mmcblk0p2): orphan cleanup on readonly fs"
CLEAN_BOOT = "[   3.100] EXT4-fs (mmcblk0p2): mounted filesystem with ordered data mode"


@pytest.fixture(autouse=True)
def reset_flag():
    """Clear the verdict between tests; it is module state by design."""
    boot_report.reset()
    yield
    boot_report.reset()


def _dmesg(*lines, returncode=0):
    """Return a fake ``subprocess.run`` that answers dmesg and nothing else."""

    def run(cmd, **_kwargs):
        if cmd and cmd[0] == "dmesg":
            return MagicMock(returncode=returncode, stdout="\n".join(lines))
        # Every other probe in the audit is logging only.
        return MagicMock(returncode=1, stdout="")

    return run


def test_the_verdict_is_clean_before_the_audit_has_run():
    """Nothing is reported incomplete until the audit actually reads the logs.

    Why: the About screen may be opened on a board where the audit was skipped
    (a widget preview, or a process that never boots). A regression defaulting
    the flag to True would accuse every such board of an unclean shutdown.
    """
    assert boot_report.shutdown_was_incomplete() is False


def test_filesystem_errors_in_dmesg_report_an_incomplete_shutdown(monkeypatch):
    """An ext4 error marks the previous shutdown incomplete.

    Why: this is the whole point of the audit -- the controller cut power with
    the filesystem still mounted read-write. How a regression manifests: the
    About screen stays silent after a power loss that damaged the filesystem.
    """
    monkeypatch.setattr(boot_report.subprocess, "run", _dmesg(CLEAN_BOOT, EXT4_ERROR))

    boot_report.audit_previous_shutdown()

    assert boot_report.shutdown_was_incomplete() is True


def test_routine_orphan_cleanup_is_not_an_incomplete_shutdown(monkeypatch):
    """Orphan cleanup on a read-only filesystem is normal and must not warn.

    Why: that line appears on every healthy boot, cleaning up files that were
    open when the previous session ended. Treating it as damage would show the
    warning permanently, which trains the user to ignore it. How a regression
    manifests: a clean boot reports an incomplete shutdown.
    """
    monkeypatch.setattr(boot_report.subprocess, "run", _dmesg(ORPHAN_CLEANUP, CLEAN_BOOT))

    boot_report.audit_previous_shutdown()

    assert boot_report.shutdown_was_incomplete() is False


def test_an_unreadable_dmesg_leaves_the_verdict_clean(monkeypatch):
    """A dmesg that cannot be run is not evidence of damage.

    Why: the audit runs before anything else at boot, so it must never raise
    (that would abort startup) and must not guess. How a regression manifests:
    startup dies on a system without dmesg, or every such board claims an
    unclean shutdown on no evidence at all.
    """

    def explode(*_args, **_kwargs):
        raise OSError("dmesg: not found")

    monkeypatch.setattr(boot_report.subprocess, "run", explode)

    boot_report.audit_previous_shutdown()

    assert boot_report.shutdown_was_incomplete() is False


class _DefectError(Exception):
    """A defect in the audit, not a tool that cannot be run."""


def _failing_for(tool, error):
    """Return a fake ``subprocess.run`` that raises ``error`` for ``tool``, recording every call."""
    calls = []

    def run(cmd, **_kwargs):
        calls.append(cmd[0])
        if cmd[0] == tool:
            raise error
        return MagicMock(returncode=0, stdout="")

    run.calls = calls
    return run


PROBE_TOOLS = ["dmesg", "journalctl", "journalctl", "last"]

UNRUNNABLE = [
    pytest.param(FileNotFoundError(2, "No such file or directory"), id="missing"),
    pytest.param(PermissionError(13, "Permission denied"), id="refused"),
    pytest.param(subprocess.TimeoutExpired("tool", 5), id="timeout"),
]


@pytest.mark.parametrize("tool", sorted(set(PROBE_TOOLS)))
@pytest.mark.parametrize("error", UNRUNNABLE)
def test_a_tool_that_cannot_run_is_logged_without_a_traceback_and_the_rest_still_run(
    monkeypatch, caplog, tool, error
):
    """A diagnostic tool that cannot be run leaves the remaining probes running.

    Why: the probes were narrowed from catching every exception to the errors
    starting a process raises; this guards that narrowing for each tool.

    How a regression manifests: the audit raises, a probe is skipped, or a
    record carries a traceback for an ordinary missing tool.
    """
    run = _failing_for(tool, error)
    monkeypatch.setattr(boot_report.subprocess, "run", run)

    assert boot_report.audit_previous_shutdown() is False

    assert sorted(run.calls) == sorted(PROBE_TOOLS)
    assert [r for r in caplog.records if r.exc_info] == []


def test_a_dmesg_that_cannot_run_is_a_warning(monkeypatch, caplog):
    """dmesg failing to run is one warning, not an error.

    Why: it was logged as an error, though an unreadable log is an expected
    condition on a board without the tool and not evidence of damage.

    How a regression manifests: an error record, or no warning naming dmesg.
    """
    monkeypatch.setattr(
        boot_report.subprocess, "run", _failing_for("dmesg", FileNotFoundError(2, "missing"))
    )

    boot_report.audit_previous_shutdown()

    assert [r for r in caplog.records if r.levelname == "ERROR"] == []
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "dmesg" in warnings[0]


def test_a_defect_in_the_audit_is_logged_with_its_traceback_and_boot_goes_on(monkeypatch, caplog):
    """A defect in the audit is logged with its traceback instead of aborting boot.

    Why: the audit runs first at boot and only feeds the About screen; the
    probes caught every exception, so a defect was one line with no traceback.

    How a regression manifests: the audit raises (startup aborts), or no
    record carries the error.
    """
    error = _DefectError("audit defect")
    monkeypatch.setattr(boot_report.subprocess, "run", _failing_for("dmesg", error))

    assert boot_report.audit_previous_shutdown() is False

    assert len(records_carrying(caplog, error)) == 1


def test_the_info_screen_warns_only_when_the_audit_found_damage(monkeypatch):
    """The System Info readout reports the verdict, and only when there is one.

    Why: the verdict is written at boot and read much later, by a screen in
    another package. It used to be read by importing the entry point mid-render
    -- which boots the board -- from a full-screen widget that lost its only
    caller when the Support QR button was removed, so the warning had not
    reached a user in months. How a regression manifests: the Info readout is
    missing the warning after a power cut, or shows it on every healthy board.
    """
    from universalchess.app import board_app

    # The OS reads are pinned so the two readouts differ only by the verdict.
    monkeypatch.setattr(board_app, "_get_installed_version", lambda: "2.0.0")
    monkeypatch.setattr(about_menu, "read_system_info_safely", lambda _log: None)
    monkeypatch.setattr(about_menu, "read_hardware_info_safely", lambda _log: None)
    monkeypatch.setattr(about_menu, "read_wireless_capability_safely", lambda _log: None)

    monkeypatch.setattr(boot_report, "shutdown_was_incomplete", lambda: False)
    clean = board_app._system_info_fields()

    monkeypatch.setattr(boot_report, "shutdown_was_incomplete", lambda: True)
    damaged = board_app._system_info_fields()

    warning = ("", t("about.incomplete_shutdown"))
    assert warning not in clean
    assert damaged == [warning, *clean]
