"""Correction mode state.

Correction mode is used when the physical board does not match the authoritative
logical `chess.Board` state. The manager guides the user to fix misplaced pieces.
"""


class CorrectionMode:
    """Manages correction mode for fixing misplaced pieces.

    ``is_setup`` marks guidance toward a game that was just loaded (a resumed
    game, a joined remote game, a position) whose pieces have not yet stood in
    the game's position. It lasts until correction exits, including when
    correction is re-entered on the way, because every placement until then is
    still part of the setup.
    """

    def __init__(self):
        self.is_active = False
        self.is_setup = False
        self.expected_state = None
        self.just_exited = False

    def enter(self, expected_state: bytearray, *, is_setup: bool = False) -> None:
        """Enter correction mode; ``is_setup`` marks guidance to a just-loaded game."""
        self.is_setup = is_setup or (self.is_active and self.is_setup)
        self.is_active = True
        self.expected_state = expected_state
        self.just_exited = False

    def exit(self):
        """Exit correction mode."""
        self.is_active = False
        self.is_setup = False
        self.expected_state = None
        self.just_exited = True

    def clear_exit_flag(self):
        """Clear the just-exited flag."""
        self.just_exited = False


__all__ = ["CorrectionMode"]
