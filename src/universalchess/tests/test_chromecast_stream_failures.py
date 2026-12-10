# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How a Chromecast stream reports failures connecting, monitoring, and loading.

Each device has a thread that connects, streams, and reconnects. A device that
refuses or drops the connection is an expected condition and a warning; a
defect in the loop was logged the same way, as one error line with no
traceback, and a defect while checking the media status was a debug line that
repeated every poll. Both are now logged with their traceback, and the stream
retries. The backend is faked at the pychromecast boundary, so the real loop
runs through ``ChromecastService.start_streaming``.
"""

import threading
import time
from types import SimpleNamespace

import pytest

from universalchess.services.chromecast import CastBackend, ChromecastService
from universalchess.state.chromecast import reset_chromecast
from universalchess.tests.log_records import records_carrying

DEVICE = "Living Room TV"
LOCAL_IP = "192.0.2.10"
WAIT_SECONDS = 5.0
POLL_SECONDS = 0.01


class _CastError(Exception):
    """Stands in for pychromecast's PyChromecastError."""


class _FakeMedia:
    """A media controller whose status check fails with ``status_failure``."""

    def __init__(self, status_failure=None, stop_failure=None):
        self.status = SimpleNamespace(player_state="PLAYING")
        self.polled = threading.Event()
        self.stopped = False
        self._status_failure = status_failure
        self._stop_failure = stop_failure

    def play_media(self, *_args, **_kwargs):
        return None

    def block_until_active(self, **_kwargs):
        return None

    def play(self):
        return None

    def stop(self):
        self.stopped = True
        if self._stop_failure is not None:
            raise self._stop_failure

    def update_status(self):
        self.polled.set()
        if self._status_failure is not None:
            raise self._status_failure


class _FakeCast:
    """A Chromecast whose connection fails with ``connect_failure``."""

    def __init__(self, connect_failure=None, media=None):
        self.media_controller = _FakeMedia() if media is None else media
        self.socket_client = None
        self._connect_failure = connect_failure

    def wait(self, **_kwargs):
        if self._connect_failure is not None:
            raise self._connect_failure

    def disconnect(self, **_kwargs):
        return None


class _FakeBrowser:
    def stop_discovery(self):
        return None


def _backend_for(cast):
    return _backend_for_devices({DEVICE: cast})


def _backend_for_devices(casts):
    def discover(name):
        return [casts[name]], _FakeBrowser()

    def scan_everything():
        msg = "a stream discovers its device by name, not by a scan"
        raise AssertionError(msg)

    return CastBackend(
        discover=discover,
        discover_all=scan_everything,
        errors=(_CastError, OSError),
        local_ip=lambda: LOCAL_IP,
    )


@pytest.fixture
def streaming():
    """Start a stream to DEVICE on a service using ``load_backend``; stop it after."""
    state = reset_chromecast()
    services = []

    def start(load_backend):
        service = ChromecastService(load_backend=load_backend)
        services.append(service)
        service.start_streaming(DEVICE)
        return service, state

    yield start
    for service in services:
        service.stop_streaming()


def _wait_for_error(state):
    deadline = time.monotonic() + WAIT_SECONDS
    while state.error_message is None and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
    return state.error_message


def _problems(caplog):
    return [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


@pytest.mark.parametrize(
    ("error", "level", "traced"),
    [
        pytest.param(_CastError("device refused"), "WARNING", False, id="device-refused"),
        pytest.param(TypeError("defect connecting"), "ERROR", True, id="defect"),
    ],
)
def test_a_failed_connection_is_reported_and_shown_on_the_device(
    streaming, caplog, error, level, traced
):
    """A refused connection is a warning, a defect carries its traceback, and both are shown.

    Why: the loop logged every failure as one error line with no traceback,
    so a refused device read as a fault and a defect could not be traced. How
    the regression manifests: the refusal is an error, the defect has no
    traceback, or the device shows no error.
    """
    _service, state = streaming(lambda: _backend_for(_FakeCast(connect_failure=error)))

    assert _wait_for_error(state) == str(error)
    problems = _problems(caplog)
    assert [r.levelname for r in problems] == [level]
    assert bool(problems[0].exc_info) is traced


def test_a_board_without_pychromecast_reports_it_with_the_import_error(streaming, caplog):
    """A missing pychromecast is logged with its import traceback and shown on the device.

    Why: the import failure was one error line naming the module, so a missing
    dependency of pychromecast itself read the same as pychromecast missing.
    How the regression manifests: no record carries the import error, or the
    device does not show the missing dependency.
    """
    error = ImportError("No module named 'zeroconf'")

    def load_backend():
        raise error

    _service, state = streaming(load_backend)

    assert _wait_for_error(state) == "Missing pychromecast"
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


@pytest.mark.parametrize(
    ("error", "problem_levels"),
    [
        pytest.param(_CastError("status request timed out"), [], id="device-did-not-answer"),
        pytest.param(TypeError("defect reading the status"), ["ERROR"], id="defect"),
    ],
)
def test_a_failed_media_status_check_is_quiet_only_when_the_device_did_not_answer(
    streaming, caplog, error, problem_levels
):
    """A status check the device did not answer is retried quietly; a defect is logged.

    Why: every failure of the status check was a debug line, repeated every
    poll, so a defect in it left the receiver unwatched with nothing in the
    log. The device case guards that a slow answer is still retried quietly.
    How the regression manifests: the defect is not logged with its
    traceback, or an unanswered check is logged as a problem.
    """
    media = _FakeMedia(status_failure=error)
    service, state = streaming(lambda: _backend_for(_FakeCast(media=media)))

    assert media.polled.wait(WAIT_SECONDS), "the stream never checked the media status"
    if problem_levels:
        assert _wait_for_error(state) == str(error)
        assert [r.levelname for r in records_carrying(caplog, error)] == problem_levels
    service.stop_streaming(DEVICE)
    assert [r.levelname for r in _problems(caplog)] == problem_levels


def test_a_defect_stopping_one_device_is_logged_and_the_others_still_stop(caplog):
    """A defect stopping one device's media is logged with its traceback; the rest stop.

    Why: stopping the media caught every exception as a debug line, so a
    defect there left nothing in the log. How the regression manifests: no
    record carries the error, or the other device's media is not stopped.
    """
    reset_chromecast()
    error = TypeError("defect stopping the media")
    failing = _FakeMedia(stop_failure=error)
    other = _FakeMedia()
    casts = {"Kitchen": _FakeCast(media=failing), "Study": _FakeCast(media=other)}
    service = ChromecastService(load_backend=lambda: _backend_for_devices(casts))
    for name in casts:
        service.start_streaming(name)
    assert failing.polled.wait(WAIT_SECONDS), "the first stream never started"
    assert other.polled.wait(WAIT_SECONDS), "the second stream never started"

    service.stop_streaming()

    assert service.active_devices == []
    assert (failing.stopped, other.stopped) == (True, True)
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
