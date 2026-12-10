# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which colour's pieces stand at the near end of the physical board.

The near end is the end with the e-paper; Player 1 sits there. With White near,
chess squares and physical places coincide. With Black near, the board is
turned 180 degrees: the piece on chess square ``s`` stands where ``63 - s``
stands with White near (a1 <-> h8, e2 <-> d7).

The turn is applied once, where the controller's square numbers become chess
squares (sensor reads and LEDs in ``board.board``). Everything above that
boundary works in chess squares and never sees it. The turn is its own
inverse, so the same function converts in both directions.
"""

from collections.abc import Sequence
from dataclasses import dataclass

_LAST_SQUARE = 63


@dataclass
class NearEnd:
    """The colour standing at the near end, held by the board layer.

    Set by the game being built and kept for its lifetime: turning it mid-game
    would re-read every piece on the opposite square.
    """

    white_near: bool = True


def orient_square(square: int, *, white_near: bool) -> int:
    """Map chess ``square`` to its physical place, or a physical place to its square."""
    return square if white_near else _LAST_SQUARE - square


def orient_occupancy(occupancy: Sequence[int], *, white_near: bool) -> list[int]:
    """Re-index occupancy from physical places to chess squares (or the reverse).

    Turning every square by 180 degrees is the same as reading the 64 entries
    in reverse order.
    """
    return list(occupancy) if white_near else list(reversed(occupancy))
