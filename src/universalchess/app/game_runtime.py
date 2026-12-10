# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The handles that live only as long as one game on the board.

A game's protocol, display, controller, coach and Lichess session are built
together when the game starts and must be discarded together when it ends. They
were seven module-level names in the application, cleared one at a time by a
teardown that nothing checked: a handle missed there survives into the next game,
drawing on a display that game does not own or routing board events into a game
that has already ended.
"""

import dataclasses
import logging
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# Each component and the method that releases it, in the order teardown requires.
# Stated as data so the order is readable in one place instead of being the order
# of four near-identical blocks.
_TEARDOWN_ORDER: tuple[tuple[str, str, str], ...] = (
    ("lichess_session", "close", "Lichess session"),
    ("controller", "cleanup", "controller manager"),
    ("protocol", "cleanup", "game handler"),
    ("display", "cleanup", "display manager"),
)


@dataclass
class GameRuntime:
    """Handles to the running game, all empty when no game is running.

    ``protocol`` doubles as the "a game exists" flag (see :attr:`is_running`): a
    live protocol while the full menu is showing means the game is suspended and
    resumable, which is what the PLAY button and the RESUME relabel consult.
    """

    protocol: Any | None = None
    display: Any | None = None
    controller: Any | None = None
    # Held so a board-reset new game -- which reuses the same coordinator instead
    # of rebuilding it -- can drop the prior game's cached statements and never
    # coach a new move with an old game's text.
    coach: Any | None = None
    lichess_session: Any | None = None
    is_position_game: bool = False
    # The player-defining settings this game was built from, so a settings change
    # made while the game is suspended starts a fresh game instead of resuming one
    # whose players no longer match.
    player_signature: tuple | None = None

    @property
    def is_running(self) -> bool:
        """True while the game's handles are held, whether playing or suspended."""
        return self.protocol is not None

    def close(self) -> None:
        """Release every component and clear every handle.

        The order in ``_TEARDOWN_ORDER`` is required, not incidental. A component
        whose release raises is logged and dropped rather than aborting the rest,
        because the alternative leaves the remaining handles alive with no code
        path that will ever close them. A port or connection already gone is a
        warning; anything else is an error with its traceback. Every field is
        then returned to its declared default, which is what stops a field added
        later from being forgotten here and surviving into the next game.
        """
        for attribute, method, label in _TEARDOWN_ORDER:
            component = getattr(self, attribute)
            if component is None:
                continue
            try:
                getattr(component, method)()
            except OSError as e:
                # A serial port or connection already gone (requests' errors are OSErrors).
                log.warning("Error cleaning up %s: %s", label, e)
            except Exception:
                # Boundary: the remaining components must still be released.
                log.exception("Error cleaning up %s", label)

        for field in dataclasses.fields(self):
            setattr(self, field.name, field.default)
