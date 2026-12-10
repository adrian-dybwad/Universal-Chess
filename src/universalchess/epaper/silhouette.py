# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Silhouettes of drawn figures on the 1-bit e-paper canvas."""

from PIL import Image, ImageDraw

# Working levels while flooding: ink walls, untouched paper, and the outside.
_INK = 0
_PAPER = 255
_OUTSIDE = 64


def filled_silhouette(ink_mask: Image.Image) -> Image.Image:
    """Ink plus the paper it encloses (a horse's face, a white piece's body).

    ``ink_mask`` is non-zero where the figure is inked, so the enclosed paper
    of a figure drawn in outline is a hole in it. Flooding the background from
    the image corners leaves those interior pixels, which belong to the figure:
    they must stay white over a dithered fill and opaque when the figure is
    pasted through the result. A corner that is itself ink seeds nothing.

    Returns:
        Mode '1' image, 255 over the ink and the paper it encloses, 0 outside.

    """
    field = Image.eval(ink_mask.convert("L"), lambda p: _INK if p else _PAPER)
    width, height = field.size
    for seed in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if field.getpixel(seed) == _PAPER:
            ImageDraw.floodfill(field, seed, _OUTSIDE)
    return field.point(lambda p: 0 if p == _OUTSIDE else 255).convert("1")
