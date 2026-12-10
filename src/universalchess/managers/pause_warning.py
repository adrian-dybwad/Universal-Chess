# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The warning shown before an action replaces the game in progress.

Starting another game -- a practice position, a new game, a Lichess game, a game
forked from the move list -- while one is in progress pauses that game: it stays
in progress in the database and is resumed from Games like any other paused
game. The warning says so before anything changes. Cancel is highlighted, so a
stray press keeps the player where they were.

This module holds the rows so every caller shows the same warning: the blocking
menus in ``app.board_app`` and ``menus.positions_menu``, and the in-game overlay
in ``managers.display``. It sits beside the display rather than in ``menus``
because the ``menus`` package imports ``managers``.
"""

from collections.abc import Callable

from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.i18n import t

PAUSE_CONFIRM_KEY = "confirm"
PAUSE_CANCEL_KEY = "cancel"
# Cancel is the second row and the one highlighted when the warning opens.
CANCEL_INDEX = 1


def pause_warning_entries(confirm_key: str = PAUSE_CONFIRM_KEY) -> list[IconMenuEntry]:
    """Build the warning's rows: pause the current game and go on, or Cancel.

    Args:
        confirm_key: Key reported when the player confirms. The in-game overlay
            reports the action that follows ("new_game") so its caller handles
            the answer as the choice it confirms.

    """
    return [
        IconMenuEntry(key=confirm_key, label=t("game.pause_running_game"), icon_name="exit"),
        IconMenuEntry(key=PAUSE_CANCEL_KEY, label=t("common.cancel"), icon_name="cancel"),
    ]


def confirm_pausing_running_game(show_menu: Callable[..., str]) -> str:
    """Show the warning in a blocking menu and return the raw result.

    The raw result lets the caller both detect confirmation
    (:data:`PAUSE_CONFIRM_KEY`) and propagate a break or shutdown result unchanged.
    """
    return show_menu(pause_warning_entries(), initial_index=CANCEL_INDEX)
