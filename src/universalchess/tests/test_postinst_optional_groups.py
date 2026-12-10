# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""postinst must not fail when Pi-only groups are absent.

Why these tests exist:
    Raspberry Pi OS ships a ``gpio`` group (and often ``kmem``) that the
    e-paper stack is added to. Armbian on the Orange Pi Zero 2W has neither;
    ``usermod -aG gpio`` exits 6 under ``set -e`` and leaves the package
    unpacked but unconfigured. The helper must skip missing groups so
    Bluetooth/input grants still apply.

How a regression manifests:
    Installing the .deb on Armbian stops at ``usermod: group 'gpio' does
    not exist`` and ``dpkg --configure`` never finishes.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

import universalchess.services.update_service as um

POSTINST = (
    Path(um.__file__).resolve().parent.parent.parent.parent
    / "packaging"
    / "deb-root"
    / "DEBIAN"
    / "postinst"
)

HELPER = "add_primary_user_to_group_if_present"


def _run_helper(
    tmp_path: Path, present: set[str], group: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    text = POSTINST.read_text()
    match = re.search(rf"(?sm)^{HELPER}\(\) \{{.*?^}}", text)
    assert match, f"{HELPER} not found in postinst"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "usermod.log"
    present_list = " ".join(sorted(present))
    getent = bindir / "getent"
    getent.write_text(
        f'#!/bin/sh\nfor g in {present_list}; do [ "$2" = "$g" ] && exit 0; done\nexit 2\n'
    )
    getent.chmod(0o755)
    usermod = bindir / "usermod"
    usermod.write_text(f"#!/bin/sh\necho \"$*\" >> '{log}'\n")
    usermod.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:{env['PATH']}"
    proc = subprocess.run(  # noqa: S603
        [
            "/bin/sh",
            "-c",
            f'PRIMARY_USER=pa\n{match.group(0)}\n{HELPER} "$1"',
            "sh",
            group,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    return proc, log


def test_missing_gpio_group_is_skipped_without_failing(tmp_path):
    # Why: measured on orangepizero2w — no gpio group. Manifests as
    # usermod exit 6 aborting postinst.
    proc, log = _run_helper(tmp_path, present={"input"}, group="gpio")
    assert proc.returncode == 0, proc.stderr
    assert not log.exists() or "gpio" not in log.read_text()


@pytest.mark.parametrize(
    "group",
    [
        pytest.param("gpio", id="gpio-epaper"),
        pytest.param("spi", id="spi-epaper"),
        pytest.param("kmem", id="kmem-epaper"),
        pytest.param("bluetooth", id="bluetooth-advertise"),
        pytest.param("input", id="input-hid-keyboard"),
        pytest.param("dialout", id="dialout-board-uart"),
    ],
)
def test_postinst_grants_the_service_user_each_device_group(group):
    """The service user joins every group that owns a device it opens.

    Why this test exists: the board UART (``/dev/ttyS0``) is ``root:dialout``.
    The postinst never added the service user to ``dialout``, relying on
    Raspberry Pi OS putting its first user there, so a UID 1000 account
    outside ``dialout`` could not open the board at all.

    How a regression manifests: the group's grant line is missing from
    postinst, so the service cannot open that group's devices.
    """
    assert re.search(rf"(?m)^{HELPER} {group}$", POSTINST.read_text())


def test_present_group_still_adds_the_primary_user(tmp_path):
    # Why: Pi boards still need gpio membership. Manifests as skipping
    # usermod even when the group exists.
    proc, log = _run_helper(tmp_path, present={"gpio"}, group="gpio")
    assert proc.returncode == 0, proc.stderr
    assert log.exists()
    assert "gpio" in log.read_text()
    assert "pa" in log.read_text()
