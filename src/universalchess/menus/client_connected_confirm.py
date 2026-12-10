# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""On-board confirmation when a chess app connects during a game.

The app cannot take over without a new game on the board, so the board asks
first; the game being played is paused, resumable from Games. The header names
the app: the question alone gives the player no hint that anything connected.

This module holds the rows so they can be unit-tested without the e-paper stack;
the dialog, ``DisplayManager.show_client_connected_confirm``, is a thin
adapter over them.
"""

from collections.abc import Callable

from universalchess.controllers.remote import CLIENT_CHESSNUT, CLIENT_MILLENNIUM, CLIENT_PEGASUS
from universalchess.i18n import t

# Menu entry keys. INFO_KEY marks the non-selectable header naming the app;
# NEW_GAME_KEY / CANCEL_KEY are the two answers.
INFO_KEY = "client_info"
NEW_GAME_KEY = "new_game"
CANCEL_KEY = "cancel"

# Product names, not translated: the app's own board picker uses these words.
_EMULATOR_NAMES = {
    CLIENT_MILLENNIUM: "Millennium",
    CLIENT_PEGASUS: "Pegasus",
    CLIENT_CHESSNUT: "Chessnut",
}


def client_connected_title(emulator: str | None) -> str:
    """Return the header naming the app that connected.

    ``emulator`` is the board the app is speaking as. RFCOMM names none, and an
    id with no product name above gets the generic header rather than reaching
    the screen as a raw identifier.
    """
    name = _EMULATOR_NAMES.get(emulator)
    if name is None:
        return t("game.app_connected")
    return t("game.client_connected", client=name)


def build_client_connected_confirm_entries(
    emulator: str | None,
    make_entry: Callable[..., object],
) -> list[object]:
    """Build the [header, New Game, Cancel] rows for the confirmation.

    Args:
        emulator: The board the app is speaking as, or ``None`` when it names none.
        make_entry: Factory called as ``make_entry(key=, label=, icon_name=,
            selectable=)`` -- ``IconMenuEntry`` itself -- injected so this stays
            free of the e-paper imports.

    The header is non-selectable so the focus can rest on Cancel; place it with
    :func:`cancel_index`, since New Game ends the game in progress.

    """
    return [
        make_entry(
            key=INFO_KEY,
            label=client_connected_title(emulator),
            icon_name="bluetooth",
            selectable=False,
        ),
        make_entry(
            key=NEW_GAME_KEY, label=t("game.new_game_pause"), icon_name="play", selectable=True
        ),
        make_entry(key=CANCEL_KEY, label=t("common.cancel"), icon_name="cancel", selectable=True),
    ]


def cancel_index(entries: list) -> int:
    """Return the position of the Cancel row, where the focus must start."""
    return next(index for index, entry in enumerate(entries) if entry.key == CANCEL_KEY)
