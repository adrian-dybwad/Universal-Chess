# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Time Control preset options for the board and web menus.

Derives the selectable preset list from the single source of truth -- the
:data:`universalchess.state.time_control.PRESETS` registry -- so the board menu
and the web Settings page offer identical presets and cannot drift from the
controls the clock actually understands.

One builder serves both platforms, which render the identical list. Each option
is ``{value, label, description}`` where ``label`` is the short preset name (e.g.
``"5|3 Blitz"``) and ``description`` is the full rules sentence. Both platforms
render these through the shared, data-driven menu strategy rather than a
hand-formatted label:

- the board shows ``label`` on the option row and ``description`` via the help
  dialog (``IconMenuEntry.help``); and
- the web shows ``label`` in the dropdown and ``description`` beneath the
  selection.

The list leads with the Untimed preset (promoted ahead of "Basic" so "no clock"
is the most immediate choice) and is otherwise bracketed by two out-of-registry
choices: a "Basic" entry (``value == ""``, i.e. no preset -> resolve the legacy
base minutes) and a trailing "Custom" entry (show the custom clock builder). The
preset selector is the single master control on each platform: Basic reveals the
base-minutes control, Custom reveals the custom builder, and a named preset
defines the whole clock. Because Basic's value is "", the board relies on
empty-string selections being valid (see ``icon_menu``/``MenuManager.show_menu``).
"""

from universalchess.state.time_control import (
    CUSTOM_PRESET_KEY,
    UNTIMED_PRESET_KEY,
    list_presets,
)

# Description shown for the two out-of-registry choices. Kept here (not in the
# web layer) so the single source of truth for preset text stays in Python.
_BASIC_DESCRIPTION = (
    "No preset. Use the Base Minutes control to set a simple sudden-death clock "
    "(the same time for both sides, no increment or delay)."
)
_CUSTOM_DESCRIPTION = (
    "Build your own clock: base time, Fischer increment, delay (simple or "
    "Bronstein), and optionally different times for each side (time odds)."
)


def _preset_row(preset) -> dict[str, str]:
    """Map a registered preset to a selector ``{value, label, description}`` row."""
    return {"value": preset.key, "label": preset.label, "description": preset.description}


def preset_options() -> list[dict[str, str]]:
    """Return ``{value, label, description}`` options for the preset selector.

    The Untimed preset leads the list, then the Basic entry (``value == ""``),
    then every other registered preset in registry order, then a trailing Custom
    entry. Untimed is promoted ahead of Basic so "no clock" is the most immediate
    choice; it is emitted once (not repeated in its registry position). ``value``
    is what persists to ``game.time_control_preset``; ``label`` is the short name;
    ``description`` is the full rules sentence for the platform to surface (board
    help dialog / web description block).

    Both platforms render this identical list -- the preset selector is the
    single master control on each -- so the board and web cannot drift.

    Returns:
        Ordered list of ``{"value", "label", "description"}`` dicts.

    """
    presets = list_presets()
    options: list[dict[str, str]] = []
    untimed = next((p for p in presets if p.key == UNTIMED_PRESET_KEY), None)
    if untimed is not None:
        options.append(_preset_row(untimed))
    options.append({"value": "", "label": "Basic", "description": _BASIC_DESCRIPTION})
    options.extend(_preset_row(p) for p in presets if p.key != UNTIMED_PRESET_KEY)
    options.append(
        {"value": CUSTOM_PRESET_KEY, "label": "Custom", "description": _CUSTOM_DESCRIPTION}
    )
    return options


def preset_label(game_settings) -> str:
    """Short label for the preset selected in ``game_settings``.

    Maps ``time_control_preset`` to its short name from :func:`preset_options`
    (``Basic`` / a preset's name / ``Custom``) so the Preset row shows which
    preset is active without repeating the resolved-timing summary that
    :func:`time_control_label` shows.

    An unknown or legacy key falls back to ``Basic``, matching
    ``build_time_control``, which treats an unrecognized preset as no preset and
    resolves the legacy base minutes. Naming the stale key instead would show a
    preset that no longer governs the clock.

    Args:
        game_settings: The ``[game]`` settings section.

    Returns:
        The selected preset's short label.

    """
    current = str(game_settings.time_control_preset or "")
    for option in preset_options():
        if option["value"] == current:
            return option["label"]
    return "Basic"


def time_control_label(game_settings) -> str:
    """Concise summary of the clock ``game_settings`` resolves to.

    Resolves the full control (preset / custom / legacy minutes) and returns its
    ``describe()`` -- "Untimed", "5 min", "5 min + 3 sec", "40 moves/90 min, then
    30 min + 30 sec" -- so the row reflects increment, delay, stages and
    asymmetric times rather than just the legacy base minutes.

    Args:
        game_settings: The ``[game]`` settings section.

    Returns:
        The resolved control's description.

    """
    from universalchess.state.time_control import build_time_control

    return build_time_control(game_settings).describe()
