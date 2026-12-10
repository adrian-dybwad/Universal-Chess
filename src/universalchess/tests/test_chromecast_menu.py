# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the e-paper Chromecast menu.

The Chromecast menu owns both stream device selection and the display-source
toggle used by /video. The source toggle is pinned because the same option also
appears on the web Connectivity page; if the e-paper row disappears or falls
through into discovery, the two UIs drift. The discovery tests pin how each
failure is told apart: a missing library carries its traceback and a network
that refuses is a warning, both shown in the menu; a defect leaves the menu for
the boundary around every menu action.
"""

import logging
from types import SimpleNamespace

import pytest

from universalchess.i18n import t
from universalchess.menus.chromecast_menu import handle_chromecast_menu
from universalchess.services.chromecast import CastBackend
from universalchess.tests.log_records import records_carrying

DEVICE = "Den TV"
LOCAL_IP = "10.0.0.2"
menu_log = logging.getLogger("universalchess.tests.chromecast_menu")


class _CastError(Exception):
    """Stands in for pychromecast.PyChromecastError."""


class _FakeCastService:
    def __init__(self, start_failure=None):
        self.active_devices = []
        self.started = []
        self._start_failure = start_failure

    def start_streaming(self, name):
        if self._start_failure is not None:
            raise self._start_failure
        self.started.append(name)
        return True


class _FakeDisplay:
    def __init__(self):
        self.splash_messages = []

    def clear_widgets(self):
        pass

    def add_widget(self, widget):
        self.splash_messages.append(widget.message)

    def update(self):
        pass


class _FakeBoard:
    SOUND_GENERAL = "general"

    def __init__(self):
        self.display_manager = _FakeDisplay()

    def beep(self, sound):
        pass


class _FakeBrowser:
    def __init__(self, stop_failure=None):
        self._stop_failure = stop_failure

    def stop_discovery(self):
        if self._stop_failure is not None:
            raise self._stop_failure


def _cast(name=DEVICE):
    return SimpleNamespace(device=SimpleNamespace(cast_type="cast", friendly_name=name))


def _discover_by_name(_name):
    msg = "the menu scans for every device, not one by name"
    raise AssertionError(msg)


def _backend(discover_all):
    return CastBackend(
        discover=_discover_by_name,
        discover_all=discover_all,
        errors=(_CastError, OSError),
        local_ip=lambda: LOCAL_IP,
    )


def _failing(error):
    def fail(*_args):
        raise error

    return fail


def _run(choices, *, load_backend, service=None):
    """Run the menu, answering each menu it shows with the next of ``choices``."""
    board = _FakeBoard()
    service = service if service is not None else _FakeCastService()
    shown = []
    remaining = list(choices)

    def show_menu(entries):
        shown.append([entry.key for entry in entries])
        return remaining.pop(0)

    result = handle_chromecast_menu(
        show_menu=show_menu,
        board=board,
        log=menu_log,
        get_chromecast_service=lambda: service,
        get_use_live_board=lambda: True,
        set_use_live_board=lambda _value: None,
        load_backend=load_backend,
        sleep=lambda _seconds: None,
    )
    return result, board.display_manager.splash_messages, shown, service


def test_source_toggle_is_shown_and_toggles_without_discovery():
    """Selecting the Chromecast source row toggles the persisted source setting.

    Regression manifestation: the e-paper menu only lists device actions, so the
    web has a Chromecast source checkbox but the board menu cannot change it; or
    selecting the row continues into discovery instead of saving the setting.
    """
    shown_entries = []
    saved_values = []

    def show_menu(entries):
        shown_entries.append(entries)
        return "SOURCE"

    handle_chromecast_menu(
        show_menu=show_menu,
        board=_FakeBoard(),
        log=menu_log,
        get_chromecast_service=_FakeCastService,
        get_use_live_board=lambda: True,
        set_use_live_board=saved_values.append,
        load_backend=_failing(AssertionError("source toggle must not start discovery")),
        sleep=lambda _seconds: None,
    )

    assert shown_entries, "the Chromecast menu should render an action list"
    assert shown_entries[0][0].key == "SOURCE"
    assert shown_entries[0][0].label == "Stream Board Only"
    assert shown_entries[0][0].icon_name == "checkbox_checked"
    assert saved_values == [False]


def test_a_missing_pychromecast_is_logged_with_its_traceback(caplog):
    """The import error is kept, so a missing zeroconf is not read as pychromecast missing.

    How a regression manifests: no record carries the ImportError (one error
    line naming pychromecast instead), or the menu goes on to a device list.
    """
    missing = ImportError("No module named 'zeroconf'")

    result, splashes, shown, _service = _run(["ADD"], load_backend=_failing(missing))

    assert result is None
    assert len(records_carrying(caplog, missing)) == 1
    assert splashes == [t("chromecast.discovering"), t("chromecast.not_installed")]
    assert shown == [["SOURCE", "ADD"]]


def test_a_refused_discovery_is_a_warning_and_keeps_the_menu_up(caplog):
    """A network that refuses discovery is expected, so it is one warning line.

    How a regression manifests: the call raises, the warning carries a traceback
    or is logged at another level, or the "Discovery failed" splash is missing.
    """
    refused = _CastError("mDNS socket refused")

    result, splashes, shown, _service = _run(
        ["ADD"], load_backend=lambda: _backend(_failing(refused))
    )

    assert result is None
    assert splashes == [t("chromecast.discovering"), t("chromecast.discovery_failed")]
    assert shown == [["SOURCE", "ADD"]]
    failures = [r for r in caplog.records if r.name == menu_log.name]
    assert [r.levelname for r in failures] == ["WARNING"]
    assert records_carrying(caplog, refused) == []


@pytest.mark.parametrize(
    ("discover_all_failing_with", "service_failing_with"),
    [
        (_failing, lambda _defect: _FakeCastService()),
        (
            lambda _defect: lambda: ([_cast()], _FakeBrowser()),
            lambda defect: _FakeCastService(start_failure=defect),
        ),
    ],
    ids=["discovery", "start_streaming"],
)
def test_a_defect_leaves_the_menu_for_the_menu_action_boundary(
    caplog, discover_all_failing_with, service_failing_with
):
    """A defect is reported once, by the boundary around every menu action.

    Starting a stream only launches its thread, and the backend declares the
    errors discovery raises, so anything else here is a defect. How a
    regression manifests: the menu catches it again, so it does not raise here,
    is logged twice, or is shown as an ordinary "Discovery failed".
    """
    defect = TypeError("defect in the Chromecast menu")
    discover_all = discover_all_failing_with(defect)

    with pytest.raises(TypeError) as raised:
        _run(
            ["ADD", DEVICE],
            load_backend=lambda: _backend(discover_all),
            service=service_failing_with(defect),
        )

    assert raised.value is defect
    assert records_carrying(caplog, defect) == []


@pytest.mark.parametrize(
    ("error", "level", "with_traceback"),
    [
        (_CastError("browser already closed"), "DEBUG", False),
        (TypeError("defect stopping discovery"), "ERROR", True),
    ],
    ids=["device_error", "defect"],
)
def test_a_browser_that_will_not_stop_still_lists_the_devices(caplog, error, level, with_traceback):
    """The devices are already collected, so a failed stop costs only a log line.

    How a regression manifests: the call raises before the device list, the
    stream never starts, or the stop failure is logged at the wrong level.
    """
    caplog.set_level(logging.DEBUG)
    found = ([_cast()], _FakeBrowser(stop_failure=error))

    result, _splashes, shown, service = _run(
        ["ADD", DEVICE], load_backend=lambda: _backend(lambda: found)
    )

    assert result is None
    assert shown == [["SOURCE", "ADD"], [DEVICE]]
    assert service.started == [DEVICE]
    stop_records = [r for r in caplog.records if "stop discovery" in r.getMessage()]
    assert [r.levelname for r in stop_records] == [level]
    assert bool(records_carrying(caplog, error)) is with_traceback
