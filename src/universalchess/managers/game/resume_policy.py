# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Startup resume-target selection policy.

Pure and hardware-free so the decision can be unit-tested without importing the
application entrypoint (``main.py``), which pulls in the display/board stack.
This mirrors why the web "Resume" DB policy lives in
:mod:`universalchess.managers.game.database` rather than in ``main.py``.
"""

ABANDONED_RESULT = "*"


def should_persist_game(*, is_remote: bool) -> bool:
    """Whether a running game should be written to the local games database.

    Every local game is saved, practice positions included, so a restart can
    resume it. Lichess games are continued from the lobby (Ongoing Games), not
    as a local Human vs Engine row: catch-up used to persist the live FEN as
    start_fen, and a restart resumed that leftover.
    """
    return not is_remote


def _is_lichess_originated(game: dict) -> bool:
    """True when this row is a Lichess game that must not auto-resume locally."""
    site = (game.get("site") or "").lower()
    source = (game.get("source") or "").lower()
    return "lichess" in site or source == "lichess"


def _recorded_for_startup(recorded: dict | None) -> dict | None:
    """Drop abandoned snapshot ids and in-progress Lichess leftovers.

    Abandoned (``*``) is not a finished result, so the snapshot used to restore
    that row as a live local game. In-progress Lichess games continue from the
    lobby, not as Human vs Engine. Finished games stay so review still works.
    """
    if recorded is None:
        return None
    if recorded.get("result") == ABANDONED_RESULT:
        return None
    if recorded.get("result") is None and _is_lichess_originated(recorded):
        return None
    return recorded


def _incomplete_for_startup(incomplete: dict | None) -> dict | None:
    """Drop Lichess leftovers; correspondence continues from the lobby."""
    if incomplete is None:
        return None
    if incomplete.get("result") is not None:
        return None
    if _is_lichess_originated(incomplete):
        return None
    return incomplete


def choose_resume_target(
    recorded: dict | None, incomplete: dict | None, *, view_recorded: bool
) -> dict | None:
    """Pick which game a restart should resume.

    Args:
        recorded: Resume payload for the game id the session snapshot recorded
            (what the user was last looking at -- may be a finished game restored
            for review), or None when the snapshot has no usable id or that game
            is gone. Must carry ``id`` and ``result`` keys when present.
        incomplete: Resume payload for the newest in-progress (NULL-result) game,
            or None when there is none. Must carry ``id`` when present.
        view_recorded: Whether the session snapshot recorded a view at all. False
            only on a fresh device or one upgraded from before the snapshot.

    Returns:
        The resume payload to load, or None when neither is resumable.

    The recorded game is resumed, finished or not. Every game's id is recorded
    as soon as its first move is stored, so a session that recorded a view names
    the game on screen, or names none. An in-progress game it does not name is
    one the player paused by leaving it for another game: it stays paused, to be
    resumed from Games. The newest in-progress game was once honoured over a
    recorded finished game, because a new game started in place did not record
    its id until it was suspended or ended; with pausing, that rule put a game
    the player had left back on the board. The newest in-progress game is now
    only a fallback for a session that never recorded a view.

    Abandoned rows (``*``) and Lichess-originated in-progress rows are not
    auto-resumed. Home-rank confirm marks the leftover correspondence game
    abandoned; * is not a finished result, so the snapshot used to restore it
    as Human vs Engine. Correspondence continues from the Lichess menu.

    """
    recorded = _recorded_for_startup(recorded)
    if recorded is not None:
        return recorded
    if view_recorded:
        return None
    return _incomplete_for_startup(incomplete)


__all__ = [
    "ABANDONED_RESULT",
    "choose_resume_target",
    "should_persist_game",
]
