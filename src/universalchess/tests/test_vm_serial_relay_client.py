"""Tests for how the VM serial relay client points ``/dev/serial0`` at its PTY.

The client moves the VM's ``/dev/serial0`` aside and links it to a socat PTY so
the Centaur software talks to the relay. It used to report the link as created
whatever ``sudo ln`` returned, and its Ctrl-C handler exited before the cleanup
ran, so ``/dev/serial0`` was left pointing at a dead PTY with the original node
stranded at ``/dev/serial0.backup``.
"""

import importlib.util
import signal
import subprocess  # nosec B404 - only CompletedProcess is used, to fake results
import sys
import types
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
CLIENT = REPO_ROOT / "scripts" / "vm-setup" / "serial_relay_client.py"
VIRTUAL_PORT = "/tmp/vm_serial"  # noqa: S108 - the client's fixed PTY path, never created here
SERIAL0 = "/dev/serial0"
BACKUP = "/dev/serial0.backup"
LINK_FAILURE = "ln: failed to create symbolic link '/dev/serial0': Permission denied"


class _FakeRun:
    """Records each argv and fails the ones whose first two words are listed."""

    def __init__(self, failing=()):
        self.commands = []
        self._failing = set(failing)

    def __call__(self, argv, **_kwargs):
        self.commands.append(argv)
        failed = tuple(argv[:2]) in self._failing
        return subprocess.CompletedProcess(
            argv, 1 if failed else 0, stdout="", stderr=LINK_FAILURE if failed else ""
        )


@pytest.fixture
def client(monkeypatch):
    """Load the client with pyserial stubbed and a fake filesystem view of /dev."""
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    spec = importlib.util.spec_from_file_location("vm_serial_relay_client", CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    module.present_paths = set()
    module.symlinks = {}
    monkeypatch.setattr(
        module.os.path, "lexists", lambda p: p in module.present_paths or p in module.symlinks
    )
    monkeypatch.setattr(module.os.path, "islink", lambda p: p in module.symlinks)
    monkeypatch.setattr(module.os, "readlink", lambda p: module.symlinks[p])
    return module


def test_link_moves_the_original_aside_and_reports_success(client):
    """A working link moves the existing node aside first, then links it.

    Why this test exists: the original node must be kept so it can be put back.

    How a regression manifests: no mv before the ln (the original is replaced
    and lost), or a False return for a link that was created.
    """
    client.present_paths.add(SERIAL0)
    run = _FakeRun()

    assert client.link_serial0(VIRTUAL_PORT, run=run) is True
    assert run.commands == [
        ["sudo", "mv", SERIAL0, BACKUP],
        ["sudo", "ln", "-sf", VIRTUAL_PORT, SERIAL0],
    ]


def test_link_failure_is_reported_not_announced_as_created(client, capsys):
    """A failed ``sudo ln`` returns False and says why.

    Why this test exists: without the link, the Centaur software opens no relay
    at all, so continuing would relay traffic nobody reads while claiming the
    link exists.

    How a regression manifests: a True return, or the output says the link was
    created, or omits ln's own error text.
    """
    run = _FakeRun(failing={("sudo", "ln")})

    assert client.link_serial0(VIRTUAL_PORT, run=run) is False
    out = capsys.readouterr().out
    assert LINK_FAILURE in out
    assert "Linked" not in out


@pytest.mark.parametrize(
    ("backup_exists", "link_target", "expected"),
    [
        pytest.param(True, VIRTUAL_PORT, [["sudo", "mv", "-f", BACKUP, SERIAL0]], id="backup"),
        pytest.param(False, VIRTUAL_PORT, [["sudo", "rm", "-f", SERIAL0]], id="own-link-only"),
        pytest.param(False, "/dev/ttyAMA0", [], id="someone-elses-link"),
        pytest.param(False, None, [], id="nothing-there"),
    ],
)
def test_restore_puts_back_only_what_the_client_changed(
    client, backup_exists, link_target, expected
):
    """Restoring returns the original node, or removes only the client's own link.

    Why this test exists: the restore runs as root on the VM. Removing a
    ``/dev/serial0`` the client did not create would delete a real device link.

    How a regression manifests: the backup is not moved back, the client's
    dangling link is left in place, or a link to another target is removed.
    """
    if backup_exists:
        client.present_paths.add(BACKUP)
    if link_target is not None:
        client.symlinks[SERIAL0] = link_target
    run = _FakeRun()

    client.restore_serial0(VIRTUAL_PORT, run=run)

    assert run.commands == expected


def test_signal_handler_stops_the_loop_instead_of_exiting(client):
    """Ctrl-C ends the relay loop so the shutdown path runs.

    Why this test exists: the handler called ``sys.exit`` itself, so the
    cleanup after the loop never ran on Ctrl-C or SIGTERM, the only ways the
    client is stopped.

    How a regression manifests: SystemExit is raised, or ``running`` stays True.
    """
    relay = client.RelayClient()

    relay.handle_signal(signal.SIGINT, None)

    assert relay.running is False


class _FakeSocat:
    """Records the stop calls; ``ignores_terminate`` makes ``wait`` time out."""

    def __init__(self, ignores_terminate=False):
        self.calls = []
        self._ignores_terminate = ignores_terminate

    def terminate(self):
        self.calls.append("terminate")

    def wait(self, timeout=None):
        self.calls.append("wait")
        if self._ignores_terminate and "kill" not in self.calls:
            raise subprocess.TimeoutExpired("socat", timeout)
        return 0

    def kill(self):
        self.calls.append("kill")


def test_shutdown_stops_its_own_socat_and_restores_serial0(client):
    """Shutdown stops the socat this run started and puts ``/dev/serial0`` back.

    Why this test exists: shutdown stopped socat with ``pkill -f`` on a
    command-line pattern, which signals every matching process on the VM, not
    only the one this client started.

    How a regression manifests: a pkill appears among the commands, the socat
    process is not terminated, or the original ``/dev/serial0`` is not moved
    back.
    """
    socat = _FakeSocat()
    relay = client.RelayClient()
    relay.socat_process = socat
    relay.serial0_touched = True
    client.present_paths.add(BACKUP)
    run = _FakeRun()

    relay.shutdown(VIRTUAL_PORT, run=run)

    assert socat.calls == ["terminate", "wait"]
    assert relay.socat_process is None
    assert run.commands == [["sudo", "mv", "-f", BACKUP, SERIAL0]]


def test_stop_socat_kills_a_process_that_ignores_terminate(client):
    """A socat that outlives SIGTERM is killed, so shutdown always finishes.

    Why this test exists: an unbounded wait would hang the client on exit.

    How a regression manifests: TimeoutExpired escapes, or no kill is sent.
    """
    socat = _FakeSocat(ignores_terminate=True)

    client.stop_socat(socat)

    assert socat.calls == ["terminate", "wait", "kill", "wait"]


def test_setup_stops_socat_when_the_port_never_appears(client, monkeypatch):
    """A socat that creates no PTY is stopped before setup reports failure.

    Why this test exists: ``main`` returns as soon as setup fails, so a socat
    left running here was never stopped.

    How a regression manifests: the socat process is not terminated, or a
    process is still recorded for a later shutdown to act on.
    """
    socat = _FakeSocat()
    monkeypatch.setattr(client.subprocess, "Popen", lambda _argv: socat)
    monkeypatch.setattr(client.subprocess, "run", _FakeRun())
    monkeypatch.setattr(client.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(client.os.path, "exists", lambda _path: False)
    relay = client.RelayClient()

    assert relay.setup_virtual_serial() is None
    assert socat.calls == ["terminate", "wait"]
    assert relay.socat_process is None
