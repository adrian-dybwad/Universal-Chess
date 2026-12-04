"""How the game DisplayManager handles a failure in the code it calls.

The manager calls into the analysis engine, application callbacks (resume,
the draw-offer resolver, menu results), and widgets at teardown. A failure the
engine reports is an expected condition; a defect anywhere else is logged with
its traceback, once, and the manager goes on where going on is safe.

The manager is built through its constructor with the boundaries replaced:
the e-paper panel and widget painting (``_init_widgets``), the clock service,
the analysis service, and the engine registry, which hands over the analysis
engine handle at once instead of loading an engine.
"""

import threading
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import MagicMock

import chess
import chess.engine
import pytest

import universalchess.managers.display as display_module
from universalchess.managers.display import DisplayManager
from universalchess.services import analysis as analysis_module
from universalchess.state.chess_game import reset_chess_game
from universalchess.tests.log_records import records_carrying

MENU_RESULT_WAIT_SECONDS = 5.0
ANALYSIS_ENGINE_PATH = "/engines/analysis"


class DisplayDefectError(Exception):
    """A defect in code the display manager calls."""


class _Handle:
    """An analysis engine handle whose search raises ``error``."""

    path = ANALYSIS_ENGINE_PATH

    def __init__(self, error: BaseException | None = None):
        self._error = error

    def full_strength_options(self):
        return {}

    def play(self, *_args, **_kwargs):
        raise self._error


@dataclass
class _Registry:
    """An engine registry that hands over ``handle`` as soon as it is asked."""

    handle: _Handle = field(default_factory=_Handle)
    released: list = field(default_factory=list)

    def acquire_async(self, _path, on_ready, **_callbacks):
        on_ready(self.handle)

    def release(self, handle):
        self.released.append(handle)


@dataclass
class _Built:
    manager: DisplayManager
    clock: MagicMock
    registry: _Registry
    panel: MagicMock


@pytest.fixture
def build(monkeypatch):
    """Build a DisplayManager whose analysis engine is ``handle``.

    ``paint`` stands in for ``_init_widgets``, which the manager calls to
    rebuild the game screen; the first paint is deferred, as for a Lichess seek.
    """

    def build_manager(handle: _Handle | None = None, paint=lambda _self: None) -> _Built:
        registry = _Registry(handle or _Handle())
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
        return _Built(manager, clock, registry, panel)

    return build_manager


@pytest.mark.parametrize(
    "error",
    [chess.engine.EngineTerminatedError("engine process died"), TimeoutError()],
    ids=["engine-died", "engine-timed-out"],
)
def test_a_hint_the_engine_cannot_give_is_no_hint(build, error, caplog):
    """An engine that died or timed out gives no hint and a warning, not an error.

    Why: the hint handler is narrowed to the failures an engine reports, and
    those must still read as "no hint". How the regression manifests: the
    engine's error escapes get_hint_move, or nothing is logged.
    """
    manager = build(_Handle(error)).manager

    assert manager.get_hint_move(chess.Board()) is None
    assert any(
        r.levelname == "WARNING" and "hint" in r.getMessage().lower() for r in caplog.records
    )


def test_a_defect_in_the_hint_search_is_not_taken_for_no_hint(build):
    """A defect while searching for a hint is raised, not logged as "no hint".

    Why: the handler caught every exception and logged a one-line warning, so
    a defect looked like an engine that had no move. How the regression
    manifests: get_hint_move returns None instead of raising.
    """
    manager = build(_Handle(DisplayDefectError("defect in the hint search"))).manager

    with pytest.raises(DisplayDefectError):
        manager.get_hint_move(chess.Board())


def test_a_failing_resume_callback_is_logged_with_its_traceback(build, caplog):
    """A resume callback that raises leaves the game resumed and its cause logged.

    Why: the failure was one warning line with no traceback. How the
    regression manifests: the error escapes resume(), the clock is not
    resumed, or no record carries the exception.
    """
    error = DisplayDefectError("defect restoring the move LEDs")

    def failing_callback():
        raise error

    built = build()
    built.manager.set_on_resume(failing_callback)

    built.manager.resume()

    built.clock.resume.assert_called_once()
    assert len(records_carrying(caplog, error)) == 1


class _FakeMenuWidget:
    """A menu widget the test answers with :meth:`select`."""

    def __init__(self):
        self._selection_event = threading.Event()
        self._selection_result = None

    def select(self, result: str) -> None:
        self._selection_result = result
        self._selection_event.set()

    def activate(self):
        pass

    def deactivate(self):
        pass

    def handle_key(self, _key):
        pass


