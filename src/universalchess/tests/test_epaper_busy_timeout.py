# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the bounded BUSY-wait in the e-paper driver.

Why these tests exist:
    The Waveshare ``epd2in9d`` driver's ``ReadBusy()`` polled the panel BUSY
    line in an unbounded ``while`` loop. On a panel that never signals idle --
    notably a DGT Centaur V1 panel whose BUSY polarity is inverted, or no panel
    attached -- that loop never returned, wedging the display thread during
    board startup (the "startup LED circles spin forever" symptom). These tests
    guard the fix: the wait is bounded by a timeout that converts the hang into
    an ``EPDTimeoutError``, and ``init()`` turns that into the ``-1`` failure
    result its callers already expect.

    A second failure: ``init()`` treated "BUSY already idle" as a fitted panel.
    An empty connector with a pull-up sits HIGH (UC8151D idle) and never moves,
    so both boards reported "Panel initialized and responding" with nothing in
    the socket. The probe now requires BUSY to leave idle after POWER ON.

    A third failure: the ceiling was 5s, but every UC8151D wait uses it, full
    refresh included, and a cold V2 panel holds BUSY past 5s during a healthy
    full refresh. The wait gave up mid-refresh and left the panel white.

How a regression manifests:
    If the timeout is removed or never trips, ``test_read_busy_*`` block forever
    and the suite hangs instead of failing fast. If ``init()`` stops translating
    the timeout into ``-1``, ``test_init_returns_minus_one_on_busy_timeout``
    sees ``init()`` raise (or return 0) and the board would hang at boot again.
    If the activity check is dropped, ``test_init_fails_when_busy_stays_idle``
    sees init() return 0 and the System card again claims a working panel.
    If the ceiling drops below a measured refresh time,
    ``test_full_refresh_completes_for_measured_hold`` raises EPDTimeoutError
    for that measurement.
