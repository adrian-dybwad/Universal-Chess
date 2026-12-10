# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for choose_resume_target, the startup resume-selection policy.

The policy decides which game a restart resumes given (a) the game the session
snapshot recorded, (b) the newest in-progress game, and (c) whether the session
recorded a view at all. It lives in a pure module so it is testable without
importing the hardware-heavy application entrypoint (main.py), which is why these
tests exercise it directly rather than through the startup path.

Regression guarded: leaving a game for another one pauses it (it stays in
progress in the database). A restart must bring back the game the session names,
never a paused game the player left; "the newest game in progress" is only a
fallback for a session that recorded nothing (a fresh or pre-snapshot device).
"""

import pytest

from universalchess.managers.game.resume_policy import (
    choose_resume_target,
    should_persist_game,
)

RECORDED_GAME_ID = 58
NEWER_GAME_ID = 59
LICHESS_GAME_ID = 93


def _game(game_id: int, result, **extra):
    """Minimal resume payload carrying the keys the policy reads."""
    return {"id": game_id, "result": result, **extra}


@pytest.mark.parametrize("view_recorded", [True, False])
def test_abandoned_recorded_game_is_not_resumed(view_recorded):
    """An abandoned game (result *) must not come back after a restart.

    Why: home-rank confirm marks the leftover correspondence row abandoned,
    but the session snapshot still pointed at that id. * is not 1-0/0-1/draw,
    so startup restored it as Human vs Engine.

    How the regression manifests: recorded * wins and the leftover FEN loads.
    """
    recorded = _game(LICHESS_GAME_ID, "*")
    assert choose_resume_target(recorded, None, view_recorded=view_recorded) is None


@pytest.mark.parametrize(
    "leftover",
    [
        pytest.param(_game(LICHESS_GAME_ID, None, site="Lichess"), id="site"),
        pytest.param(_game(LICHESS_GAME_ID, None, source="lichess"), id="source"),
    ],
)
@pytest.mark.parametrize("view_recorded", [True, False])
def test_lichess_incomplete_is_not_auto_resumed(leftover, view_recorded):
    """Correspondence continues from the Lichess menu, not as a local engine game.

    Why: catch-up persisted the live FEN as start_fen; boot resumed it as
    Human vs Koivisto. Ongoing Games on the lobby is how that game continues.
    source=lichess is the same leftover even when site is empty.

    How the regression manifests: a Lichess row is returned, whether recorded or
    found as the newest game in progress.
    """
    assert choose_resume_target(None, leftover, view_recorded=view_recorded) is None
    assert choose_resume_target(leftover, leftover, view_recorded=view_recorded) is None


@pytest.mark.parametrize("view_recorded", [True, False])
def test_none_when_nothing_resumable(view_recorded):
    # Neither a recorded nor an in-progress game -> nothing to resume. Regression:
    # returning a stray dict here would make startup try to load a phantom game.
    assert choose_resume_target(None, None, view_recorded=view_recorded) is None


@pytest.mark.parametrize("recorded_result", [None, "1-0", "0-1", "1/2-1/2"])
@pytest.mark.parametrize("view_recorded", [True, False])
def test_the_recorded_game_is_resumed_over_a_newer_game_in_progress(recorded_result, view_recorded):
    """The game the session names comes back, finished or not, whatever else is in progress.

    Why: a finished game is restored to its game-over screen for review, and an
    in-progress one to play. A newer game in progress is one the player paused
    to come back to this one (every game's id is recorded once its first move is
    stored), so it must not take this game's place.

    How the regression manifests: the newer in-progress game is returned, so a
    restart swaps the game on screen for one the player left.
    """
    recorded = _game(RECORDED_GAME_ID, recorded_result)
    newer = _game(NEWER_GAME_ID, None)
    assert choose_resume_target(recorded, newer, view_recorded=view_recorded) is recorded


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param(None, id="no-game-recorded"),
        pytest.param(_game(RECORDED_GAME_ID, "*"), id="recorded-abandoned"),
    ],
)
def test_a_recorded_session_does_not_resume_a_game_it_does_not_name(recorded):
    """With a recorded view, an in-progress game the session does not name stays paused.

    Why: leaving a game for a practice position, a new game or another game
    pauses it rather than abandoning it, and the session then records the menu
    or the new game (id 0 until its first move). Falling back to "the newest
    game in progress" would put the paused game back on the board after every
    restart, which the player did not ask for; it is resumed from Games.

    How the regression manifests: the paused game is returned.
    """
    paused = _game(NEWER_GAME_ID, None)
    assert choose_resume_target(recorded, paused, view_recorded=True) is None


def test_an_unrecorded_session_falls_back_to_the_newest_game_in_progress():
    """A device that never recorded a view still resumes its game in progress.

    Why: a fresh install, or one upgraded from before the session snapshot,
    has no record of the game on screen; the newest game in progress is the
    only clue, and dropping it would lose that game on every boot.

    How the regression manifests: None is returned.
    """
    incomplete = _game(NEWER_GAME_ID, None)
    assert choose_resume_target(None, incomplete, view_recorded=False) is incomplete


@pytest.mark.parametrize(("is_remote", "persisted"), [(False, True), (True, False)])
def test_local_games_are_persisted_and_lichess_games_are_not(is_remote, persisted):
    """Lichess games continue from the lobby; every local game saves, practice included.

    Why: the first move after correspondence catch-up created a local row with
    the live FEN as start_fen, which boot then resumed as Human vs Engine. A
    practice position is local and must save too, or a restart has nothing to
    resume and the practice game is lost.

    How the regression manifests: is_remote True returns persist True, or a
    local game (which now includes every practice game) returns False.
    """
    assert should_persist_game(is_remote=is_remote) is persisted
