"""Build a game DisplayManager through its constructor with its boundaries replaced.

The replaced boundaries are the e-paper panel and widget painting
(``_init_widgets``), the clock service, the analysis service, and the engine
registry, which hands over the analysis engine handle at once instead of
loading an engine.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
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
    monkeypatch.setattr(display_module, "_load_widgets", lambda: None)
    monkeypatch.setattr(display_module, "get_chess_clock_service", lambda: clock)
    monkeypatch.setattr(display_module, "get_engine_registry", lambda: registry)
    monkeypatch.setattr(analysis_module, "get_analysis_service", MagicMock)
    monkeypatch.setattr(display_module.board, "display_manager", panel)
    monkeypatch.setattr(DisplayManager, "_init_widgets", paint)
    monkeypatch.setattr(DisplayManager, "sync_clock_refresh_mode", lambda _self: None)
    manager = DisplayManager(analysis_engine_path=ANALYSIS_ENGINE_PATH, defer_widgets=True)
    return Built(manager, clock, registry, panel)
