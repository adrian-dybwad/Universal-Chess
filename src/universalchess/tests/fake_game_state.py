# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A game state that takes the DisplayManager's observers and position writes and ignores them.

For tests of the display's construction and layout, where the game's alerts
play no part. The manager subscribes to every alert kind (CHECK, YOUR QUEEN and
alert-clear), so one shared fake keeps every such test in step with the
constructor; separate copies each failed when an alert kind was added.
"""

from types import SimpleNamespace


def fake_game_state() -> SimpleNamespace:
    """Return a game state whose observer registrations and position writes do nothing."""

    def ignore(*_args: object, **_kwargs: object) -> None:
        return None

    return SimpleNamespace(
        on_alert_clear=ignore,
        on_check=ignore,
        on_queen_threat=ignore,
        remove_observer=ignore,
        set_position=ignore,
        refresh_alerts=ignore,
    )
