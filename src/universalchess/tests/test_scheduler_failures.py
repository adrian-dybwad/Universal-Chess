# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the e-paper refresh scheduler handles a failing panel and failing callbacks.

The scheduler thread drives the panel driver for every refresh. A refresh the
panel fails is logged with its traceback and its request resolves as
``"failed"``; the thread goes on to the next refresh. A panel call that fails
after shutdown was requested -- the bus closing under it -- is logged at
debug. A defect
in the mirror callback is logged with its traceback and the refresh still
counts as shown.

Requests go through ``submit`` to a running scheduler, and each test waits on
the futures it returns.
"""

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from universalchess.epaper.framework import scheduler as scheduler_module
from universalchess.epaper.framework.scheduler import Scheduler
from universalchess.epaper.framework.waveshare.epd2in9d import (
    EPD_HEIGHT,
    EPD_WIDTH,
    pack_image_to_buffer,
)
from universalchess.epaper.framework.waveshare.panel_models import PanelDriver
from universalchess.tests.log_records import records_carrying

RESULT_WAIT_SECONDS = 5.0
POLL_SECONDS = 0.01
SPI_FAILURE = "[Errno 5] Input/output error"
# Several of the scheduler's 0.1 s idle ticks, in which no retry may happen.
IDLE_RETRY_SETTLE_SECONDS = 0.5


class _Epd(PanelDriver):
    """A panel whose methods named in ``failures`` raise the mapped error once."""

    def __init__(self, *, three_color=False):
        self.width = EPD_WIDTH
        self.height = EPD_HEIGHT
        self.three_color = three_color
        self.failures: dict[str, BaseException] = {}
        self.calls = []
        self.Clear = self._clear
        self.DisplayPartial = self._display_partial

    def _call(self, name):
        self.calls.append(name)
        error = self.failures.pop(name, None)
        if error is not None:
            raise error

    def getbuffer(self, image):
        return pack_image_to_buffer(image, self.width, self.height)

    def getbuffer_red(self, image):
        self._call("getbuffer_red")
        return pack_image_to_buffer(image, self.width, self.height)

    def init(self):
        self._call("init")
        return 0

    def _clear(self):
        self._call("Clear")

    def display(self, _buf, should_abort=None):
        del should_abort
        self._call("display")

    def _display_partial(self, _buf):
        self._call("DisplayPartial")

    def display_color(self, _bw, _red, should_abort=None):
        del should_abort
        self._call("display_color")

    def idle_sleep(self):
        self._call("idle_sleep")


def _frame():
    return Image.new("1", (EPD_WIDTH, EPD_HEIGHT), 255)


def _red_frame():
    image = _frame()
    image.paste(0, (0, 0, 16, 16))
    return image


@pytest.fixture
def run_scheduler():
    """Start a scheduler over ``epd``; it is stopped after the test."""
    started = []

    def start(epd, on_display_updated=None):
        scheduler = Scheduler(MagicMock(), epd, on_display_updated=on_display_updated)
        started.append(scheduler)
        scheduler.start()
        return scheduler

    yield start
    for scheduler in started:
        scheduler.stop()


def _shown(scheduler, **request):
    return scheduler.submit(immediate=True, image=_frame(), **request).result(RESULT_WAIT_SECONDS)


def _eventually(predicate) -> bool:
    deadline = time.monotonic() + RESULT_WAIT_SECONDS
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


def _path(*, three_color, request, method, shown):
    return SimpleNamespace(three_color=three_color, request=request, method=method, shown=shown)


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            _path(three_color=False, request={}, method="DisplayPartial", shown="partial"),
            id="partial",
        ),
        pytest.param(
            _path(three_color=False, request={"full": True}, method="display", shown="full"),
            id="full",
        ),
        pytest.param(
            _path(
                three_color=True,
                request={"red_image": _red_frame()},
                method="display_color",
                shown="color",
            ),
            id="three-color",
        ),
    ],
)
def test_a_refresh_the_panel_fails_is_logged_and_the_next_still_runs(run_scheduler, caplog, path):
    """A refresh whose panel call raises is logged with its traceback and resolves "failed".

    Why: the failure was logged as one line, with its traceback printed to
    stderr and not to the log, and the request resolved as though the frame
    had been shown. On a three-color panel the red plane was also recorded as
    shown, so the next frame skipped the refresh that draws it. How a
    regression manifests: no record carries the error, a request resolves as
    shown when it was not, or the next refresh takes another path.
    """
    error = OSError(SPI_FAILURE)
    epd = _Epd(three_color=path.three_color)
    epd.failures[path.method] = error
    scheduler = run_scheduler(epd)

    failed = _shown(scheduler, **path.request)
    retried = _shown(scheduler, **path.request)

    assert (failed, retried) == ("failed", path.shown)
    assert len(records_carrying(caplog, error)) == 1
    assert epd.calls.count(path.method) == 2


def test_a_gpio_error_outside_shutdown_is_logged_as_an_error(run_scheduler, caplog):
    """A GPIO failure mid-game is a real panel failure, logged as an error.

    Why: the scheduler judged a shutdown race partly by the words "gpio",
    "closed" and "uninitialized" in the driver's message, so a GPIO line that
    failed while the board was running was logged at debug and hidden. How a
    regression manifests: the record carrying the error is DEBUG.
    """
    error = RuntimeError("lgpio: GPIO not allocated")
    epd = _Epd()
    epd.failures["DisplayPartial"] = error
    scheduler = run_scheduler(epd)

    assert _shown(scheduler) == "failed"
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


class _PartialHeldUntilReleased(_Epd):
    """A panel whose first partial waits for the test, then raises ``error``."""

    def __init__(self, error):
        super().__init__()
        self.error = error
        self.entered = threading.Event()
        self.release = threading.Event()
        self.DisplayPartial = self._held_partial

    def _held_partial(self, _buf):
        self.entered.set()
        assert self.release.wait(RESULT_WAIT_SECONDS)
        raise self.error


def test_a_refresh_failing_after_stop_was_requested_is_logged_at_debug(run_scheduler, caplog):
    """A panel call failing once shutdown has begun is logged at debug, with its traceback.

    Why: stop() waits a bounded time for the thread before the bus is closed,
    so a refresh still in flight then fails on the closed device; that is the
    expected end of a shutdown, not a panel fault. How a regression manifests:
    the record carrying the error is ERROR, or carries no traceback (no record
    found at all).
    """
    error = OSError("[Errno 9] Bad file descriptor")
    epd = _PartialHeldUntilReleased(error)
    scheduler = run_scheduler(epd)
    in_flight = scheduler.submit(immediate=True, image=_frame())
    assert epd.entered.wait(RESULT_WAIT_SECONDS)
    queued = scheduler.submit(immediate=True, image=_frame())
    stopping = threading.Thread(target=scheduler.stop)
    stopping.start()

    # stop() sets its flag before draining the queue, so a cleared request
    # proves the in-flight refresh fails after shutdown was requested.
    assert queued.result(RESULT_WAIT_SECONDS) == "cleared"
    epd.release.set()
    stopping.join(RESULT_WAIT_SECONDS)

    assert in_flight.result(RESULT_WAIT_SECONDS) == "failed"
    assert [r.levelname for r in records_carrying(caplog, error)] == ["DEBUG"]


def test_a_defect_in_the_mirror_callback_is_logged_with_its_traceback(run_scheduler, caplog):
    """A mirror callback that raises is logged with its traceback; the frame still counts as shown.

    Why: the callback is application code, and its failure was logged at
    debug with no traceback. How a regression manifests: no record carries the
    error, or the refresh does not resolve as shown.
    """
    error = TypeError("defect composing the mirror image")

    def mirror(_image, _red_image=None):
        raise error

    scheduler = run_scheduler(_Epd(), on_display_updated=mirror)

    assert _shown(scheduler) == "partial"
    assert len(records_carrying(caplog, error)) == 1


def test_a_defect_routing_a_refresh_is_logged_and_its_request_resolved(run_scheduler, caplog):
    """A defect outside the panel calls is logged with its traceback and resolves its request.

    Why: the scheduler loop logged it as one line with the traceback on
    stderr, and the batch's requests never resolved, so a caller waiting on
    the frame waited out its full timeout. How a regression manifests: the
    request times out, no record carries the error, or the next refresh does
    not run.
    """
    error = TypeError("defect packing the red plane")
    epd = _Epd(three_color=True)
    epd.failures["getbuffer_red"] = error
    scheduler = run_scheduler(epd)

    failed = _shown(scheduler, red_image=_red_frame())
    retried = _shown(scheduler, red_image=_red_frame())

    assert (failed, retried) == ("failed", "color")
    assert len(records_carrying(caplog, error)) == 1


class _Clock:
    """``time`` for the scheduler, whose idle timer reads only ``monotonic``."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class _SleeplessEpd(_Epd):
    """A panel that refreshes but fails every attempt to enter deep sleep."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def idle_sleep(self):
        self.calls.append("idle_sleep")
        raise self.error


def test_a_panel_that_fails_to_enter_idle_sleep_is_logged_and_retried_after_an_idle_period(
    run_scheduler, caplog, monkeypatch
):
    """Idle sleep the panel fails is logged with its traceback, and retried an idle period later.

    Why: the failure was one error line with no traceback, and the scheduler
    tried again on every 0.1 s tick, logging the same failure ten times a
    second for as long as the panel kept failing. How a regression manifests:
    no record carries the error, the attempt is repeated before the clock
    passes another idle period, or it is never repeated after one.
    """
    clock = _Clock()
    monkeypatch.setattr(scheduler_module, "time", clock)
    error = OSError(SPI_FAILURE)
    epd = _SleeplessEpd(error)
    scheduler = run_scheduler(epd)
    assert _shown(scheduler) == "partial"

    clock.now = Scheduler.IDLE_SLEEP_SECONDS
    assert _eventually(lambda: records_carrying(caplog, error))
    time.sleep(IDLE_RETRY_SETTLE_SECONDS)
    attempts_within_the_period = epd.calls.count("idle_sleep")
    clock.now = 2 * Scheduler.IDLE_SLEEP_SECONDS

    assert attempts_within_the_period == 1
    assert _eventually(lambda: epd.calls.count("idle_sleep") == 2)
