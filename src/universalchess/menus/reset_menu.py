# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Shared settings-reset behavior.

The on-board Reset Settings menu (after its confirmation, now a data-driven
``system.reset.confirm`` container) and the web Reset control both call
``reset_all_settings``. Keeping it here as one function ensures the two surfaces
reset identically; the confirmation UI itself lives in the catalog/engine, not
in this module.
"""

from collections.abc import Callable

from universalchess.board.settings import SettingsWriteError
from universalchess.utils.settings_persistence import clear_section


def reset_all_settings(
    load_game_settings: Callable[[], None],
    log,
    board,
    settings_section: str,
    player1_section: str,
    player2_section: str,
) -> bool:
    """Clear the game/player settings sections and reload defaults.

    The single reset code path shared by the e-paper Reset Settings menu (after
    its confirmation) and the web Reset control (which confirms in the browser).
    Clears the three sections in ``centaur.ini`` then reloads, so the in-memory
    settings drop back to defaults without a restart.

    A section whose write is refused is logged; every section is still
    attempted and the settings are reloaded either way, so memory matches the
    file; the board then beeps the error tone and the reset reports failure. A
    defect raises to the caller's boundary.

    Returns:
        Whether every section was cleared on disk.

    """
    all_cleared = True
    for section in (settings_section, player1_section, player2_section):
        try:
            clear_section(section)
        except SettingsWriteError:
            log.exception("[Settings] Could not clear the %s section", section)
            all_cleared = False

    # Reload from file (defaults for every section that was cleared)
    load_game_settings()

    if not all_cleared:
        log.warning("[Settings] Could not clear every settings section; settings were not reset")
        board.beep(board.SOUND_WRONG_MOVE, event_type="error")
        return False
    log.info("[Settings] Settings reset to defaults")
    return True
