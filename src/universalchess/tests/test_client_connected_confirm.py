# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The confirmation shown when a chess app connects during a game names the app.

Why these tests exist
---------------------
The dialog offered "New Game (abandon)" and "Cancel" with nothing saying an app
had connected, so a player mid-game was asked to give the game up with no reason
on screen. The caller already passed the client's name for this dialog, and the
dialog dropped it.
"""

from typing import NamedTuple

import pytest

from universalchess.i18n import t
from universalchess.menus.client_connected_confirm import (
    CANCEL_KEY,
    INFO_KEY,
    NEW_GAME_KEY,
    build_client_connected_confirm_entries,
)


class _Entry(NamedTuple):
    key: str
    label: str
    icon_name: str
    selectable: bool


@pytest.mark.parametrize(
    ("emulator", "expected_title"),
    [
        pytest.param(
            "millennium", t("game.client_connected", client="Millennium"), id="millennium"
        ),
        pytest.param("pegasus", t("game.client_connected", client="Pegasus"), id="pegasus"),
        pytest.param("chessnut", t("game.client_connected", client="Chessnut"), id="chessnut"),
        # RFCOMM names no emulated board.
        pytest.param(None, t("game.app_connected"), id="no-emulator"),
        # An emulator id with no product name must not reach the screen raw.
        pytest.param("unknown", t("game.app_connected"), id="unnamed-emulator"),
    ],
)
def test_the_header_names_the_connected_app_above_the_two_choices(emulator, expected_title):
    """The non-selectable header names the app; New Game and Cancel follow it.

    New Game says the current game is paused: the new game replaces it and it
    stays in progress, resumable from Games. It used to say "abandon".

    How a regression manifests: the header row is missing (the old two-row
    dialog), shows the raw emulator id, is selectable so the focus can rest
    on text that does nothing, or New Game still says the game is abandoned.
    """
    entries = build_client_connected_confirm_entries(emulator, _Entry)

    assert [(e.key, e.label, e.selectable) for e in entries] == [
        (INFO_KEY, expected_title, False),
        (NEW_GAME_KEY, t("game.new_game_pause"), True),
        (CANCEL_KEY, t("common.cancel"), True),
    ]
