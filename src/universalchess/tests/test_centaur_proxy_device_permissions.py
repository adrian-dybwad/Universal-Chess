"""Tests for how the Centaur serial dev proxy grants and returns the real UART.

The proxy moves ``/dev/ttyS0`` aside and opens it as the login user. It used to
``chmod 666`` the device and never put the mode back, so the board's UART stayed
readable and writable by every local user after the proxy exited.
"""

import importlib.util
import stat
import sys
import types
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
PROXY = REPO_ROOT / "tools" / "dev-tools" / "proxies" / "centaur.py"
DEVICE = "/dev/ttyS0.real"
ORIGINAL_UID = 0
ORIGINAL_GID = 5
ORIGINAL_MODE = 0o620
PROXY_UID = 1000


@pytest.fixture
def proxy(monkeypatch):
    """Load the proxy script with pyserial stubbed and sudo commands recorded."""
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    spec = importlib.util.spec_from_file_location("centaur_dev_proxy", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    commands = []
    monkeypatch.setattr(module, "run_command", lambda cmd, **_kwargs: commands.append(cmd))
    monkeypatch.setattr(module.os, "getuid", lambda: PROXY_UID)
    monkeypatch.setattr(
        module.os,
        "stat",
        lambda _path: types.SimpleNamespace(
            st_uid=ORIGINAL_UID,
            st_gid=ORIGINAL_GID,
            st_mode=stat.S_IFCHR | ORIGINAL_MODE,
        ),
    )
    module.recorded_commands = commands
    return module


def test_take_device_grants_only_the_proxy_user_and_remembers_the_original(proxy):
    """Taking the device makes it owner-only for the proxy's user.

    Why this test exists: the proxy must open the UART after getty releases it,
    without opening it to every other local user as ``chmod 666`` did.

    How a regression manifests: a ``chmod`` other than 600 appears, the chown
    names a different user, or the returned original owner and mode are wrong,
    so the restore step puts back the wrong values.
    """
    original = proxy.take_device(DEVICE)

    assert proxy.recorded_commands == [
        ["sudo", "chown", str(PROXY_UID), DEVICE],
        ["sudo", "chmod", "600", DEVICE],
    ]
    assert (original.uid, original.gid, original.mode) == (
        ORIGINAL_UID,
        ORIGINAL_GID,
        ORIGINAL_MODE,
    )


def test_return_device_restores_the_original_owner_and_mode(proxy):
    """Returning the device puts back exactly the owner, group and mode it had.

    Why this test exists: without a restore, the device keeps the proxy's
    permissions until the next reboot, and the Centaur software or getty that
    expects the original group can no longer open it.

    How a regression manifests: no chown or chmod is issued, the group is
    dropped from the chown, or the mode is written in decimal instead of octal
    (``400`` instead of ``620``).
    """
    original = proxy.take_device(DEVICE)
    proxy.recorded_commands.clear()

    proxy.return_device("/dev/ttyS0", original)

    assert proxy.recorded_commands == [
        ["sudo", "chown", f"{ORIGINAL_UID}:{ORIGINAL_GID}", "/dev/ttyS0"],
        ["sudo", "chmod", "620", "/dev/ttyS0"],
    ]
