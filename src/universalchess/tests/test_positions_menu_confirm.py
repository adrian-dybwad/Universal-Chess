# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Positions submenu game-in-progress warning.

Setting up a board position replaces the game in progress, which is paused: it
stays in progress in the database and is resumed from Games like any other
paused game. The menu warns first that the game will be paused and starts the
position only on confirm; nothing is abandoned either way. These tests drive
handle_positions_menu with a scripted show_menu so the confirm/cancel branches
and break propagation are covered without the e-paper or a real game.
"""

import pytest

from universalchess.i18n import t
from universalchess.menus.positions_menu import (
    handle_positions_menu,
    position_unavailable_message,
    position_unavailable_with_lichess,
)

POSITIONS = {
    "test": {
        "start_pos": ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", None),
    }
}


class _ScriptedShowMenu:
    """Returns queued results in order; records each menu it was shown."""

    def __init__(self, results):
        self._results = list(results)
        self.menus = []

    def __call__(self, entries, **kwargs):
        self.menus.append(([e.label for e in entries], kwargs.get("initial_index")))
        return self._results.pop(0)


class _Board:
    SOUND_WRONG_MOVE = 0

    def beep(self, *_a, **_k):
        pass


PAUSE_WARNING_MENU = ([t("game.pause_running_game"), t("common.cancel")], 1)
START_POS = (POSITIONS["test"]["start_pos"][0], "Start Pos", None)


def _run(
    show_menu, *, cursor_memory, in_progress, started_calls, lichess_as_player=False, alerts=None
):
    """Drive the menu with a scripted show_menu and record callback invocations."""

    def start_from_position(fen, name, hint):
        started_calls.append((fen, name, hint))
        return True

    def show_alert(message):
        if alerts is not None:
            alerts.append(message)

    return handle_positions_menu(
        load_positions_config=lambda: POSITIONS,
        start_from_position=start_from_position,
        show_menu=show_menu,
        board=_Board(),
        log=__import__("logging").getLogger("test"),
        last_position_category_ref=[None],
        is_game_in_progress=lambda: in_progress,
        lichess_as_player=lambda: lichess_as_player,
        show_alert=show_alert,
        cursor_memory=cursor_memory,
    )


def test_a_game_in_progress_is_warned_about_then_the_position_starts(cursor_memory):
    """With a game in progress, the warning says it will be paused; confirming starts the position.

    Why: setting up a position replaces the game in progress. It used to ask
    "End game?" and record the game as abandoned; now the game is paused, and
    the warning must say so, with Cancel highlighted so a stray press keeps the
    player in the game.

    How the regression manifests: the third menu is not the pause warning (or
    does not default to Cancel), or the position does not start exactly once.
    """
    started = []
    show_menu = _ScriptedShowMenu(["test", "start_pos", "confirm"])
    result = _run(show_menu, cursor_memory=cursor_memory, in_progress=True, started_calls=started)

    assert result is True
    assert show_menu.menus[2] == PAUSE_WARNING_MENU
    assert len(show_menu.menus) == len(["category", "position", "warning"])
    assert started == [START_POS]


def test_cancel_keeps_running_game_and_does_not_set_up(cursor_memory):
    """Cancelling the warning must not set up the position.

    The player backed out, so the running game must stay as it is. The decline
    returns to the category loop; BACK then ends the menu. A regression treating
    cancel as confirm starts the position.
    """
    started = []
    # category -> position -> cancel -> (loop) category BACK
    result = _run(
        _ScriptedShowMenu(["test", "start_pos", "cancel", "BACK"]),
        cursor_memory=cursor_memory,
        in_progress=True,
        started_calls=started,
    )

    assert result is False
    assert started == []


def test_no_warning_when_no_game_in_progress(cursor_memory):
    """With no game in progress, selecting a position must skip the warning.

    A spurious prompt would be a UX regression. Only two menus (category,
    position) should be shown. The scripted show_menu has no warning answer, so
    an unexpected extra show_menu call would raise IndexError here.
    """
    started = []
    result = _run(
        _ScriptedShowMenu(["test", "start_pos"]),
        cursor_memory=cursor_memory,
        in_progress=False,
        started_calls=started,
    )

    assert result is True
    assert started == [START_POS]


def test_break_result_in_warning_propagates_without_starting(cursor_memory):
    """A break result (e.g. client connect) during the warning must propagate.

    If a client connects (or PLAY is pressed) while the warning is up, the menu
    must return that break result so the caller can start/resume play, and must
    NOT start the position. Asserts the break result is returned and nothing
    started.
    """
    started = []
    result = _run(
        _ScriptedShowMenu(["test", "start_pos", "CLIENT_CONNECTED"]),
        cursor_memory=cursor_memory,
        in_progress=True,
        started_calls=started,
    )

    assert result == "CLIENT_CONNECTED"
    assert started == []


@pytest.mark.parametrize(
    ("p1", "p2", "blocked"),
    [
        ("human", "engine", False),
        ("human", "human", False),
        ("human", "lichess", True),
        ("lichess", "human", True),
        ("engine", "lichess", True),
    ],
)
def test_position_unavailable_with_lichess_when_a_slot_is_lichess(p1, p2, blocked):
    """A custom FEN cannot be a Lichess live game; any Lichess slot blocks setup.

    Why: Lichess seek/challenge/ongoing always start from the opening. Starting
    a position while a slot is Lichess would seek a different game than the
    board shows. How a regression manifests: human/engine is blocked, or a
    Lichess slot is allowed.
    """
    assert position_unavailable_with_lichess(p1, p2) is blocked


def test_lichess_player_shows_alert_and_does_not_start(cursor_memory):
    """Selecting a position with Lichess as a player must alert and stay put.

    Why: the Positions menu would otherwise call start_from_position, which
    still builds a Lichess seek. How a regression manifests: start_from_position
    runs, the pause warning is shown (the scripted BACK answers it instead of the
    category menu), or the alert copy changes.
    """
    started, alerts = [], []
    result = _run(
        _ScriptedShowMenu(["test", "start_pos", "BACK"]),
        cursor_memory=cursor_memory,
        in_progress=True,
        started_calls=started,
        lichess_as_player=True,
        alerts=alerts,
    )

    assert result is False
    assert alerts == [position_unavailable_message()]
    assert started == []
