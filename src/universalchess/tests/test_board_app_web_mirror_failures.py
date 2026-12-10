# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the board's web mirrors and live-status updates report a defect.

The board mirrors its Bluetooth pairing, Chromecast, battery, and clock state to
the web, and saves the ticking clock with the game. The socket send already turns every socket
failure into a False return, so what reaches these paths is a defect, such as a
value JSON cannot encode. Each used to be one debug line with no traceback.

Where the caller is already a boundary that logs a traceback (the state
observers and the settings subscriber's callbacks), the defect now raises to it.
Where the caller is not (the BlueZ pairing callbacks), board_app logs it with
its traceback and goes on. The client-link status case is covered in
``test_client_connection_routing``.
"""

import logging
from types import SimpleNamespace

import pytest

from universalchess.app.board_app import (
    _broadcast_battery_status,
    _broadcast_bt_event,
    _broadcast_chromecast_state,
    _broadcast_clock_status,
    _game,
    _persist_ticking_clock,
)
from universalchess.state import get_chess_clock, get_chromecast, get_system

DEVICE = "Living Room"


class _MirrorDefectError(RuntimeError):
    """Stands in for a programming error behind a web mirror."""


def _unencodable() -> object:
    """A value json.dumps rejects with TypeError, as a defect would hand it."""
    return object()


def _error_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.fixture
def records(caplog):
    # board_app logs through the root logger.
    caplog.set_level(logging.DEBUG)
    return caplog


@pytest.fixture
def chromecast_error_is_an_exception():
    """A device error stored as an exception object, not its message."""
    get_chromecast().set_error(DEVICE, OSError("connection refused"))
    yield
    get_chromecast().set_idle(DEVICE)


@pytest.fixture
def charger_flag_is_unencodable():
    system = get_system()
    level, charger = system.battery_level, system.charger_connected
    system.set_battery(level, _unencodable())
    yield
    system.set_battery(level, charger)


@pytest.fixture
def clock_mode_is_unencodable():
    clock = get_chess_clock()
    timed = clock.timed_mode
    clock.set_timed_mode(_unencodable())
    yield
    clock.set_timed_mode(timed)


def test_a_pairing_mirror_defect_is_logged_with_its_traceback(records):
    """A defect broadcasting a pairing event is an error with a traceback.

    Why: the BlueZ agent calls this while pairing, so it must not raise, but
    the defect was one debug line. How the regression manifests: no ERROR
    record, or one without exc_info.
    """
    result = _broadcast_bt_event("bt_passkey", {"passkey": _unencodable()})

    assert result is None
    errors = _error_records(records)
    assert len(errors) == 1
    assert "bt_passkey" in errors[0].getMessage()
    assert isinstance(errors[0].exc_info[1], TypeError)


@pytest.mark.usefixtures("chromecast_error_is_an_exception")
def test_a_chromecast_mirror_defect_is_logged_with_its_traceback(records):
    """A Chromecast state the web cannot be sent is an error with a traceback.

    Why: the mirror is a ChromecastState observer, and its failure was a debug
    line. How the regression manifests: no ERROR record naming the event, or
    one without exc_info.
    """
    _broadcast_chromecast_state()

    errors = _error_records(records)
    assert len(errors) == 1
    assert "chromecast_state" in errors[0].getMessage()
    assert isinstance(errors[0].exc_info[1], TypeError)


@pytest.mark.parametrize(
    ("fixture", "mirror"),
    [
        ("charger_flag_is_unencodable", _broadcast_battery_status),
        ("clock_mode_is_unencodable", _broadcast_clock_status),
    ],
)
def test_a_state_observer_mirror_defect_raises_to_the_observer_boundary(request, fixture, mirror):
    """The battery and clock mirrors raise a defect to their caller.

    Why: both are called only by a state observer loop or a settings-subscriber
    callback, each of which logs a raised exception with its traceback; the
    mirrors caught it first and logged a debug line. How the regression
    manifests: the call returns normally.
    """
    request.getfixturevalue(fixture)

    with pytest.raises(TypeError):
        mirror()


def test_a_defect_saving_the_ticking_clock_raises_to_the_tick_boundary(monkeypatch):
    """A defect queuing the live-clock save reaches the clock's observer loop.

    Why: the save is a clock tick observer, and the loop logs a raised
    exception with its traceback; the handler logged it at debug every second.
    How the regression manifests: the call returns normally.
    """
    error = _MirrorDefectError()

    class _Manager:
        def persist_live_clocks(self):
            raise error

    monkeypatch.setattr(_game, "protocol", SimpleNamespace(game_manager=_Manager()))

    with pytest.raises(_MirrorDefectError):
        _persist_ticking_clock()