"""

import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from universalchess.epaper.framework.waveshare import epd2in9d, epdconfig
from universalchess.epaper.framework.waveshare.epd2in9d import EPD, EPDTimeoutError

# A timeout small enough to keep tests fast but large enough to allow several
# poll iterations, so the loop exercises its body rather than tripping on the
# very first check.
TEST_TIMEOUT_SECONDS = 0.05

# Upper bound on how long a bounded ReadBusy() may take before we treat it as a
# hang. Generously larger than TEST_TIMEOUT_SECONDS to avoid flakiness, but far
# below any value that would indicate the loop never terminated.
HANG_GUARD_SECONDS = 2.0

# digital_read return values for the BUSY pin: LOW means busy, HIGH means idle.
BUSY_LOW = 0
IDLE_HIGH = 1

# How long a V2 Centaur held BUSY during its first full refresh, measured on
# hardware (https://github.com/adrian-dybwad/Universal-Chess/issues/9).
MEASURED_FULL_REFRESH_HOLD_SECONDS = {
    "warm start": 5.647,
    "cold start after an overnight shutdown": 5.642,
    "cold start after 30 minutes at 7 C": 8.037,
}

# UC8151D commands that bracket a full refresh: DISPLAY REFRESH starts it and
# POWER OFF parks the panel once BUSY has released.
DISPLAY_REFRESH_COMMAND = 0x12
POWER_OFF_COMMAND = 0x02


class FakeClock:
    """Monotonic clock that advances only when the driver sleeps.

    Lets a multi-second BUSY hold run in milliseconds of real time while the
    driver's deadline arithmetic sees the full simulated duration.
    """

    def __init__(self):
        self.now_seconds = 0.0

    def monotonic(self):
        return self.now_seconds

    def delay_ms(self, delay_ms):
        self.now_seconds += delay_ms / 1000


def busy_then_idle(busy, idle):
    """A fitted panel: BUSY is active on odd samples, idle on even samples.

    Why: init()'s presence check requires seeing the busy level at least once.
    A constant idle level is an empty connector, not a healthy panel.
    """
    tick = {"n": 0}

    def read(_pin=None):
        tick["n"] += 1
        return busy if tick["n"] % 2 else idle

    return read


class ReadBusyTimeoutTests(unittest.TestCase):
    """ReadBusy() must terminate whether or not the panel ever signals idle."""

    def setUp(self):
        self.epd = EPD()
        # Preserve and restore the patched module globals so tests stay isolated.
        self._orig_digital_read = epdconfig.digital_read
        self._orig_delay_ms = epdconfig.delay_ms
        self._orig_timeout = epd2in9d.BUSY_TIMEOUT_SECONDS
        self._orig_activity = epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS
        # send_command writes to the (mocked) SPI bus; neutralize it so the loop
        # body is pure polling and cannot raise from the hardware mocks.
        self.epd.send_command = MagicMock()
        # delay_ms is a real time.sleep on hardware; make it a no-op so the loop
        # spins quickly and the test is dominated by the timeout, not sleeps.
        epdconfig.delay_ms = MagicMock()
        epd2in9d.BUSY_TIMEOUT_SECONDS = TEST_TIMEOUT_SECONDS
        epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS = TEST_TIMEOUT_SECONDS

    def tearDown(self):
        epdconfig.digital_read = self._orig_digital_read
        epdconfig.delay_ms = self._orig_delay_ms
        epd2in9d.BUSY_TIMEOUT_SECONDS = self._orig_timeout
        epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS = self._orig_activity

    def test_read_busy_raises_when_panel_never_idles(self):
        # Regression guard: a BUSY line stuck LOW (inverted/absent panel) used to
        # loop forever. It must now raise EPDTimeoutError and do so promptly.
        epdconfig.digital_read = MagicMock(return_value=BUSY_LOW)

        started = time.monotonic()
        with self.assertRaises(EPDTimeoutError) as ctx:
            self.epd.ReadBusy()
        elapsed = time.monotonic() - started

        # If the timeout were ineffective the call would not return at all; the
        # HANG_GUARD ceiling proves termination is bounded, not merely eventual.
        self.assertLess(
            elapsed,
            HANG_GUARD_SECONDS,
            "ReadBusy() did not return within the bounded timeout window",
        )
        # The System card shows this string. It must report the wait, not a
        # guessed cause (inverted polarity, missing panel, wrong controller).
        self.assertEqual(
            str(ctx.exception),
            f"BUSY not released within {TEST_TIMEOUT_SECONDS}s",
        )

    def test_read_busy_returns_when_panel_idle(self):
        # Happy path: an idle panel (BUSY HIGH) must return without raising and
        # without waiting out the timeout, proving the timeout adds no latency to
        # healthy V2 hardware. Refresh waits do not require activity.
        epdconfig.digital_read = MagicMock(return_value=IDLE_HIGH)

        started = time.monotonic()
        result = self.epd.ReadBusy()
        elapsed = time.monotonic() - started

        self.assertIsNone(result)
        self.assertLess(
            elapsed,
            TEST_TIMEOUT_SECONDS,
            "Idle panel must return well before the timeout deadline",
        )

    def test_read_busy_require_activity_raises_when_already_idle(self):
        # Empty connector with pull-up: pin sits HIGH (UC8151D idle) and never
        # moves. Without require_activity this returns immediately and init()
        # reports a working V2. Manifestation if dropped: this call returns None.
        epdconfig.digital_read = MagicMock(return_value=IDLE_HIGH)

        with self.assertRaises(EPDTimeoutError) as ctx:
            self.epd.ReadBusy(require_activity=True)

        self.assertIn("no panel on the connector", str(ctx.exception))

    def test_read_busy_require_activity_returns_after_busy_then_idle(self):
        # Fitted V2: POWER ON drives BUSY low, then high. The probe must accept
        # that pulse. Manifestation if the check requires idle-first: timeout.
        epdconfig.digital_read = MagicMock(side_effect=busy_then_idle(BUSY_LOW, IDLE_HIGH))

        self.assertIsNone(self.epd.ReadBusy(require_activity=True))


class FullRefreshHoldTests(unittest.TestCase):
    """A healthy full refresh must finish under the real BUSY_TIMEOUT_SECONDS."""

    def setUp(self):
        self.epd = EPD()
        self.clock = FakeClock()
        self.epd.send_command = MagicMock()
        self._orig_digital_read = epdconfig.digital_read
        self._orig_delay_ms = epdconfig.delay_ms
        epdconfig.delay_ms = self.clock.delay_ms

    def tearDown(self):
        epdconfig.digital_read = self._orig_digital_read
        epdconfig.delay_ms = self._orig_delay_ms

    def test_full_refresh_completes_for_measured_hold(self):
        # Regression guard: with a 5s ceiling, TurnOnDisplay() raised
        # EPDTimeoutError ("BUSY not released within 5.0s") partway through a
        # healthy full refresh on a cold V2 panel, and the panel stayed white.
        # Uses the real constant, not a patched one. Manifestation if the
        # ceiling drops below a measurement: EPDTimeoutError in that subtest.
        for condition, hold_seconds in MEASURED_FULL_REFRESH_HOLD_SECONDS.items():
            with self.subTest(condition=condition):
                self.clock.now_seconds = 0.0
                self.epd.send_command.reset_mock()
                epdconfig.digital_read = MagicMock(
                    side_effect=lambda _pin=None, hold=hold_seconds: (
                        BUSY_LOW if self.clock.now_seconds < hold else IDLE_HIGH
                    )
                )

                fake_time = SimpleNamespace(monotonic=self.clock.monotonic)
                with patch.object(epd2in9d, "time", fake_time):
                    self.epd.TurnOnDisplay()

                # The wait spanned the whole hold rather than returning early.
                assert self.clock.now_seconds >= hold_seconds
                commands = [call.args[0] for call in self.epd.send_command.call_args_list]
                # The refresh started and the panel was parked afterwards.
                assert commands[0] == DISPLAY_REFRESH_COMMAND
                assert commands[-1] == POWER_OFF_COMMAND
                assert commands.count(POWER_OFF_COMMAND) == 1


class InitTimeoutContractTests(unittest.TestCase):
    """init() must convert a BUSY timeout into its documented -1 failure result."""

    def setUp(self):
        self.epd = EPD()
        self._orig_digital_read = epdconfig.digital_read
        self._orig_delay_ms = epdconfig.delay_ms
        self._orig_module_init = epdconfig.module_init
        self._orig_timeout = epd2in9d.BUSY_TIMEOUT_SECONDS
        self._orig_activity = epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS
        # Neutralize all hardware side effects except the BUSY poll, which is the
        # behavior under test. reset()/send_command/send_data write to mocked SPI;
        # stub them so init() exercises only its control flow.
        self.epd.send_command = MagicMock()
        self.epd.send_data = MagicMock()
        self.epd.reset = MagicMock()
        self.epd.SetLut = MagicMock()
        epdconfig.delay_ms = MagicMock()
        epdconfig.module_init = MagicMock(return_value=0)
        epd2in9d.BUSY_TIMEOUT_SECONDS = TEST_TIMEOUT_SECONDS
        epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS = TEST_TIMEOUT_SECONDS

    def tearDown(self):
        epdconfig.digital_read = self._orig_digital_read
        epdconfig.delay_ms = self._orig_delay_ms
        epdconfig.module_init = self._orig_module_init
        epd2in9d.BUSY_TIMEOUT_SECONDS = self._orig_timeout
        epd2in9d.BUSY_ACTIVITY_WINDOW_SECONDS = self._orig_activity

    def test_init_returns_minus_one_on_busy_timeout(self):
        # Regression guard: a panel stuck busy must make init() return -1 (not
        # raise, not hang) so Manager.initialize() disables the display at boot
        # instead of the board hanging before discovery.
        epdconfig.digital_read = MagicMock(return_value=BUSY_LOW)

        result = self.epd.init()

        self.assertEqual(result, -1)
        self.assertTrue(self.epd.busy_timeout_occurred)

    def test_init_succeeds_when_panel_pulses_busy(self):
        # Happy path: a fitted panel drives BUSY low after POWER ON, then high.
        # Constant idle is the empty-connector case, covered below.
        epdconfig.digital_read = MagicMock(side_effect=busy_then_idle(BUSY_LOW, IDLE_HIGH))

        result = self.epd.init()

        self.assertEqual(result, 0)
        self.assertFalse(self.epd.busy_timeout_occurred)

    def test_init_fails_when_busy_stays_idle(self):
        # Empty connector / pull-up: BUSY is already HIGH and never moves.
        # Manifestation if the activity check is dropped: init() returns 0 and
        # the System card shows "Panel initialized and responding."
        epdconfig.digital_read = MagicMock(return_value=IDLE_HIGH)

        result = self.epd.init()

        self.assertEqual(result, -1)
        self.assertTrue(self.epd.busy_timeout_occurred)
        self.assertIn("no panel on the connector", self.epd.init_error)

    def test_second_init_accepts_already_idle(self):
        # Live profile switch re-runs init() on the same instance. After the
        # probe has seen BUSY move, a subsequent POWER ON that finds the pin
        # already idle must not be treated as an empty connector. Manifestation
        # if every init requires activity: the second call returns -1 and the
        # panel goes blank on a waveform change.
        reads = [BUSY_LOW, IDLE_HIGH]

        def read(_pin=None):
            return reads.pop(0) if reads else IDLE_HIGH

        epdconfig.digital_read = MagicMock(side_effect=read)

        self.assertEqual(self.epd.init(), 0)
        self.assertEqual(self.epd.init(), 0)


if __name__ == "__main__":
    unittest.main()
