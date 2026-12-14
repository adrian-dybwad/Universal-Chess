# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Correction mode state.

Correction mode is used when the physical board does not match the authoritative
logical `chess.Board` state. The manager guides the user to fix misplaced pieces.
"""

from .transcription import Transcription


class CorrectionMode:
    """Manages correction mode for fixing misplaced pieces.

    Holds no target position: correction always guides toward the live game,
    which is read when each placement is checked.

    ``is_setup`` marks guidance toward a game that was just loaded (a resumed
    game, a joined remote game, a position) whose pieces have not yet stood in
    the game's position. It lasts until correction exits, including when
    correction is re-entered on the way, because every placement until then is
    still part of the setup.

    ``transcription`` is the game's last move while the pieces are being moved
    to show it (an engine's, a remote opponent's or an app's move, played when
    it was indicated). It is guided as a move, not as misplaced pieces, and
    lasts until correction exits. ``error_signalled`` notes that the wrong-move
    sound has played for pieces off that move, so it plays once per mistake.
    """

    def __init__(self):
        self.is_active = False
        self.is_setup = False
        self.transcription: Transcription | None = None
        self.error_signalled = False

    def enter(self, *, is_setup: bool = False) -> None:
        """Enter correction mode; ``is_setup`` marks guidance to a just-loaded game."""
        self.is_setup = is_setup or (self.is_active and self.is_setup)
        self.is_active = True

    def begin_transcription(self, transcription: Transcription) -> None:
        """Enter correction mode to have the pieces follow ``transcription``."""
        self.enter()
        self.transcription = transcription
        self.error_signalled = False

    def exit(self) -> None:
        """Exit correction mode."""
        self.is_active = False
        self.is_setup = False
        self.transcription = None
        self.error_signalled = False


__all__ = ["CorrectionMode"]
