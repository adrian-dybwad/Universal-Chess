"""How the board's events thread handles failures in its callbacks and on the panel.

``eventsThread`` polls keys, delivers piece events, and runs the inactivity
power-off countdown. Each step was wrapped in ``except Exception`` that logged
one line and printed the traceback to stderr, which the board's log does not
keep, and a failed countdown splash was retried and logged on every loop.

The thread is run here in the test's own thread on a fake clock, with a
scripted controller and a fake panel installed in the module's ``controller``
and ``display_manager``. The inactivity timeout is inside the warning window,
so the countdown shows from the first loop and the thread returns once the
board powers off.
"""

from types import SimpleNamespace

import pytest

from universalchess.board import board
from universalchess.board.sync_centaur import Key
from universalchess.state.system import POWER_BATTERY
from universalchess.tests.log_records import records_carrying

TIMEOUT_SECONDS = 5
PIECE_AT_SECONDS = 2.0
FIRST_KEY_AT_SECONDS = 1.0
SECOND_KEY_AT_SECONDS = 2.0
LIFT = 0
SQUARE_HEX = 0x10


class EventsDefectError(RuntimeError):
    """Stands in for a programming error in a callback or on the panel."""


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Controller:
    """The controller as the events thread uses it: a key queue and a piece listener.

    ``script`` is ``(at_seconds, action)`` pairs; each action runs once, on the
    first key poll at or after its time.
    """

    def __init__(self, clock, script):
        self.piece_listener = None
        self.keys = []
        self._clock = clock
        self._script = sorted(script, key=lambda step: step[0])

    def get_next_key(self, **_kwargs):
        while self._script and self._script[0][0] <= self._clock.now:
            _at, action = self._script.pop(0)
            action(self)
        return self.keys.pop(0) if self.keys else None


class _Splash:
    def __init__(self, _update, message, **_kwargs):
        self.messages = [message]

    def set_message(self, message):
        self.messages.append(message)


class _Display:
    """A panel that records the widgets added and removed; ``add_error`` makes adding fail."""

    def __init__(self, add_error=None):
        self.add_error = add_error
        self.added = []
        self.removed = []

    def update(self, *_args, **_kwargs):
        pass

    def add_widget(self, widget):
        if self.add_error is not None:
            raise self.add_error
        self.added.append(widget)

    def remove_widget(self, widget):
        self.removed.append(widget)


def _press(key):
    """A short press: the key-down and its key-up, queued together."""

    def press(controller):
        controller.keys += [Key[f"{key.name}_DOWN"], key]

    return press


def _raise(error):
    def raiser(*_args, **_kwargs):
        raise error

    return raiser


@pytest.fixture
def run_events(monkeypatch):
    """Run the events thread to its power-off; return the keys delivered and when."""
    clock = _Clock()
    monkeypatch.setattr(board.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(board.time, "sleep", clock.sleep)
    monkeypatch.setattr(board, "eventsrunning", 1)
    monkeypatch.setattr(
        board, "_get_system_state", lambda: SimpleNamespace(power_source=POWER_BATTERY)
    )
    monkeypatch.setattr(board, "get_inactivity_timeout", lambda: TIMEOUT_SECONDS)
    monkeypatch.setattr(board, "beep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("universalchess.epaper.SplashScreen", _Splash)

    def run(*, script=(), display=None, keycallback=None, fieldcallback=None):
        delivered = []

        def record(key):
            delivered.append((key, clock.now))

        monkeypatch.setattr(board, "controller", _Controller(clock, script))
        monkeypatch.setattr(board, "display_manager", display)
        board.eventsThread(keycallback or record, fieldcallback or record, TIMEOUT_SECONDS)
        return delivered

    return run


def test_a_panel_failure_showing_the_countdown_is_logged_once_and_the_board_powers_off(
    run_events, caplog
):
    """The countdown splash is feedback: a panel failure does not stop the power-off.

    Why: a failed splash was logged at error without its traceback and retried
    on every loop, twenty times a second. How the regression manifests: no
    record carries the defect, more than one does, or LONG_PLAY never arrives.
    """
    defect = EventsDefectError("panel bug")

    delivered = run_events(display=_Display(add_error=defect))

    assert len(records_carrying(caplog, defect)) == 1
    assert [key for key, _at in delivered] == [Key.LONG_PLAY]


def test_a_piece_moved_during_the_countdown_cancels_it_when_the_piece_callback_fails(
    run_events,
):
    """A piece event is activity even when the application's piece callback raises.

    Why: the countdown was cancelled and the deadline reset only after the
    callback returned, inside a handler that swallowed the callback's error.
    The error now reaches the controller, whose callback worker logs it with
    its traceback. How the regression manifests: the error is not raised to
    the controller, the splash stays up, or the board powers off at the first
    deadline instead of TIMEOUT_SECONDS after the piece moved.
    """
    defect = EventsDefectError("piece bug")
    raised = []

    def move_piece(controller):
        try:
            controller.piece_listener(LIFT, SQUARE_HEX, 0)
        except EventsDefectError as error:
            raised.append(error)

    display = _Display()

    delivered = run_events(
        script=[(PIECE_AT_SECONDS, move_piece)], display=display, fieldcallback=_raise(defect)
    )

    assert raised == [defect]
    assert display.removed == display.added[:1]
    [(key, at)] = delivered
    assert key == Key.LONG_PLAY
    assert at >= PIECE_AT_SECONDS + TIMEOUT_SECONDS


def test_a_failing_key_callback_is_logged_and_the_next_key_is_delivered(run_events, caplog):
    """A key callback that raises is logged with its traceback; keys keep coming.

    How the regression manifests: no record carries the defect's exc_info (it
    was a one-line error and a traceback on stderr), or a later key is lost.
    """
    defect = EventsDefectError("key bug")
    delivered = []

    def keycallback(key):
        delivered.append(key)
        if len(delivered) == 1:
            raise defect

    run_events(
        script=[
            (FIRST_KEY_AT_SECONDS, _press(Key.BACK)),
            (SECOND_KEY_AT_SECONDS, _press(Key.TICK)),
        ],
        keycallback=keycallback,
    )

    assert delivered == [Key.BACK, Key.TICK, Key.LONG_PLAY]
    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_handling_a_key_is_logged_and_the_next_key_is_delivered(
    run_events, monkeypatch, caplog
):
    """A defect while reading a key ends only that loop of the thread.

    Why: one failed loop must not stop key and piece events, and the defect
    was a one-line error with its traceback on stderr. The first key's click
    raises here, so that key is dropped. How the regression manifests: no
    record carries the defect's exc_info, or the second key is not delivered.
    """
    defect = EventsDefectError("click bug")
    clicks = []

    def beep(*_args, **_kwargs):
        clicks.append(None)
        if len(clicks) == 1:
            raise defect

    monkeypatch.setattr(board, "beep", beep)

    delivered = run_events(
        script=[(FIRST_KEY_AT_SECONDS, _press(Key.BACK)), (SECOND_KEY_AT_SECONDS, _press(Key.TICK))]
    )

    assert [key for key, _at in delivered] == [Key.TICK, Key.LONG_PLAY]
    assert len(records_carrying(caplog, defect)) == 1
