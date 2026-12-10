# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Settings menu helpers.

The top-level Settings list is rendered through the shared menu engine from the
``settings`` catalog container (see ``main._build_settings_entries``), so the
board and web draw the same rows from one source. This module keeps only the
pure label helpers that container's computed tokens reuse: the player-type label,
the Players summary shown under the Players row, and the seat titles
("White · near side") that head each player's row.
"""

from universalchess.epaper.orientation import color_is_black
from universalchess.i18n import t
from universalchess.menus.catalog.loader import get_catalog


def _get_player_type_label(player_type: str) -> str:
    """Map a player type to its display label via the shared catalog.

    Resolved from the catalog ``player_type`` option set so the board and the
    web show identical text from one source (no private value->label map). An
    unrecognised type falls back to a capitalised form so an unexpected value is
    still legible rather than blank.
    """
    return get_catalog().option_label("player_type", player_type, default=player_type.capitalize())


def engine_picker_label(engine_name: str, is_selected: bool, show_compat: bool = True) -> str:
    """Compose an engine's row label for the engine picker.

    The configured engine is prefixed with ``*``, which is the picker's only
    selection indicator. In the Reverse Hand+Brain picker (``show_compat``), an
    engine that has been measured also shows how often it honoured the
    ``root_moves`` constraint the mode depends on; an unmeasured engine shows no
    percentage, since it has not failed a test it was never given.

    Args:
        engine_name: The engine to label.
        is_selected: Whether this engine is the configured one.
        show_compat: Whether the Reverse Hand+Brain compatibility score applies.

    Returns:
        The row label.

    """
    label = f"* {engine_name}" if is_selected else engine_name

    if show_compat:
        from universalchess.players import root_moves_stats

        compat = root_moves_stats.compatibility(engine_name)
        if compat is not None:
            label = f"{label} ({compat:.0f}%)"

    return label


def seat_title(player_num: int, player1_color: str) -> str:
    """Title a player slot by the colour it plays and the side it sits on.

    Player 1 sits at the near end (the end with the e-paper) and plays the
    colour standing there, ``player1_color``; Player 2 plays the other colour at
    the far end. An empty or unknown colour is White at the near end, the same
    reading the game is built from.
    """
    near_is_black = color_is_black(player1_color)
    if player_num == 1:
        return t("players.near_side", color=_colour_name(near_is_black))
    return t("players.far_side", color=_colour_name(not near_is_black))


def _colour_name(is_black: bool) -> str:
    return t("chess.color.black") if is_black else t("chess.color.white")


def player_summary(player_settings: dict[str, str]) -> str:
    """Compose the one-line summary of a configured player.

    An engine player is named by the engine's display name, Hand+Brain by its
    mode (``H+B N``/``H+B R``), and everything else by the catalog's player-type
    label. The colour is not part of it: the player row's title names the colour
    and side (see ``seat_title``).

    Used by both places that summarise a player -- the per-player row on the
    Players menu and the combined Settings > Players row -- which previously
    each had their own copy of this branching and disagreed about how to name an
    engine.
    """
    player_type = player_settings["type"]
    summary = _get_player_type_label(player_type)
    if player_type == "engine":
        from universalchess.managers.engine_manager import engine_display_name

        summary = engine_display_name(player_settings["engine"])
    elif player_type == "hand_brain":
        mode = "N" if player_settings.get("hand_brain_mode") == "normal" else "R"
        summary = f"H+B {mode}"
    return summary


def _get_players_summary(player1_settings: dict[str, str], player2_settings: dict[str, str]) -> str:
    """Return the two-line "P1 vs P2" summary for the Settings > Players row."""
    return f"{player_summary(player1_settings)}\nvs {player_summary(player2_settings)}"


__all__ = [
    "_get_player_type_label",
    "_get_players_summary",
    "engine_picker_label",
    "player_summary",
    "seat_title",
]
