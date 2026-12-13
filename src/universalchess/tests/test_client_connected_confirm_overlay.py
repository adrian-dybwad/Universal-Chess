# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The question shown when a chess app connects during a game.

Why these tests exist
---------------------
The question used to be built in ``app.board_app``, which set the display's
menu fields itself and never added the menu to the e-paper panel. The panel
draws only the widgets added to it, so the question was never on screen while
every key went to it. The overlay now opens through the DisplayManager like
the other in-game menus.

The DisplayManager is built by ``display_manager_harness`` with its boundaries
replaced; the menu is answered by the test.
"""

from typing import NamedTuple

import pytest

from universalchess.controllers.remote import CLIENT_CHESSNUT
from universalchess.menus.client_connected_confirm import (
    CANCEL_KEY,
    NEW_GAME_KEY,
    client_connected_title,
)
from universalchess.tests.display_manager_harness import (
    AnswerableMenus,
    answerable_menus,
    build_display_manager,
)

MENU_WAIT_SECONDS = 5.0
NO_EMULATOR_NAMED = None


@pytest.fixture
def menus(monkeypatch) -> AnswerableMenus:
    return answerable_menus(monkeypatch)


@pytest.mark.parametrize(
    "emulator",
    [
        pytest.param(CLIENT_CHESSNUT, id="named-app"),
        pytest.param(NO_EMULATOR_NAMED, id="rfcomm-unnamed"),
    ],
)
def test_the_question_is_drawn_with_the_focus_on_cancel(monkeypatch, menus, emulator):
    """The question replaces the game screen, names the app, and starts on Cancel.

    Why: the panel draws only the widgets added to it; a menu that is never
    added takes every key while the player still sees the board.

    How the regression manifests: the panel is not cleared or the menu is not
    added to it, the header does not name the app, or the focus starts on New
    Game, which pauses the game being played.
    """
    built = build_display_manager(monkeypatch)

    built.manager.show_client_connected_confirm(emulator, menus.on_result)

    assert len(menus.opened) == 1
    question = menus.opened[0]
    built.panel.clear_widgets.assert_called_once_with(addStatusBar=False)
    built.panel.add_widget.assert_called_once_with(question)
    assert question.entries[0].label == client_connected_title(emulator)
    assert question.entries[question.selected_index].key == CANCEL_KEY
    assert built.manager.is_menu_active() is True


class Outcome(NamedTuple):
    """What answering the question must lead to."""

    result: str
    clock_resumed: bool
    board_repainted: bool


GAME_RESTARTED = Outcome(NEW_GAME_KEY, clock_resumed=False, board_repainted=True)
GAME_KEPT = Outcome(CANCEL_KEY, clock_resumed=True, board_repainted=True)


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        pytest.param(NEW_GAME_KEY, GAME_RESTARTED, id="new-game"),
        pytest.param(CANCEL_KEY, GAME_KEPT, id="cancel"),
        pytest.param("BACK", GAME_KEPT, id="back"),
        pytest.param("SHUTDOWN", GAME_KEPT, id="long-play"),
    ],
)
def test_the_clock_is_paused_until_the_question_is_answered(monkeypatch, menus, answer, outcome):
    """The clock stops while the player decides; either answer brings the board back.

    Why: the decision is not the mover's thinking time. New Game starts the
    next game on this screen, so the board is redrawn but the paused game's
    clock is not restarted here: the new game resets it, or, when the app left
    before the answer, the answer's handler resumes it. Keeping the game
    returns to it, so the board is redrawn and the clock restarts. LONG_PLAY
    must not power the board off from this question.

    How the regression manifests: the callback sees another result, the clock
    is never paused, it restarts for New Game or stays stopped for Cancel, or
    the question stays on screen after either answer -- on the board, New
    Game left it there, and every key only refreshed it.
    """
    paints = []

    def paint(manager):
        paints.append(manager)

    built = build_display_manager(monkeypatch, paint=paint)
    built.clock.is_running = True
    built.clock.is_paused = False
    built.clock.pause.side_effect = lambda: setattr(built.clock, "is_paused", True)
    built.manager.show_client_connected_confirm(CLIENT_CHESSNUT, menus.on_result)
    paints_before_answer = len(paints)

    menus.opened[0].select(answer)

    assert menus.answered.wait(MENU_WAIT_SECONDS)
    assert menus.results == [outcome.result]
    built.clock.pause.assert_called_once()
    assert built.clock.resume.called is outcome.clock_resumed
    assert (len(paints) > paints_before_answer) is outcome.board_repainted
    assert built.manager.is_menu_active() is False


@pytest.mark.parametrize(
    ("after_new_game", "clock_resumed"),
    [
        pytest.param(lambda manager: manager.reset_clock(), False, id="new-game-started"),
        pytest.param(lambda _manager: None, True, id="game-kept-after-the-app-left"),
    ],
)
def test_the_questions_pause_ends_with_the_new_games_reset_or_resumes(
    monkeypatch, menus, after_new_game, clock_resumed
):
    """After New Game, the clock the question paused is reset or resumed, never both.

    Why: New Game hands the paused clock to the answer's handler. The new game
    resets it, and a reset clock is no longer paused for a menu, so a later
    menu's resume must not restart it. When the app left before the answer the
    game is kept, and the handler's resume must restart the clock the question
    stopped, or a timed game stays frozen.

    How the regression manifests: resume_clock_after_menu restarts the clock
    after the new game's reset, or leaves it paused when the game is kept.
    """
    built = build_display_manager(monkeypatch)
    built.clock.is_running = True
    built.clock.is_paused = False
    built.clock.pause.side_effect = lambda: setattr(built.clock, "is_paused", True)
    built.manager.show_client_connected_confirm(CLIENT_CHESSNUT, menus.on_result)
    menus.opened[0].select(NEW_GAME_KEY)
    assert menus.answered.wait(MENU_WAIT_SECONDS)

    after_new_game(built.manager)
    built.manager.resume_clock_after_menu()

    assert built.clock.resume.called is clock_resumed
