# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Pure layout math for the stacked in-game clock and analysis widgets.

Kept free of board/epaper imports so DisplayManager can compute the clock and
analysis geometry -- including the compact move-history layout where the clock
shrinks and the analysis widget grows into the reclaimed space -- and so the
arithmetic is unit-testable in isolation. Clock *visibility* lives here too:
whether the widget is shown is a setting/time-control policy, not a paint
detail, and must stay independent of the e-paper manager.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ClockAnalysisLayout:
    """Geometry (y position and height) for the clock and analysis widgets."""

    clock_y: int
    clock_height: int
    analysis_y: int
    analysis_height: int


def compute_clock_analysis_layout(
    *,
    compact: bool,
    clock_y: int,
    normal_clock_height: int,
    compact_clock_height: int,
    display_bottom: int,
) -> ClockAnalysisLayout:
    """Compute clock/analysis geometry for the normal or compact layout.

    The clock sits at ``clock_y`` with the analysis widget stacked directly
    below it; together they span down to ``display_bottom``. In compact mode (a
    move-history page is shown) the clock shrinks to ``compact_clock_height`` so
    the analysis widget grows to fill the reclaimed space; normal mode restores
    the full clock height. The compact height only ever shrinks the clock -- if
    it is not smaller than the normal height the normal height is used, so the
    analysis widget never ends up shorter in "compact" mode.

    Args:
        compact: True for the compact (move-history) layout, False for normal.
        clock_y: Top y of the clock widget (shared top of the stacked region).
        normal_clock_height: Clock height in the normal layout.
        compact_clock_height: Desired clock height in the compact layout.
        display_bottom: Bottom y the analysis widget extends to (exclusive).

    Returns:
        The resolved geometry for both widgets.

    """
    if compact:
        clock_height = min(compact_clock_height, normal_clock_height)
    else:
        clock_height = normal_clock_height
    analysis_y = clock_y + clock_height
    analysis_height = display_bottom - analysis_y
    return ClockAnalysisLayout(
        clock_y=clock_y,
        clock_height=clock_height,
        analysis_y=analysis_y,
        analysis_height=analysis_height,
    )


def clock_widget_visible(*, timed_mode: bool, show_clock: bool) -> bool:
    """Whether the e-paper clock widget is shown.

    Timed games always show the clock so remaining time is on the board.
    ``show_clock`` only gates the untimed turn indicator: hiding that indicator
    can free the band, but hiding a running clock left a blank reserved region
    and no visible time.

    Args:
        timed_mode: True when the active time control has a countdown.
        show_clock: The Show Clock display setting.

    Returns:
        True when the clock widget should be added visible.

    """
    return timed_mode or show_clock
