# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for which consumer is offered a board key, and the recovery counter.

The router used to reset the recovery counter in nineteen separate branches. A
branch that handled a key but forgot the reset left the counter climbing on keys
that were working, and after five of them the board abandoned the game and jumped
to the main menu on its own. These tests pin the invariant the refactor makes
structural: a key some consumer took resets the counter, and only a key nobody
took advances it.
"""

from types import SimpleNamespace

import chess
import pytest

from universalchess.app import board_app
from universalchess.app.app_services import AppServices
from universalchess.app.game_runtime import GameRuntime
from universalchess.app.key_recovery import KeyRecovery
from universalchess.app.lifecycle import Lifecycle
from universalchess.app.modals import Modals
from universalchess.app.pending_work import PendingWork
from universalchess.app.session import AppState, Session
from universalchess.board import board
from universalchess.managers.game.coach_coordinator import LOADING_TEXT, UNAVAILABLE_TEXT
from universalchess.managers.hint_lines import HintLines, HintMove
from universalchess.state.chess_game import reset_chess_game

# In a game, UP and DOWN are offered to the move list first and fall through to
# the controller when no move is selected, so DOWN reaches the controller without
# triggering a branch of its own. BACK is avoided in those tests because it also
# decides whether to leave the game.
KEY_TO_CONTROLLER = board.Key.DOWN

# Keys only arrive through a board controller, so one is always present.
pytestmark = pytest.mark.usefixtures("mock_controller")


class _Widget:
    """A menu widget that either takes keys or refuses them all."""

    def __init__(self, *, takes: bool = True):
        self._takes = takes
        self.seen = []

    def handle_key(self, key_id):
        self.seen.append(key_id)
        return self._takes


class _MenuManager:
    """The parts of MenuManager the key router uses."""

    def __init__(self, widget=None, *, loading=False):
        self.active_widget = widget
        self.is_loading = loading
        self.queued = []
        self.cancelled = []

    def queue_key(self, key_id):
        self.queued.append(key_id)
        return True

    def cancel_selection(self, reason):
        self.cancelled.append(reason)

    def handle_if_active(self, _key_id):
        return False


class _DisplayManager:
    """A game display whose overlay menu can be made active."""

    def __init__(self, *, menu_active=False):
        self._menu_active = menu_active
        self.seen = []
        self.coach_pages_requested = 0
        # The ? hint: what step_hint and open_hint_tip answer, the move
        # request_hint produces, and what the router asked for.
        self.hint_step_result = None
        self.hint_tip_result = None
        self.hint_best_move = None
        self.hint_steps = []
        self.analysis_steps = []
        self.hint_lines_shown = []
        self.hint_tips_opened = []
        self.hint_tips_shown = []

    def is_menu_active(self):
        return self._menu_active

    def handle_key(self, key_id):
        self.seen.append(key_id)

    def is_move_review_active(self):
        return False

    def page_coach_text(self):
        self.coach_pages_requested += 1
        return True

    def is_hint_showing(self):
        return False

    def step_hint(self, direction):
        self.hint_steps.append(direction)
        return self.hint_step_result

    def step_analysis_selection(self, direction):
        self.analysis_steps.append(direction)
        return False

    def request_hint(self, _board_obj, on_hint):
        on_hint(self.hint_best_move)

    def show_hint_lines(self, board_obj, best_move, line_count, *, tip_available):
        self.hint_lines_shown.append((board_obj.fen(), best_move, line_count, tip_available))

    def open_hint_tip(self, loading_text):
        self.hint_tips_opened.append(loading_text)
        return self.hint_tip_result

    def show_hint_tip(self, hint, text):
        self.hint_tips_shown.append((hint, text))

    def cleanup(self, **kwargs):
        pass


class _Controller:
    """The game controller, which takes any key that reaches it."""

    def __init__(self):
        self.seen = []

    def on_key_event(self, key_id):
        self.seen.append(key_id)

    def cleanup(self):
        pass


class _ConnectionManager:
    """Only the teardown call the recovery path makes."""

    def __init__(self):
        self.cleared = 0

    def clear_handler(self):
        self.cleared += 1


@pytest.fixture
def app(monkeypatch):
    """Replace the application's routing collaborators with inspectable stubs.

    The session, runtime, modals and recovery counter are real instances of the
    production classes, so the priority order under test is the real one rather
    than a reimplementation of it.
    """
    monkeypatch.setattr(board_app, "_session", Session())
    monkeypatch.setattr(board_app, "_game", GameRuntime())
    monkeypatch.setattr(board_app, "_modals", Modals())
    monkeypatch.setattr(board_app, "_key_recovery", KeyRecovery())
    monkeypatch.setattr(board_app, "_lifecycle", Lifecycle())
    monkeypatch.setattr(board_app, "_pending", PendingWork())
    monkeypatch.setattr(
        board_app, "_services", AppServices(connection_manager=_ConnectionManager())
    )
    return board_app


def _in_game(app, *, menu_active=False, controller=True):
    """Put the application on the game screen with a display and controller."""
    app._session.enter_game()
    app._game.display = _DisplayManager(menu_active=menu_active)
    if controller:
        app._game.controller = _Controller()
    return app._game


class TestKeysThatReachAConsumer:
    def test_a_menu_widget_that_takes_the_key_clears_the_counter(self, app):
        # The commonest path: any press in a menu. If the reset is lost here the
        # counter climbs during ordinary navigation and the board resets itself to
        # the main menu after five presses.
        app._key_recovery.unhandled_count = 3
        widget = _Widget(takes=True)
        app._services.menu_manager = _MenuManager(widget)

        app.key_callback(board.Key.DOWN)

        assert widget.seen == [board.Key.DOWN]
        assert app._key_recovery.unhandled_count == 0

    def test_a_loading_menu_queues_the_key_and_clears_the_counter(self, app):
        # Keys pressed while a menu is still building are replayed once it loads,
        # which counts as handled. Treating them as unhandled would punish the user
        # for pressing during a slow load - exactly when they press most.
        app._key_recovery.unhandled_count = 4
        manager = _MenuManager(_Widget(takes=False), loading=True)
        app._services.menu_manager = manager

        app.key_callback(board.Key.UP)

        assert manager.queued == [board.Key.UP]
        assert app._key_recovery.unhandled_count == 0

    def test_play_in_the_menu_cancels_it_and_clears_the_counter(self, app, monkeypatch):
        # PLAY leaves the menu to start or resume a game, capturing where the menu
        # was on the way out. It counts as handled even though no widget saw it.
        app._key_recovery.unhandled_count = 1
        captured = []
        monkeypatch.setattr(board_app, "_capture_menu_for_resume", lambda: captured.append(True))
        manager = _MenuManager(_Widget(takes=False))
        app._services.menu_manager = manager

        app.key_callback(board.Key.PLAY)

        assert manager.cancelled == ["PLAY"]
        assert captured == [True]
        assert app._key_recovery.unhandled_count == 0

    def test_the_game_controller_taking_the_key_clears_the_counter(self, app):
        # In a game most keys go to the controller, which reports nothing back. The
        # router must count that as handled; if it does not, five presses during
        # play tear the game down underneath the user.
        app._key_recovery.unhandled_count = 2
        runtime = _in_game(app)

        app.key_callback(KEY_TO_CONTROLLER)

        assert runtime.controller.seen == [KEY_TO_CONTROLLER]
        assert app._key_recovery.unhandled_count == 0

    def test_a_game_overlay_is_offered_the_key_before_the_game(self, app):
        # The resign/draw and promotion overlays are drawn by the display manager
        # and must be offered keys first; otherwise OK full-refreshes the panel
        # instead of confirming the choice the user is looking at.
        runtime = _in_game(app, menu_active=True)

        app.key_callback(board.Key.TICK)

        assert runtime.display.seen == [board.Key.TICK]
        assert runtime.controller.seen == []
        assert app._key_recovery.unhandled_count == 0

    def test_a_long_play_shutdown_request_is_never_counted_unhandled(self, app):
        # LONG_PLAY is consumed before any consumer is consulted, because the main
        # loop -- not this thread -- performs the shutdown. Counting it unhandled
        # would race the recovery against the power-off.
        app._key_recovery.unhandled_count = 4
        manager = _MenuManager(_Widget(takes=False))
        app._services.menu_manager = manager

        app.key_callback(board.Key.LONG_PLAY)

        assert app._lifecycle.shutdown_requested
        assert manager.cancelled == ["SHUTDOWN"]
        assert app._key_recovery.unhandled_count == 0

    def test_a_long_tick_with_nothing_to_open_is_consumed_quietly(self, app):
        # A held OK opens the take-back overlay only during move review. Everywhere
        # else it does nothing, but it must still count as handled, or holding OK
        # five times recovers the board for no reason.
        app._key_recovery.unhandled_count = 4
        app._services.menu_manager = _MenuManager(_Widget(takes=False))

        app.key_callback(board.Key.LONG_TICK)

        assert app._key_recovery.unhandled_count == 0


class _GameManager:
    """The engine-wait surface of GameManager the key router uses."""

    def __init__(self, *, engine_waits):
        self.engine_waits_after_takeback = engine_waits
        self.engines_let_move = 0

    def let_waiting_engine_move(self):
        self.engines_let_move += 1
        self.engine_waits_after_takeback = False
        return True


def _in_game_with_engine(app, *, engine_waits):
    runtime = _in_game(app)
    runtime.protocol = SimpleNamespace(game_manager=_GameManager(engine_waits=engine_waits))
    return runtime


class TestTickWhileTheEngineWaits:
    def test_tick_lets_the_waiting_engine_move_instead_of_paging_the_coach(self, app):
        # After its reply is taken back by hand the engine waits, and the alert
        # strip says TICK lets it move. If TICK still pages the coach text, the
        # engine never moves and the instruction on screen is false.
        runtime = _in_game_with_engine(app, engine_waits=True)

        app.key_callback(board.Key.TICK)

        assert runtime.protocol.game_manager.engines_let_move == 1
        assert runtime.display.coach_pages_requested == 0
        assert runtime.display.hint_tips_opened == []
        assert runtime.controller.seen == []

    def test_tick_pages_the_coach_when_no_engine_waits(self, app):
        # A guard on the scope: TICK keeps its coach paging the rest of the time.
        # If the wait check misreads the state, TICK asks the engine to move in
        # the middle of the human's turn.
        runtime = _in_game_with_engine(app, engine_waits=False)

        app.key_callback(board.Key.TICK)

        assert runtime.protocol.game_manager.engines_let_move == 0
        assert runtime.display.coach_pages_requested == 1


class _HumanPlayer:
    """A player who leaves ? to the engine hint (not Hand+Brain)."""

    def help_key_result(self, _board):
        return None


E4 = chess.Move.from_uci("e2e4")
D4 = chess.Move.from_uci("d2d4")
SHOWING_D4 = HintLines(fen=chess.STARTING_FEN, entries=(HintMove(E4), HintMove(D4)), index=1)


def _in_game_with_hint(app, monkeypatch, *, line_count=None, coach_configured=True):
    """On the game screen, with the hint's coach remarks recorded instead of fetched.

    Each recorded request is ``(fen, move_uci, keyword arguments)``.
    """
    reset_chess_game()
    runtime = _in_game(app)
    player_manager = SimpleNamespace(get_current_player=lambda _board: _HumanPlayer())
    runtime.protocol = SimpleNamespace(
        game_manager=SimpleNamespace(
            player_manager=player_manager, engine_waits_after_takeback=False
        )
    )
    coach_requests = []
    monkeypatch.setattr(
        app,
        "_show_hint_coach_async",
        lambda _display, fen, move_uci, **kwargs: coach_requests.append((fen, move_uci, kwargs)),
    )
    monkeypatch.setattr(
        app, "_coach_config", lambda: SimpleNamespace(is_configured=lambda: coach_configured)
    )
    if line_count is not None:
        monkeypatch.setattr(app, "_game_settings_dict", lambda: {"hint_multipv": line_count})
    return runtime, coach_requests


class TestHintMoves:
    @pytest.mark.parametrize(
        ("coach_configured", "tip_available"),
        [(True, True), (False, False)],
        ids=["coach", "no-coach"],
    )
    def test_help_lists_the_setting_s_moves_and_leaves_the_tip_to_tick(
        self, app, monkeypatch, coach_configured, tip_available
    ):
        # The hint_multipv game setting is the number of moves ? offers, and the
        # list names TICK only when a coach can answer it. With a list, the tip
        # waits for TICK on the selected move. If the router drops the count, the
        # hint offers a fixed count whatever the menu says; if it still fetches a
        # tip, the coach panel covers the list the player asked for.
        line_count = 7
        runtime, coach_requests = _in_game_with_hint(
            app, monkeypatch, line_count=line_count, coach_configured=coach_configured
        )
        runtime.display.hint_best_move = E4

        app.key_callback(board.Key.HELP)

        assert runtime.display.hint_lines_shown == [
            (chess.STARTING_FEN, E4, line_count, tip_available)
        ]
        assert coach_requests == []

    def test_help_with_a_setting_of_one_shows_the_tip_at_once(self, app, monkeypatch):
        # A single-move hint has no list, so the tip still arrives on its own, as
        # it did before the list existed. Regression manifests as the setting of
        # 1 losing its coach tip.
        runtime, coach_requests = _in_game_with_hint(app, monkeypatch, line_count=1)
        runtime.display.hint_best_move = E4

        app.key_callback(board.Key.HELP)

        assert runtime.display.hint_lines_shown == [(chess.STARTING_FEN, E4, 1, False)]
        assert coach_requests == [(chess.STARTING_FEN, "e2e4", {})]

    @pytest.mark.parametrize(
        ("key", "direction"), [(board.Key.DOWN, 1), (board.Key.UP, -1)], ids=["down", "up"]
    )
    def test_up_down_step_a_showing_hint_instead_of_the_move_list(
        self, app, monkeypatch, key, direction
    ):
        # While a multi-move hint shows, UP/DOWN pick the next or previous move
        # and fetch no tip, which waits for TICK. If the move list took the key,
        # the hint's further moves could never be seen; a fetch per step would
        # spend a coach request on every move the player passes over.
        runtime, coach_requests = _in_game_with_hint(app, monkeypatch)
        runtime.display.hint_step_result = SHOWING_D4

        app.key_callback(key)

        assert runtime.display.hint_steps == [direction]
        assert runtime.display.analysis_steps == []
        assert runtime.controller.seen == []
        assert coach_requests == []

    def test_up_down_step_the_move_list_when_no_hint_moves_are_showing(self, app, monkeypatch):
        # step_hint answers None with no hint or a single-move hint, and the keys
        # keep their move-list review. If the router consumed them anyway, the
        # move list would stop responding.
        runtime, coach_requests = _in_game_with_hint(app, monkeypatch)

        app.key_callback(board.Key.DOWN)

        assert runtime.display.hint_steps == [1]
        assert runtime.display.analysis_steps == [1]
        assert coach_requests == []

    def test_tick_opens_the_coach_tip_for_the_selected_hint_move(self, app, monkeypatch):
        # TICK on the list shows the loading text at once and fetches the tip for
        # the selected move, delivered through show_hint_tip so a late tip for a
        # move no longer selected is dropped. Regression manifests as TICK paging
        # or refreshing instead, the tip fetched for another move, or the tip
        # shown without the selection check.
        runtime, coach_requests = _in_game_with_hint(app, monkeypatch)
        runtime.display.hint_tip_result = SHOWING_D4

        app.key_callback(board.Key.TICK)

        assert runtime.display.hint_tips_opened == [LOADING_TEXT]
        assert runtime.display.coach_pages_requested == 0
        [(fen, move_uci, kwargs)] = coach_requests
        assert (fen, move_uci) == (chess.STARTING_FEN, "d2d4")
        assert kwargs["unavailable_text"] == UNAVAILABLE_TEXT
        kwargs["show"]("Claim the centre.")
        assert runtime.display.hint_tips_shown == [(SHOWING_D4, "Claim the centre.")]

    @pytest.mark.parametrize(
        ("coach_configured", "tips_opened"),
        [(True, [LOADING_TEXT]), (False, [])],
        ids=["no-hint-or-tip-already-open", "no-coach"],
    )
    def test_tick_pages_when_there_is_no_tip_to_open(
        self, app, monkeypatch, coach_configured, tips_opened
    ):
        # With no hint, a tip already open, or no coach, TICK keeps paging the
        # coach text (or refreshing). Regression manifests as TICK doing nothing,
        # or touching the board area with no coach to fill it.
        runtime, coach_requests = _in_game_with_hint(
            app, monkeypatch, coach_configured=coach_configured
        )

        app.key_callback(board.Key.TICK)

        assert runtime.display.hint_tips_opened == tips_opened
        assert runtime.display.coach_pages_requested == 1
        assert coach_requests == []


class TestKeysThatReachNobody:
    def test_a_menu_with_no_widget_counts_the_key_as_unhandled(self, app):
        # The state this recovery exists for: the menu is on screen but nothing is
        # listening, so the board appears dead. The count must advance, or the
        # recovery never fires and the board stays dead until it is power-cycled.
        app._services.menu_manager = _MenuManager(widget=None)

        app.key_callback(board.Key.DOWN)

        assert app._key_recovery.unhandled_count == 1

    def test_a_widget_that_refuses_the_key_counts_it_as_unhandled(self, app):
        # A widget present but declining every key is the same dead board from the
        # user's side, so it must count the same way.
        widget = _Widget(takes=False)
        app._services.menu_manager = _MenuManager(widget)

        app.key_callback(board.Key.DOWN)

        assert widget.seen == [board.Key.DOWN]
        assert app._key_recovery.unhandled_count == 1

    def test_the_game_screen_with_no_game_counts_the_key_as_unhandled(self, app):
        # GAME state with neither controller nor protocol should not happen; when it
        # does the board shows a game it cannot play, and only the count gets the
        # user back to the menu.
        app._session.enter_game()
        app._game.display = _DisplayManager()

        app.key_callback(KEY_TO_CONTROLLER)

        assert app._key_recovery.unhandled_count == 1

    def test_five_keys_that_reach_nobody_recover_to_the_menu(self, app):
        # The recovery itself: the game is torn down, the menu is shown, and the
        # count restarts so the next stall needs another five presses rather than
        # firing on the first. Below the threshold the screen must not change.
        app._session.enter_game()
        app._game.display = _DisplayManager()

        for press in range(KeyRecovery.THRESHOLD - 1):
            app.key_callback(KEY_TO_CONTROLLER)
            assert app._session.state is AppState.GAME, f"recovered early on press {press + 1}"

        app.key_callback(KEY_TO_CONTROLLER)

        assert app._session.state is AppState.MENU
        assert app._key_recovery.unhandled_count == 0
        assert app._services.connection_manager.cleared == 1
        assert not app._game.is_running

    def test_one_handled_key_resets_a_partial_count(self, app):
        # Recovery must need five *consecutive* misses. A counter that only ever
        # climbs eventually fires during normal use, tearing down a working game.
        widget = _Widget(takes=False)
        app._services.menu_manager = _MenuManager(widget)
        for _ in range(KeyRecovery.THRESHOLD - 1):
            app.key_callback(board.Key.DOWN)
        assert app._key_recovery.unhandled_count == KeyRecovery.THRESHOLD - 1

        app._services.menu_manager = _MenuManager(_Widget(takes=True))
        app.key_callback(board.Key.DOWN)

        assert app._key_recovery.unhandled_count == 0
