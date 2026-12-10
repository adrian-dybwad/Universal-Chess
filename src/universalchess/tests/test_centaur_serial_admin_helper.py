# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the pinned uc-centaur-serial-admin root helper.

Translate mode's serial tap used bare ``sudo mv`` / ``stty`` / ``ln`` on
``/dev/ttyS0``. Those tools have no postinst grant, so on a stock board sudo
died with "a terminal is required to read the password", the move-aside never
happened, and the tap failed with "could not open port /dev/ttyS0.real". The
held-BACK exit chord then did nothing because nothing was watching the port.

The postinst grants the service user passwordless sudo on exactly this script.
These tests pin the restore reconciliation (the udev race that can recreate the
UART name between PTY-link removal and the move-back) and the grant wiring.
"""

import os
import stat
import types
from pathlib import Path
from unittest import mock

import pytest

from universalchess.paths import CENTAUR_SERIAL_ADMIN, SCRIPTS_DIR
from universalchess.tests.serial_admin_helper import HELPER_PATH as _HELPER
from universalchess.tests.serial_admin_helper import load_serial_admin_helper

_POSTINST = Path(__file__).resolve().parents[3] / "packaging" / "deb-root" / "DEBIAN" / "postinst"

helper = load_serial_admin_helper()

UART = helper.UART
REAL = helper.REAL


def _node(mode: int, *, dev: int = 1088, uid: int = 0):
    return types.SimpleNamespace(st_mode=mode, st_rdev=dev, st_uid=uid)


def _run_restore(state, targets=None):
    """Drive ``_restore_uart`` against a fake /dev tree. No real UART accessed."""
    targets = targets or {}
    state = dict(state)

    def lstat(path):
        if path in state:
            return state[path]
        raise FileNotFoundError(path)

    with (
        mock.patch.object(helper.os, "lstat", side_effect=lstat),
        mock.patch.object(helper.os, "readlink", side_effect=lambda p: targets[p]),
        mock.patch.object(helper.os, "replace") as replace,
        mock.patch.object(helper.os, "unlink") as unlink,
        mock.patch.dict(os.environ, {"SUDO_UID": "1000"}),
    ):
        rc = helper._restore_uart()
        return rc, replace.call_args_list, unlink.call_args_list


def test_helper_ships_in_the_package_tree():
    """The helper must exist next to the other pinned scripts.

    Why this test exists: postinst chmod +x and the sudoers path both assume
    /opt/universalchess/scripts/uc-centaur-serial-admin. A missing file means
    the .deb never ships it and the grant points at nothing.

    How the regression manifests: the helper is absent from scripts/.
    """
    assert _HELPER.is_file()
    assert Path(CENTAUR_SERIAL_ADMIN).name == _HELPER.name
    assert Path(CENTAUR_SERIAL_ADMIN).parent == Path(SCRIPTS_DIR)


def test_restore_moves_parked_uart_when_dest_absent():
    """No node at /dev/ttyS0: atomically rename .real into place.

    Why this test exists: the common restore path after the PTY link was
    removed. Skipping the replace leaves the board with no UART until reboot.

    How the regression manifests: replace is not called, or unlink runs instead.
    """
    rc, replace, unlink = _run_restore({REAL: _node(stat.S_IFCHR)})
    assert rc == 0
    assert replace == [mock.call(REAL, UART)]
    assert unlink == []


def test_restore_reconciles_duplicate_identical_uart():
    """Same st_rdev under both names: drop the redundant .real alias.

    Why this test exists: udev/devtmpfs can recreate /dev/ttyS0 between PTY-link
    removal and the move-back. Overwriting with os.replace would be wrong when
    both names already point at the same kernel device; unlinking .real is the
    safe reconciliation validated on hardware.

    How the regression manifests: replace clobbers the live node, or the helper
    refuses a same-rdev duplicate and leaves .real stranded.
    """
    rc, replace, unlink = _run_restore(
        {REAL: _node(stat.S_IFCHR, dev=1088), UART: _node(stat.S_IFCHR, dev=1088)}
    )
    assert rc == 0
    assert replace == []
    assert unlink == [mock.call(REAL)]


def test_restore_refuses_mismatched_device_numbers():
    """Different st_rdev under the two names must never remove either.

    Why this test exists: a collision with an unrelated character device must
    fail closed. Deleting .real or replacing would destroy a UART handle.

    How the regression manifests: rc 0 with an unlink or replace.
    """
    rc, replace, unlink = _run_restore(
        {REAL: _node(stat.S_IFCHR, dev=1088), UART: _node(stat.S_IFCHR, dev=1234)}
    )
    assert rc == 4
    assert replace == []
    assert unlink == []


def test_restore_replaces_root_owned_stale_tap_link():
    """A known PTY symlink left behind is atomically replaced by the real UART.

    Why this test exists: teardown can leave the tap's root-owned pts link at
    /dev/ttyS0 while .real still holds the hardware. os.replace onto that link
    restores the board without following the PTY target.

    How the regression manifests: refuse (rc 4) or unlink the wrong path.
    """
    rc, replace, unlink = _run_restore(
        {REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFLNK)},
        {UART: "/dev/pts/21"},
    )
    assert rc == 0
    assert replace == [mock.call(REAL, UART)]
    assert unlink == []


def test_restore_refuses_tap_link_owned_by_someone_else():
    """A user-owned symlink at /dev/ttyS0 is not a tap link.

    Why this test exists: _tap_link requires root ownership. Accepting a
    non-root link would let a local user plant a symlink the helper then
    replaces onto, which is not the tap's contract.

    How the regression manifests: rc 0 with a replace.
    """
    rc, replace, unlink = _run_restore(
        {REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFLNK, uid=1000)},
        {UART: "/dev/pts/21"},
    )
    assert rc == 4
    assert replace == []
    assert unlink == []


def test_restore_refuses_unrelated_symlink_target():
    """A root symlink that does not point at /dev/pts/N is refused.

    Why this test exists: only the tap's PTY pattern is safe to replace. A link
    to another device node must fail closed.

    How the regression manifests: replace runs on a non-pts target.
    """
    rc, replace, unlink = _run_restore(
        {REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFLNK)},
        {UART: "/dev/ttyAMA0"},
    )
    assert rc == 4
    assert replace == []
    assert unlink == []


def test_restore_refuses_regular_file_at_uart():
    """A regular file at /dev/ttyS0 must not be overwritten.

    Why this test exists: fail closed on unexpected node types so a botched
    /dev never loses the parked UART.

    How the regression manifests: rc 0 with replace.
    """
    rc, replace, unlink = _run_restore({REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFREG)})
    assert rc == 4
    assert replace == []
    assert unlink == []


def test_restore_is_idempotent_when_already_restored():
    """No .real and a live UART character device: success, no mutation.

    Why this test exists: a second restore (or heal after a completed restore)
    must not error just because .real is already gone.

    How the regression manifests: rc 4 when the board is already healthy.
    """
    rc, replace, unlink = _run_restore({UART: _node(stat.S_IFCHR)})
    assert rc == 0
    assert replace == []
    assert unlink == []


def test_restore_fails_when_neither_name_exists():
    """Nothing at UART or .real: refuse rather than claim success.

    Why this test exists: both names missing means the board has no UART handle
    this helper can recover; pretending success hides that from the caller.

    How the regression manifests: rc 0 with an empty tree.
    """
    rc, replace, unlink = _run_restore({})
    assert rc == 4
    assert replace == []
    assert unlink == []


def test_remove_tap_link_refuses_when_uart_is_not_a_tap_symlink():
    """rm -f /dev/ttyS0 must not delete a real character device.

    Why this test exists: without the tap-link check, restore's rm step could
    remove the live UART when .real somehow exists beside it.

    How the regression manifests: unlink is called on a character device.
    """
    state = {REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFCHR)}

    def fake_stat(path):
        if path in state:
            return state[path]
        raise FileNotFoundError(path)

    with (
        mock.patch.object(helper.os, "lstat", side_effect=fake_stat),
        mock.patch.object(helper.os, "unlink") as unlink,
    ):
        assert helper._remove_tap_link() == 4
        unlink.assert_not_called()


def test_remove_tap_link_unlinks_root_pty_symlink_when_real_parked():
    """A genuine tap link is removed only while .real holds the UART.

    Why this test exists: the rm step of restore must clear the PTY stand-in
    before the move-back. Without .real present the helper must refuse.

    How the regression manifests: unlink skipped, or allowed without .real.
    """
    state = {REAL: _node(stat.S_IFCHR), UART: _node(stat.S_IFLNK)}

    def fake_stat(path):
        if path in state:
            return state[path]
        raise FileNotFoundError(path)

    with (
        mock.patch.object(helper.os, "lstat", side_effect=fake_stat),
        mock.patch.object(helper.os, "readlink", return_value="/dev/pts/2"),
        mock.patch.object(helper.os, "unlink") as unlink,
    ):
        assert helper._remove_tap_link() == 0
        unlink.assert_called_once_with(UART)


def test_main_rejects_unwhitelisted_operations():
    """Anything outside the SerialTap command set exits 2 before acting.

    Why this test exists: the whitelist is the sudoers boundary. A catch-all
    would turn the grant into arbitrary root over /dev.

    How the regression manifests: exit 0 for ``rm -rf /dev``.
    """
    with (
        mock.patch.object(helper.os, "geteuid", return_value=0),
        mock.patch.dict(os.environ, {"SUDO_USER": "pi"}),
    ):
        assert helper.main(["rm", "-rf", "/dev"]) == 2


@pytest.mark.parametrize(
    "path",
    [pytest.param(REAL, id="parked-uart"), pytest.param("/dev/pts/7", id="caller-pty")],
)
def test_main_refuses_to_make_a_serial_node_world_writable(path):
    """``chmod 666`` is refused on the parked UART and on the caller's own PTY.

    Why this test exists: the tap made both nodes mode 666. ``mv`` keeps the
    mode, so after restore ``/dev/ttyS0`` stayed world-writable until reboot
    and any local user could write to the board's MCU link. The tap no longer
    needs the step, so the root helper must not grant it.

    How the regression manifests: exit code other than 2, or the chmod runs.
    """
    with (
        mock.patch.object(helper.os, "geteuid", return_value=0),
        mock.patch.dict(os.environ, {"SUDO_USER": "pi", "SUDO_UID": "1000"}),
        mock.patch.object(helper, "valid_caller_pty", return_value=True),
        mock.patch.object(helper.os, "lstat", return_value=_node(stat.S_IFCHR)),
        mock.patch.object(helper.subprocess, "run") as run,
    ):
        assert helper.main(["chmod", "666", path]) == 2
    run.assert_not_called()


def test_postinst_grants_passwordless_sudo_to_the_helper():
    """The postinst must install a NOPASSWD grant pinned to this helper.

    Why this test exists: without the grant the tap's privileged steps are
    denied on a stock board -- the failure this helper exists to fix. Pinned to
    PRIMARY_USER and to the helper path so it is not a general mv/stty grant.

    How the regression manifests: stanza missing, or widened to bare mv/stty.
    """
    text = _POSTINST.read_text()
    assert 'CENTAUR_SERIAL_HELPER="${DGTCM_PATH}/scripts/uc-centaur-serial-admin"' in text
    assert "/etc/sudoers.d/universal-chess-centaur-serial" in text
    assert "$PRIMARY_USER ALL=(root) NOPASSWD: $CENTAUR_SERIAL_HELPER" in text
    for tool in ("mv", "stty", "ln", "fuser", "chmod"):
        assert f"NOPASSWD: {tool}" not in text
        assert f"NOPASSWD: /usr/bin/{tool}" not in text


def test_postinst_validates_the_grant_before_it_takes_effect():
    """The drop-in must be syntax-checked with visudo and removed if invalid.

    Why this test exists: a malformed file in /etc/sudoers.d can break sudo for
    the whole system. Every other Universal Chess drop-in validates and removes
    itself on failure; this one must too.

    How the regression manifests: omitting the visudo check lets a malformed
    grant persist.
    """
    text = _POSTINST.read_text()
    marker = "Configuring sudoers for Original Centaur serial tap"
    assert marker in text, "centaur-serial sudoers stanza missing from postinst"
    start = text.index(marker)
    end = text.index('\necho -e "::: ', start)
    block = text[start:end]
    assert "visudo -cf" in block
    assert "rm -f" in block


def test_default_run_cmd_routes_through_the_pinned_helper():
    """``_default_run_cmd`` must invoke the helper with ``sudo -n``, not bare tools.

    Why this test exists: SerialTap still expresses the device-node steps as
    plain argv (``mv``, ``stty``, …); the privilege boundary is the default
    runner rewriting those onto the helper. If it goes back to ``sudo mv``, the
    tap fails on every stock board again.

    How the regression manifests: argv names mv/stty under sudo without the
    helper path, or drops -n.
    """
    from universalchess.services.centaur_serial import relay

    source = Path(relay.__file__).read_text()
    assert "CENTAUR_SERIAL_ADMIN" in source
    assert '"sudo", "-n", CENTAUR_SERIAL_ADMIN' in source or (
        "'sudo', '-n', CENTAUR_SERIAL_ADMIN" in source
    )
