# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Build a game DisplayManager through its constructor with its boundaries replaced.

The replaced boundaries are the e-paper panel and widget painting
(``_init_widgets``), the clock service, the analysis service, and the engine
registry, which hands over the analysis engine handle at once instead of
loading an engine. ``answerable_menus`` replaces the in-game menu widget with
one the test answers.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import MagicMock

import universalchess.managers.display as display_module
from universalchess.managers.display import DisplayManager
from universalchess.services import analysis as analysis_module
from universalchess.state.chess_game import reset_chess_game

ANALYSIS_ENGINE_PATH = "/engines/analysis"


class Handle:
    """An analysis engine handle whose search raises ``error``."""

    path = ANALYSIS_ENGINE_PATH

    def __init__(self, error: BaseException | None = None):
        self._error = error

    def full_strength_options(self):
        return {}

    def play(self, *_args, **_kwargs):
        raise self._error


@dataclass
class Registry:
    """An engine registry that hands over ``handle`` as soon as it is asked."""

    handle: Handle = field(default_factory=Handle)
    released: list = field(default_factory=list)

    def acquire_async(self, _path, on_ready, **_callbacks):
        on_ready(self.handle)

    def release(self, handle):
        self.released.append(handle)


@dataclass
class Built:
    manager: DisplayManager
    clock: MagicMock
    registry: Registry
    panel: MagicMock


def build_display_manager(
    monkeypatch,
    handle: Handle | None = None,
    paint: Callable[[DisplayManager], None] = lambda _self: None,
) -> Built:
    """Build a DisplayManager whose analysis engine is ``handle``.

    ``paint`` stands in for ``_init_widgets``, which the manager calls to
    rebuild the game screen; the first paint is deferred, as for a Lichess seek.
    """
    registry = Registry(handle or Handle())
    clock = MagicMock()
    panel = MagicMock()
    monkeypatch.setattr(display_module, "get_chess_game", reset_chess_game)
    monkeypatch.setattr(display_module, "get_chess_clock_service", lambda: clock)
    monkeypatch.setattr(display_module, "get_engine_registry", lambda: registry)
    monkeypatch.setattr(analysis_module, "get_analysis_service", MagicMock)
    monkeypatch.setattr(display_module.board, "display_manager", panel)
    monkeypatch.setattr(DisplayManager, "_init_widgets", paint)
    monkeypatch.setattr(DisplayManager, "sync_clock_refresh_mode", lambda _self: None)
    manager = DisplayManager(analysis_engine_path=ANALYSIS_ENGINE_PATH, defer_widgets=True)
    return Built(manager, clock, registry, panel)


class AnswerableMenu:
    """A menu widget the test answers with :meth:`select`.

    ``entries`` are the rows shown and ``selected_index`` the row focused first.
    """

    def __init__(self, entries, selected_index=None):
        self.entries = entries
        self.selected_index = selected_index
        self._selection_event = threading.Event()
        self._selection_result = None

    def select(self, result: str) -> None:
        self._selection_result = result
        self._selection_event.set()

    def wait_for_result(self) -> str:
        self._selection_event.wait()
        return self._selection_result

    def activate(self):
        pass

    def deactivate(self):
        pass

    def handle_key(self, _key):
        pass


@dataclass
class AnswerableMenus:
    """The menus the manager opened, and the results it reported."""

    opened: list = field(default_factory=list)
    results: list = field(default_factory=list)
    answered: threading.Event = field(default_factory=threading.Event)

    def on_result(self, result: str) -> None:
        self.results.append(result)
        self.answered.set()


def answerable_menus(monkeypatch) -> AnswerableMenus:
    """Replace the in-game menu widget with an :class:`AnswerableMenu` per menu opened."""
    menus = AnswerableMenus()

    def open_menu(*_args, entries=None, selected_index=None, **_kwargs):
        menu = AnswerableMenu(entries, selected_index)
        menus.opened.append(menu)
        return menu

    monkeypatch.setattr(display_module, "IconMenuWidget", open_menu)
    monkeypatch.setattr(display_module, "IconMenuEntry", SimpleNamespace)
    monkeypatch.setattr(display_module.board, "beep", lambda *_args: None)
    return menus
