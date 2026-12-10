# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The Lichess join stashed for the next game start.

Why these tests exist
---------------------
The Lichess lobby (Ongoing, Challenge) and the web's lichess_start stash the
game to join; PLAY and New Game stash a fresh seek when a Players slot is
Lichess. The next ``_start_game_mode`` takes whichever is stashed. A PLAY seek
must never replace a join the lobby already stashed, or choosing an ongoing
game from the lobby posts a new seek instead of joining it.
"""

import pytest

from universalchess.app import board_app
from universalchess.app.board_app import _stash_lichess_seek
from universalchess.app.pending_work import PendingWork
from universalchess.players.lichess import LichessGameMode

LOBBY_JOIN = {
    "mode": LichessGameMode.ONGOING,
    "game_id": "abcd1234",
    "challenge_id": "",
    "challenge_direction": "in",
}


@pytest.fixture
def pending(monkeypatch: pytest.MonkeyPatch) -> PendingWork:
    """Give the app a fresh set of pending work with nothing stashed."""
    fresh = PendingWork()
    monkeypatch.setattr(board_app, "_pending", fresh)
    return fresh


def test_a_seek_does_not_replace_a_join_the_lobby_stashed(pending):
    # Guards the stash order: the lobby stashes its join, then the start path
    # asks for a seek. If the seek overwrote the join, the payload below would
    # be a NEW seek and the board would seek instead of joining the game.
    pending.lichess_join.request(LOBBY_JOIN)

    _stash_lichess_seek()

    request = pending.lichess_join.take()
    assert request is not None
    assert request.payload == LOBBY_JOIN


def test_a_seek_is_stashed_when_nothing_is(pending):
    # Guards the seek itself: with nothing stashed, PLAY / New Game must leave a
    # NEW seek for the start. If none were stashed, the start would find no join
    # and skip the Lichess game; the request below would be None.
    _stash_lichess_seek()

    request = pending.lichess_join.take()
    assert request is not None
    assert request.payload["mode"] is LichessGameMode.NEW
    assert pending.lichess_join.take() is None
