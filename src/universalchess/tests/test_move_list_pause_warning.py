# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The pause warning that follows "New game from this position" on the move list.

Why these tests exist
---------------------
Choosing "New game from this position" in the move-list overlay starts a new
game and pauses the one on the board. That choice now opens a second overlay
warning that the current game will be paused. Choosing New game used to mark
the clock as no longer paused for a menu, since the game was about to be torn
down, so cancelling the warning would have left the clock stopped.

The DisplayManager is built by ``display_manager_harness`` with its boundaries
replaced; the menus are answered by the test.
"""

import threading

import pytest

from universalchess.i18n import t
from universalchess.tests.display_manager_harness import (
    AnswerableMenus,
    answerable_menus,
    build_display_manager,
)

MENU_WAIT_SECONDS = 5.0
NEW_GAME = "new_game"


@pytest.fixture
def menus(monkeypatch) -> AnswerableMenus:
    return answerable_menus(monkeypatch)


@pytest.mark.parametrize(
    ("warning_answer", "result", "clock_resumed"),
    [
        pytest.param(NEW_GAME, NEW_GAME, False, id="confirmed"),
        pytest.param("BACK", "cancel", True, id="cancelled"),
    ],
)
def test_the_clock_stays_paused_until_the_pause_warning_is_answered(
    monkeypatch, menus, warning_answer, result, clock_resumed
):
    """The warning names the pause; Cancel resumes the clock, New game leaves it paused.

    Why: the clock is paused when the move list opens. Confirming tears the
    game down, so the clock must not restart; cancelling returns to the same
    game, so it must.

    How the regression manifests: the warning rows are not the pause warning
    and Cancel, the callback sees another result, the clock is resumed after a
    confirmed new game, or it stays stopped after Cancel.
    """
    built = build_display_manager(monkeypatch)
    built.clock.is_running = True
    built.clock.is_paused = False
    built.clock.pause.side_effect = lambda: setattr(built.clock, "is_paused", True)
    manager = built.manager
    warning_open = threading.Event()

    def on_move_list_result(answer):
        if answer == NEW_GAME:
            manager.show_new_game_pause_warning(menus.on_result)
            warning_open.set()

    manager.show_move_list_action_menu(on_move_list_result, takeback_enabled=True)
    menus.opened[0].select(NEW_GAME)
    assert warning_open.wait(MENU_WAIT_SECONDS)
    warning = menus.opened[1]

    warning.select(warning_answer)

    assert menus.answered.wait(MENU_WAIT_SECONDS)
    assert [e.label for e in warning.entries] == [
        t("game.pause_running_game"),
        t("common.cancel"),
    ]
    assert menus.results == [result]
    built.clock.pause.assert_called_once()
    assert built.clock.resume.called is clock_resumed