@dataclass
class _Menus:
    """The menus the manager opened, and the results it reported."""

    opened: list = field(default_factory=list)
    results: list = field(default_factory=list)
    answered: threading.Event = field(default_factory=threading.Event)

    def on_result(self, result: str) -> None:
        self.results.append(result)
        self.answered.set()


@pytest.fixture
def menus(monkeypatch):
    """Replace the menu widget with one the test answers."""
    opened = _Menus()

    def open_menu(*_args, **_kwargs):
        menu = _FakeMenuWidget()
        opened.opened.append(menu)
        return menu

    monkeypatch.setattr(display_module, "_IconMenuWidget", open_menu)
    monkeypatch.setattr(display_module, "_IconMenuEntry", SimpleNamespace)
    monkeypatch.setattr(display_module.board, "beep", lambda *_args: None)
    return opened


def test_a_failing_draw_offer_resolver_accepts_the_draw_and_logs_its_traceback(
    build, menus, caplog
):
    """A resolver that raises accepts the draw, and its cause is kept.

    Why: accepting is the documented fallback so the game is not stranded in
    the menu, but the failure was one warning line with no traceback. How the
    regression manifests: the callback sees something other than "draw", or
    no record carries the exception.
    """
    error = DisplayDefectError("defect asking the engine about the draw")

    def failing_resolver():
        raise error

    manager = build().manager
    manager.set_draw_offer_resolver(failing_resolver)
    manager.show_back_menu(menus.on_result)
    (menu,) = menus.opened

    menu.select("draw")

    assert menus.answered.wait(MENU_RESULT_WAIT_SECONDS)
    assert menus.results == ["draw"]
    assert len(records_carrying(caplog, error)) == 1


def _open_back_menu(manager, on_result):
    manager.show_back_menu(on_result)


def _open_king_lift_menu(manager, on_result):
    manager.show_king_lift_resign_menu(chess.WHITE, on_result)


def _open_move_list_menu(manager, on_result):
    manager.show_move_list_action_menu(on_result, takeback_enabled=True)


@pytest.mark.parametrize("open_menu", [_open_back_menu, _open_king_lift_menu, _open_move_list_menu])
def test_a_defect_finishing_a_menu_cancels_it_and_logs_its_traceback(
    build, menus, caplog, capsys, open_menu
):
    """A defect while finishing an in-game menu cancels it and is logged once.

    Why: each menu's wait thread logged one error line and printed the
    traceback to stderr, outside the log. How the regression manifests: the
    callback never sees "cancel", the menu stays active, no record carries
    the exception, or a traceback is printed to stderr.
    """
    error = DisplayDefectError("defect rebuilding the board")

    def failing_rebuild(_self):
        raise error

    manager = build(paint=failing_rebuild).manager
    open_menu(manager, menus.on_result)
    (menu,) = menus.opened

    menu.select("BACK")

    assert menus.answered.wait(MENU_RESULT_WAIT_SECONDS)
    assert menus.results == ["cancel"]
    assert manager.is_menu_active() is False
    assert len(records_carrying(caplog, error)) == 1
    assert "Traceback" not in capsys.readouterr().err


class _Widget:
    """A game widget whose cleanup records the call, or raises ``error``."""

    def __init__(self, error: BaseException | None = None):
        self._error = error
        self.cleaned_up = False

    def cleanup(self):
        self.cleaned_up = True
        if self._error is not None:
            raise self._error


WIDGET_ATTRIBUTES = [
    "chess_board_widget",
    "analysis_widget",
    "move_list_widget",
    "game_over_widget",
]


@pytest.mark.parametrize("failing_attribute", WIDGET_ATTRIBUTES)
def test_a_widget_failing_its_cleanup_does_not_stop_the_rest_of_teardown(
    build, caplog, failing_attribute
):
    """A widget whose cleanup raises is logged with its traceback, and teardown goes on.

    Why: the widget cleanups logged a failure at debug level with no
    traceback, so a defect leaving a widget subscribed to the game state went
    unseen. How the regression manifests: no record carries the exception,
    another widget is not cleaned up, the clock is not stopped, the engine is
    not released, or the display is not cleared.
    """
    error = DisplayDefectError(f"defect in {failing_attribute} cleanup")
    widgets = {
        attribute: _Widget(error if attribute == failing_attribute else None)
        for attribute in WIDGET_ATTRIBUTES
    }
    built = build()
    for attribute, widget in widgets.items():
        setattr(built.manager, attribute, widget)

    built.manager.cleanup(for_shutdown=True)

    assert len(records_carrying(caplog, error)) == 1
    assert all(widget.cleaned_up for widget in widgets.values())
    built.clock.stop.assert_called_once()
    assert built.registry.released == [built.registry.handle]
    built.panel.clear_widgets.assert_called_once_with(addStatusBar=False)
