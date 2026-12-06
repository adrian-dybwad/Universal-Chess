"""Shared settings-reset behavior.

The on-board Reset Settings menu (after its confirmation, now a data-driven
``system.reset.confirm`` container) and the web Reset control both call
``reset_all_settings``. Keeping it here as one function ensures the two surfaces
reset identically; the confirmation UI itself lives in the catalog/engine, not
in this module.
"""

from collections.abc import Callable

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

    ``clear_section`` reports a write that failed by returning False, having
    logged the error. Every section is still attempted and the settings are
    reloaded either way, so memory matches the file; the board then beeps the
    error tone and the reset reports failure. A defect raises to the caller's
    boundary.

    Returns:
        Whether every section was cleared on disk.

    """
    cleared = [
        clear_section(section) for section in (settings_section, player1_section, player2_section)
    ]

    # Reload from file (defaults for every section that was cleared)
    load_game_settings()

    if not all(cleared):
        log.warning("[Settings] Could not clear every settings section; settings were not reset")
        board.beep(board.SOUND_WRONG_MOVE, event_type="error")
        return False
    log.info("[Settings] Settings reset to defaults")
    return True
