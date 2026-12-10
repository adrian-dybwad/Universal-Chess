# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the RFCOMM pairing manager handles a failing callback and unusual pipes.

The manager drives ``bluetoothctl`` and ``bt-agent`` through pipes. A defect in
the device-detected callback is logged with its traceback and pairing goes on,
and output from a stream ``select.poll`` cannot watch is still read line by line.
"""

import io
from types import SimpleNamespace

import pytest

from universalchess.managers import rfcomm
from universalchess.managers.rfcomm import RfcommManager
from universalchess.tests.log_records import records_carrying

PHONE_ADDRESS = "AA:BB:CC:DD:EE:FF"
PHONE_NAME = "Phone"
# start_pairing confirms a detected device for 3 seconds before reporting success.
CONFIRMATION_SECONDS = 3
# The pairing loop waits this long before its first attempt.
PAIRING_START_DELAY_SECONDS = 2.5


class _Clock:
    """``time`` for the manager: ``sleep`` advances ``time`` instead of waiting."""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Process:
    """A child process whose stdout is ``stdout`` and whose stdin records what is written."""

    def __init__(self, stdout):
        self.stdin = io.BytesIO()
        self.stdout = stdout
        self.stderr = None
        self.written = []
        self.stdin.write = self.written.append

    @staticmethod
    def poll():
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        del timeout


class _Poll:
    """``select.poll`` reporting the agent's stdout readable once."""

    def __init__(self):
        self._ready = [[("stdout", 1)]]

    def register(self, _stream, _events):
        pass

    def poll(self, _timeout_ms):
        return self._ready.pop(0) if self._ready else []


class _Lines:
    """A stdout with no file descriptor, as a test double or wrapper may be."""

    def __init__(self, lines):
        self._lines = list(lines)
        self.closed = False

    def readline(self):
        return self._lines.pop(0) if self._lines else b""

    def close(self):
        self.closed = True


@pytest.fixture
def clock(monkeypatch):
    built = _Clock()
    monkeypatch.setattr(rfcomm, "time", built)
    monkeypatch.setattr(rfcomm, "_process_iter", lambda **_kwargs: [])
    return built


def _launch_as(monkeypatch, processes):
    """Make Popen return ``processes[program]`` for each program's basename."""

    def popen(argv, **_kwargs):
        return processes[argv[0].rsplit("/", 1)[-1]]()

    monkeypatch.setattr(rfcomm.subprocess, "Popen", popen)


def test_a_defect_in_the_device_detected_callback_is_logged_and_pairing_goes_on(
    clock, monkeypatch, caplog
):
    """A device-detected callback that raises is logged with its traceback; pairing completes.

    Why: the callback is application code (the board shows that a phone is
    pairing), and its failure was logged as one line with no traceback.

    How a regression manifests: no record carries the error, or pairing stops
    and returns False instead of confirming the device.
    """
    del clock
    error = RuntimeError("display defect")
    agent = _Process(io.BytesIO(f"Device: {PHONE_ADDRESS}\n".encode()))
    _launch_as(
        monkeypatch,
        {"bt-agent": lambda: agent, "bluetoothctl": lambda: _Process(io.BytesIO())},
    )
    monkeypatch.setattr(rfcomm.select, "poll", _Poll)

    def detected():
        raise error

    paired = RfcommManager().start_pairing(timeout=0, on_device_detected=detected)

    assert paired is True
    assert agent.written[0] == b"yes\n"
    assert len(agent.written) > CONFIRMATION_SECONDS
    assert len(records_carrying(caplog, error)) == 1


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param(
            lambda line: io.BytesIO(line + b"[bluetooth]# \n"), id="file-without-descriptor"
        ),
        pytest.param(lambda line: _Lines([line, b"[bluetooth]# \n"]), id="no-fileno"),
    ],
)
def test_devices_are_read_from_a_stream_poll_cannot_watch(clock, monkeypatch, stdout):
    """Output from a stdout ``select.poll`` cannot register is read line by line.

    Why: registering such a stream raises, and the handler that fell back to
    reading lines caught every exception; it was narrowed to the errors
    registration raises. This guards that narrowing, and the decoding of bytes
    lines that no longer sits in a handler of its own.

    How a regression manifests: listing devices raises, or returns no devices.
    """
    del clock
    line = f"Device {PHONE_ADDRESS} {PHONE_NAME}\n".encode()
    _launch_as(monkeypatch, {"bluetoothctl": lambda: _Process(stdout(line))})

    devices = RfcommManager().get_known_devices()

    assert devices == [{"address": PHONE_ADDRESS, "name": PHONE_NAME}]


def test_a_bluetoothctl_that_cannot_start_is_raised_from_enable(clock, monkeypatch, caplog):
    """A ``bluetoothctl`` that cannot start is raised to the caller, and named in the log.

    Why: the handler was changed from a catch that logged the message to one
    that is marked as an expected condition; this guards that it still logs and
    re-raises.

    How a regression manifests: no error names the failure, or ``enable_bluetooth``
    returns instead of raising.
    """
    del clock
    error = FileNotFoundError(2, "No such file or directory")

    def popen(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(rfcomm.subprocess, "Popen", popen)

    with pytest.raises(FileNotFoundError):
        RfcommManager().enable_bluetooth()

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "bluetoothctl not found" in errors[0].getMessage()


class _StopEvent:
    """A stop event that records each wait and reports a stop on wait number ``stop_on``."""

    def __init__(self, stop_on):
        self._stop_on = stop_on
        self.waits = []

    def clear(self):
        pass

    def set(self):
        pass

    def is_set(self):
        return len(self.waits) >= self._stop_on

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.is_set()


class _InlineThread:
    """A thread that runs its target when started, so its failures reach the test."""

    def __init__(self, target, daemon):
        del daemon
        self._target = target

    def start(self):
        self._target()

    @staticmethod
    def is_alive():
        return False


def _missing(*_args, **_kwargs):
    raise FileNotFoundError(2, "No such file or directory")


@pytest.mark.parametrize(
    ("processes", "named"),
    [
        pytest.param(
            {"bluetoothctl": _missing}, "bluetoothctl not found", id="bluetoothctl-missing"
        ),
        pytest.param(
            {"bluetoothctl": lambda: _Process(io.BytesIO()), "bt-agent": _missing},
            "No such file or directory",
            id="bt-agent-missing",
        ),
    ],
)
def test_the_pairing_loop_waits_and_retries_when_its_tools_cannot_start(
    clock, monkeypatch, caplog, processes, named
):
    """A pairing attempt whose tools cannot start is logged and retried after a pause.

    Why: ``bluetoothctl`` failing to power the adapter raised out of the pairing
    loop and ended its thread, so no phone could pair until a restart; and
    ``bt-agent`` failing to start was retried every 0.1 seconds, launching a
    process and logging an error ten times a second.

    How a regression manifests: starting the loop raises, the wait after the
    failure is shorter than the retry pause, or no warning names the retry.
    """
    del clock
    stop = _StopEvent(stop_on=2)
    monkeypatch.setattr(
        rfcomm, "threading", SimpleNamespace(Event=lambda: stop, Thread=_InlineThread)
    )
    _launch_as(monkeypatch, processes)

    RfcommManager().start_pairing_thread()

    assert stop.waits == [PAIRING_START_DELAY_SECONDS, rfcomm.PAIRING_RETRY_SECONDS]
    retries = [r for r in caplog.records if "retrying" in r.getMessage()]
    assert [r.levelname for r in retries] == ["WARNING"]
    assert named in retries[0].getMessage()
