# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The e-paper widget demo builds and draws every mode against the real widgets.

Why these tests exist
---------------------
The demo had stopped running: every mode built its status bar without the
update callback the constructor requires, so setup raised before anything was
drawn, and its catch-all printed the error and exited 0. Nothing exercised it,
so the drift from the widget API went unnoticed. These tests run it against a
Manager with no panel, which renders every screen and hands each frame to
``on_refresh``, so the real widgets draw without hardware.

How a regression manifests
--------------------------
A widget API change the demo was not updated for raises out of ``start`` or
``step``; a mode that draws nothing, or the same screen as another mode, makes
the frames compare equal; a failure in the loop is swallowed instead of raised.
"""

import pytest

from universalchess.epaper.framework.manager import Manager
from universalchess.epaper.framework.waveshare.panel_models import PanelDriver
from universalchess.epaper_demo import EPaperDemo, PanelNotInitializedError, main, run

INIT_FAILED = -1
START_SECONDS = 1000.0
# A tick inside the first mode: long enough for the ball to move, shorter than
# any of the demo's own intervals.
ANIMATION_TICK_SECONDS = 0.1


class _AbsentPanel(PanelDriver):
    """A panel driver whose init fails, leaving the Manager rendering headless."""

    width = 128
    height = 296
    three_color = False

    def init(self):
        return INIT_FAILED


class _FrameRecorder:
    """``on_refresh`` stand-in keeping the most recent mirrored frame."""

    def __init__(self):
        self.latest = None

    def __call__(self, image, _red_image=None):
        self.latest = image.copy()


@pytest.fixture
def headless():
    """A Manager with no panel and the recorder its frames go to."""
    recorder = _FrameRecorder()
    manager = Manager(on_refresh=recorder, epd=_AbsentPanel())
    with pytest.raises(RuntimeError):
        manager.initialize()
    yield manager, recorder
    manager.shutdown()


def _frame_now(manager, recorder) -> bytes:
    """Render the widget stack now and return the frame the mirror received."""
    manager.update()
    return recorder.latest.tobytes()


def test_every_mode_builds_and_draws_its_own_screen(headless):
    """Each mode's screen builds without raising and differs from every other mode's.

    Why: the modes are the demo; each one is a widget API the demo calls. Cycling
    past the last mode returns to the first, which rebuilds it from scratch. A
    screen holding only the status bar is the baseline no mode may match, so a
    mode whose own widgets draw nothing is caught even when it is the only one.
    """
    manager, recorder = headless
    manager.clear_widgets()
    status_bar_only = _frame_now(manager, recorder)
    demo = EPaperDemo(manager)

    demo.start(START_SECONDS)
    frames = [_frame_now(manager, recorder)]
    for mode in range(1, len(EPaperDemo.MODE_NAMES) + 1):
        demo.step(START_SECONDS + mode * EPaperDemo.MODE_SECONDS)
        frames.append(_frame_now(manager, recorder))

    mode_frames = frames[: len(EPaperDemo.MODE_NAMES)]
    assert len(set(mode_frames)) == len(EPaperDemo.MODE_NAMES)
    assert status_bar_only not in mode_frames


def test_the_first_mode_animates_between_mode_changes(headless):
    """A step inside the first mode moves the ball, so the screen changes.

    Why: the first mode is the animated one (bouncing ball, cycling position,
    changing evaluation); a step that changes nothing means the demo stopped
    driving its widgets.
    """
    manager, recorder = headless
    demo = EPaperDemo(manager)
    demo.start(START_SECONDS)
    before = _frame_now(manager, recorder)

    demo.step(START_SECONDS + ANIMATION_TICK_SECONDS)

    assert _frame_now(manager, recorder) != before


def test_run_stops_when_asked_and_raises_a_failure(headless):
    """The loop ends after stop(), and a failure inside it reaches the caller.

    Why: the demo used to catch every exception, print it and exit 0, so a
    broken demo looked like one that ran and was closed.
    """
    manager, _ = headless
    demo = EPaperDemo(manager)
    sleeps = []

    def sleep_then_stop(seconds):
        sleeps.append(seconds)
        demo.stop()

    run(demo, clock=lambda: START_SECONDS, sleep=sleep_then_stop)
    assert len(sleeps) == 1

    error = RuntimeError("defect in the loop")

    def failing_sleep(_seconds):
        raise error

    with pytest.raises(RuntimeError) as raised:
        run(EPaperDemo(manager), clock=lambda: START_SECONDS, sleep=failing_sleep)
    assert raised.value is error


class _UninitializedDisplay:
    """What the boot bring-up returns when no controller drove the panel."""

    initialized = False

    def __init__(self):
        self.shutdowns = 0

    def shutdown(self):
        self.shutdowns += 1


def test_main_uses_the_boot_bring_up_and_refuses_a_panel_that_did_not_initialize():
    """The demo takes its panel from the boot bring-up, and stops when it found none.

    Why: the demo built a Manager on the default UC8151D driver, so on a board
    with V1 (SSD1680) glass the init timed out on BUSY, though the board's own
    boot drives that panel. The bring-up probes both controllers and honours a
    replacement panel. It returns a manager with no panel instead of raising,
    so the demo must check. How the regression manifests: main ignores the
    bring-up (a TypeError, or a hardware init), runs the demo on no panel, or
    leaves the manager running.
    """
    display = _UninitializedDisplay()

    with pytest.raises(PanelNotInitializedError):
        main(bring_up=lambda: (display, None))

    assert display.shutdowns == 1
