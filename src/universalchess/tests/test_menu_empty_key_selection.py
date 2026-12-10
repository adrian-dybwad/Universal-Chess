# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for selecting a menu entry whose key is the empty string.

An entry key of ``""`` is a legitimate selectable value -- the Basic time-control
preset persists ``game.time_control_preset == ""`` -- not a "no selection"
sentinel. Three places used to coerce a falsy selected key to ``"BACK"``
(``icon_menu`` TICK handling, its blocking ``wait_for_selection``, and
``MenuManager.show_menu``), which silently turned a Basic pick into a back-out so
the value never persisted.

These tests pin that an empty-string selection is delivered as an empty-string
result at every layer.
"""

from universalchess.board import board
from universalchess.epaper.icon_menu import IconMenuEntry, IconMenuWidget
from universalchess.managers.menu import MenuManager


def _entries():
    """A list whose first entry has an empty key (the Basic preset analog)."""
    return [
        IconMenuEntry(key="", label="Basic", icon_name="timer_checked"),
        IconMenuEntry(key="blitz_5_3", label="5|3 Blitz", icon_name="timer_checked"),
    ]


def _widget() -> IconMenuWidget:
    return IconMenuWidget(
        0, 0, 128, 280, lambda *_a, **_k: None, entries=_entries(), selected_index=0
    )


def test_widget_tick_on_empty_key_entry_reports_empty_not_back():
    """Confirming an empty-key entry must record "" as the result, not "BACK".

    Why: the Basic preset row's key is "", and TICK on it must select it (persist
    "") like any other row. How a regression manifests: if the TICK handler treats
    an empty key as falsy and stores "BACK", selecting Basic backs out of the list
    and the preset is never cleared.
    """
    widget = _widget()
    widget.activate()

    widget.handle_key(board.Key.TICK)

    assert widget.wait_for_result() == ""  # the empty key, not "BACK"


def test_blocking_wait_for_selection_returns_an_empty_key_selection():
    """The blocking wait must return the empty key it was given, not "BACK".

    The TICK lands before the wait starts: activating keeps a pending result,
    so the wait returns it at once rather than racing a key-press thread.

    How a regression manifests: wait_for_selection returns "BACK", because it
    coerced every falsy result to BACK.
    """
    widget = _widget()
    widget.activate()
    widget.handle_key(board.Key.TICK)

    assert widget.wait_for_selection(initial_index=0) == ""


class _FakeWidget:
    """Stand-in for IconMenuWidget that returns a scripted result immediately."""

    result = None

    def __init__(self, *_args, entries=None, selected_index=0, **_kwargs):
        self.entries = entries or []
        self.selected_index = selected_index

    def activate(self):
        pass

    def wait_for_result(self):
        return _FakeWidget.result

    def deactivate(self):
        pass

    def get_selected_help(self):
        return None


class _FakeDisplayManager:
    def clear_widgets(self, _addStatusBar=True):
        return None

    def add_widget(self, _widget):
        return None

    def remove_widget(self, _widget):
        return None

    def update(self, _full=False, _immediate=False):
        return None


class _FakeBoard:
    display_manager = _FakeDisplayManager()


def test_show_menu_returns_empty_key_selection_not_back():
    """show_menu must surface an empty-string selection as key "", not "BACK".

    Why: the board select loop persists MenuSelection.key; an empty key (Basic)
    must reach handle_selection so it writes "". How a regression manifests: if
    show_menu coerces the widget's "" result to "BACK", run_menu_loop returns
    before handle_selection runs and the preset is never set to "".
    """
    _FakeWidget.result = ""

    manager = MenuManager(build_menu_widget=_FakeWidget)
    manager.set_board(_FakeBoard())

    result = manager.show_menu(_entries(), initial_index=0)

    assert result.key == ""  # empty selection preserved
    assert result.result_type is None  # not a BACK/exit result
