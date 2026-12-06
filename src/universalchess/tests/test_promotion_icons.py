"""Promotion menu pieces are hollow for White and filled for Black.

The promotion menu shows the promoting side's pieces (``Qw``/``Qb`` and so on).
White draws the same silhouette as Black with the body left open, matching the
hollow white king and filled black king on the colour-choice menu and the
convention of chess diagrams.
"""

import pytest
from PIL import Image

from universalchess.epaper.icon_button import IconButtonWidget

BUTTON_SIZE = 60
PROMOTION_PIECES = ("Q", "R", "B", "N")
INK = 0


def _ink(icon_name: str) -> set[tuple[int, int]]:
    """The black pixels of an unselected, label-less button showing ``icon_name``."""
    widget = IconButtonWidget(
        0,
        0,
        BUTTON_SIZE,
        BUTTON_SIZE,
        update_callback=lambda *_a, **_k: None,
        key="piece",
        label="",
        icon_name=icon_name,
        layout="vertical",
    )
    sprite = Image.new("1", (BUTTON_SIZE, BUTTON_SIZE), 1)
    widget.render(sprite)
    pixels = sprite.load()
    return {(x, y) for x in range(BUTTON_SIZE) for y in range(BUTTON_SIZE) if pixels[x, y] == INK}


def _neighbours(pixel: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    x, y = pixel
    return ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))


@pytest.mark.parametrize("piece", PROMOTION_PIECES)
def test_the_white_promotion_piece_is_the_black_piece_with_its_body_left_open(piece):
    """White's piece keeps Black's outline and leaves the inside unpainted.

    Why: both colours drew the same filled piece, so the menu never showed
    which side was promoting, and it contradicted the hollow white king on
    the colour-choice menu. How a regression manifests: if White is filled
    again the two renders are equal and the strict-subset check fails; if
    White's outline drifts from Black's silhouette the edge check fails; if
    only the edge is thinned, with no open body, no unpainted pixel has all
    four neighbours unpainted.
    """
    filled = _ink(piece + "b")
    hollow = _ink(piece + "w")

    assert hollow < filled
    silhouette_edge = {p for p in filled if any(n not in filled for n in _neighbours(p))}
    assert silhouette_edge <= hollow
    opened = filled - hollow
    assert any(all(n in opened for n in _neighbours(p)) for p in opened)
