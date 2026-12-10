# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Sound settings module.

Provides functions to query and modify sound settings for different
event types. Settings are stored in the centaur.ini configuration file.
"""

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)

try:
    from universalchess.board.settings import Settings
except ImportError:
    Settings = None
    log.warning("[SoundSettings] Settings module not available")


# Sound setting keys and their defaults
# Each setting controls whether beeps are played for that event type
SOUND_SETTINGS = {
    "enabled": ("sound", "sound", "on"),  # Master enable (existing setting)
    "key_press": ("sound", "key_press", "on"),  # Beep on button press
    "error": ("sound", "error", "on"),  # Beep on errors
    "game_event": ("sound", "game_event", "on"),  # Beep on game events (check, checkmate, etc.)
    "piece_event": ("sound", "piece_event", "off"),  # Beep on piece lift/place (off by default)
}


def get_sound_settings() -> dict:
    """Get all sound settings.

    Returns:
        Dictionary with setting names as keys and bool values

    """
    settings = {}

    if Settings is None:
        # Return defaults if Settings not available
        for key, (_section, _option, default) in SOUND_SETTINGS.items():
            settings[key] = default == "on"
        return settings

    for key, (section, option, default) in SOUND_SETTINGS.items():
        value = Settings.read(section, option, default)
        settings[key] = value == "on"

    return settings


def get_sound_setting(key: str) -> bool:
    """Get a specific sound setting.

    Args:
        key: Setting key from SOUND_SETTINGS

    Returns:
        True if setting is enabled, False otherwise

    """
    if key not in SOUND_SETTINGS:
        log.warning(f"[SoundSettings] Unknown setting key: {key}, defaulting to True")
        return True  # Default to enabled for unknown keys to avoid silencing sounds

    section, option, default = SOUND_SETTINGS[key]

    if Settings is None:
        log.warning(f"[SoundSettings] Settings module is None, using default for {key}: {default}")
        return default == "on"

    value = Settings.read(section, option, default)
    # Handle case-insensitive comparison
    result = str(value).lower() == "on"
    log.info(
        f"[SoundSettings] get_sound_setting({key}): [{section}][{option}]='{value}' -> {result}"
    )
    return result


def set_sound_setting(key: str, *, enabled: bool) -> bool:
    """Set a specific sound setting.

    Args:
        key: Setting key from SOUND_SETTINGS
        enabled: True to enable, False to disable

    Returns:
        False for an unknown key or when Settings cannot be imported, else True.

    Raises:
        SettingsWriteError: centaur.ini could not be written.

    """
    if key not in SOUND_SETTINGS:
        log.warning(f"[SoundSettings] Unknown setting key: {key}")
        return False

    section, option, _ = SOUND_SETTINGS[key]
    value = "on" if enabled else "off"

    if Settings is None:
        log.warning("[SoundSettings] Settings module not available, cannot save")
        return False

    Settings.write(section, option, value)
    log.info(f"[SoundSettings] {key} = {value}")
    return True


def is_sound_enabled() -> bool:
    """Check if master sound is enabled.

    Returns:
        True if sound is enabled globally. A missing setting is the default
        ("on"); the settings layer resolves it.

    """
    return get_sound_setting("enabled")


def should_beep_for(event_type: str) -> bool:
    """Check if a beep should play for a given event type.

    Checks both the master enable and the specific event setting. A missing
    setting is its default; any exception reading one is a defect and raises.

    Args:
        event_type: One of 'key_press', 'error', 'game_event', 'piece_event'

    Returns:
        True if beep should play, False otherwise

    """
    if not is_sound_enabled():
        log.info(f"[SoundSettings] should_beep_for({event_type}): BLOCKED - master disabled")
        return False

    event_enabled = get_sound_setting(event_type)
    if event_enabled:
        log.debug(f"[SoundSettings] should_beep_for({event_type}): ALLOWED")
    else:
        log.info(f"[SoundSettings] should_beep_for({event_type}): BLOCKED - event disabled")
    return event_enabled
