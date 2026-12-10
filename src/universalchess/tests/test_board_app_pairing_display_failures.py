# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How Bluetooth pairing and its on-board prompts report a failure.

The board shows a keyboard's passkey, asks Pair/Reject for an incoming pairing,
shows help and System Info dialogs over a menu, pairs a keyboard the web asked
for, and lists paired devices. Each caught every exception around its display
or BlueZ work and logged one line, some at debug, none with a traceback, and the
paired-device list did not catch BlueZ failing to answer at all.

A display defect in a prompt that must not stop pairing or strand the menu is
now logged with its traceback. BlueZ failing to answer, or a web request naming
an invalid address, is a warning. A beep defect raises, like any other defect
in the prompt, and the prompt still releases its lock.

The display manager is replaced on ``board``, the BlueZ manager and menu
manager on ``board_app``: the handlers read them as module globals, which is
how the existing board_app tests reach them.
"""

import logging
from types import SimpleNamespace

import pytest

from universalchess.app import board_app
from universalchess.app.app_services import AppServices
from universalchess.app.board_app import (
    _build_bluetooth_context,
    _confirm_pairing_on_board,
    _modals,
    _on_display_passkey,
    _pairing_confirm_lock,
    _show_dialog,
    _start_web_pairing,
)
from universalchess.board import board
from universalchess.i18n import t
from universalchess.managers.bluez_pairing import BluezUnavailableError
from universalchess.utils.holders import Cell

ADDRESS = "AA:BB:CC:DD:EE:FF"
PASSKEY = "123456"
# Bounds the Pair/Reject wait so a test sees the timeout path in milliseconds.
PAIRING_TIMEOUT_SECONDS = 0.05
NOT_RESPONDING_KEY = "bluetooth.not_responding"


class _DisplayDefectError(RuntimeError):
    """Stands in for a programming error in the display path."""


class _Display:
    """An initialized display manager whose add or remove raises ``error``."""

    initialized = True

    def __init__(self, *, add_error=None, remove_error=None):
        self.add_error = add_error
        self.remove_error = remove_error
        self.widgets = []

    def add_widget(self, widget):
        if self.add_error is not None:
            raise self.add_error
        self.widgets.append(widget)

    def remove_widget(self, _widget):
        if self.remove_error is not None:
            raise self.remove_error

    def update(self, *_args, **_kwargs):
        return None


class _Dialog:
    """A dialog the user has already dismissed."""

    def wait_for_dismiss(self):
        return None


class _ImmediateThread:
    """Runs the target on start(), so the pairing worker finishes inside the test."""

    def __init__(self, target, **_kwargs):
        self._target = target

    def start(self):
        self._target()


class _BluezManager:
    """A BlueZ manager whose list and pair calls raise ``error``."""

    def __init__(self, error):
        self.error = error

    def list_paired_devices(self):
        raise self.error

    def pair_keyboard(self, _address):
        raise self.error


def _at_least(caplog, level) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= level]


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.fixture
def records(caplog):
    # board_app logs through the root logger.
    caplog.set_level(logging.DEBUG)
    return caplog


@pytest.fixture
def quick_prompt(monkeypatch):
    monkeypatch.setattr(board, "beep", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr(board_app, "PAIRING_CONFIRM_TIMEOUT_SECONDS", PAIRING_TIMEOUT_SECONDS)


def _assert_prompt_released():
    assert _modals.pairing_confirm.widget is None
    assert _pairing_confirm_lock.acquire(blocking=False)
    _pairing_confirm_lock.release()


def test_a_passkey_display_defect_is_logged_with_its_traceback(monkeypatch, records):
    """A defect showing the passkey is an error with a traceback, not raised.

    Why: the BlueZ agent calls this mid-pairing, so it must not raise, but the
    defect was one error line with no traceback. How the regression manifests:
    the ERROR record has no exc_info, or the call raises.
    """
    error = _DisplayDefectError()
    monkeypatch.setattr(board, "display_manager", _Display(add_error=error), raising=False)
    monkeypatch.setattr(board_app, "_active_passkey_widget", Cell(None))

    _on_display_passkey(PASSKEY)

    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is error


@pytest.mark.usefixtures("quick_prompt")
def test_a_defect_removing_the_pairing_prompt_is_logged_and_the_prompt_is_released(
    monkeypatch, records
):
    """A defect taking the Pair/Reject prompt down is an error with a traceback.

    Why: the answer must still be returned and the prompt's lock released, or
    every later pairing is refused; the defect was one error line with no
    traceback. How the regression manifests: no exc_info, the call raises, or
    the lock is still held.
    """
    error = _DisplayDefectError()
    monkeypatch.setattr(board, "display_manager", _Display(remove_error=error), raising=False)

    accepted = _confirm_pairing_on_board(PASSKEY)

    assert accepted is False
    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is error
    _assert_prompt_released()


@pytest.mark.usefixtures("quick_prompt")
def test_a_beep_defect_raises_and_the_prompt_is_released(monkeypatch):
    """A defect in the prompt's beep raises, like any other defect in the prompt.

    Why: the beep only queues a serial command, which cannot fail for an
    outside reason, and its handler hid a defect behind a debug line. How the
    regression manifests: the call returns after the timeout, or the lock is
    still held after the raise.
    """
    error = _DisplayDefectError()

    def beep(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(board, "display_manager", _Display(), raising=False)
    monkeypatch.setattr(board, "beep", beep, raising=False)

    with pytest.raises(_DisplayDefectError):
        _confirm_pairing_on_board(PASSKEY)

    _assert_prompt_released()


def test_a_defect_removing_a_dialog_is_logged_and_the_menu_is_restored(monkeypatch, records):
    """A defect taking a help or System Info dialog down is an error with a traceback.

    Why: the dialog runs inside show_menu, so a raise would unwind the menu
    under it, and from the root menu end the app; the defect was a debug line.
    How the regression manifests: no ERROR record with exc_info, or the help
    overlay still routes keys to the dialog.
    """
    error = _DisplayDefectError()
    monkeypatch.setattr(board, "display_manager", _Display(remove_error=error), raising=False)

    _show_dialog(lambda _update: _Dialog())

    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is error
    assert _modals.help_dialog.widget is None


@pytest.mark.parametrize(
    ("error", "level", "traced"),
    [
        (ValueError(f"Invalid MAC address format: {ADDRESS}"), logging.WARNING, False),
        (BluezUnavailableError("org.bluez.Error.NotReady"), logging.WARNING, False),
        (_DisplayDefectError(), logging.ERROR, True),
    ],
    ids=["invalid-address", "bluez-unavailable", "defect"],
)
def test_a_web_pairing_failure_is_logged_by_cause(monkeypatch, records, error, level, traced):
    """A web keyboard pairing that raises is one record whose level names the cause.

    Why: an invalid address from the web or BlueZ not answering is expected and
    is a warning; anything else is a defect and needs its traceback, but every
    failure was the same warning. How the regression manifests: the defect
    case has no ERROR record or no exc_info, or an expected case gains one.
    """
    monkeypatch.setattr(board_app, "threading", SimpleNamespace(Thread=_ImmediateThread))
    monkeypatch.setattr(
        board_app, "_services", AppServices(bluez_pairing_manager=_BluezManager(error))
    )
    monkeypatch.setattr(board, "display_manager", None, raising=False)

    _start_web_pairing(ADDRESS)

    failures = _at_least(records, logging.WARNING)
    assert len(failures) == 1
    assert failures[0].levelno == level
    assert ADDRESS in failures[0].getMessage()
    if traced:
        assert failures[0].exc_info[1] is error
    else:
        assert failures[0].exc_info is None


def test_the_paired_list_says_bluetooth_is_not_responding(monkeypatch, records):
    """BlueZ failing to answer lists one non-selectable "not responding" row.

    Why: the list raised, which closed the Bluetooth menu with "Action failed"
    and a traceback for an outside condition; "No devices" would be false. How
    the regression manifests: provide() raises, or the rows differ.
    """
    monkeypatch.setattr(
        board_app,
        "_services",
        AppServices(bluez_pairing_manager=_BluezManager(BluezUnavailableError("NotReady"))),
    )

    rows = _build_bluetooth_context().provide("bluetooth_paired_devices")

    assert [(row.key, row.label, row.selectable) for row in rows] == [
        ("__none__", t(NOT_RESPONDING_KEY), False)
    ]
    assert len(_warnings(records)) == 1
    assert _at_least(records, logging.ERROR) == []


def test_selecting_a_device_says_bluetooth_is_not_responding(monkeypatch, records):
    """BlueZ failing to answer a device selection shows "not responding" and stays.

    Why: the action raised to the menu boundary, which showed "Action failed"
    and logged a traceback for an outside condition. How the regression
    manifests: the error shown is "Action failed", or an ERROR record appears.
    """
    shown = []
    monkeypatch.setattr(
        board_app,
        "_services",
        AppServices(
            bluez_pairing_manager=_BluezManager(BluezUnavailableError("NotReady")),
            menu_manager=SimpleNamespace(show_error=shown.append),
        ),
    )

    result = _build_bluetooth_context().run_action("bluetooth_device_select", ADDRESS)

    assert result is None
    assert shown == [t(NOT_RESPONDING_KEY)]
    assert len(_warnings(records)) == 1
    assert _at_least(records, logging.ERROR) == []
