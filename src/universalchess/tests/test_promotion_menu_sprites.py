# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The promotion menu shows the promoting side's pieces from the selected sprite sheet.

The menu used to draw its own vector queen, rook, bishop and knight, so the
pieces offered for promotion did not match the pieces on the board once a
different sheet was chosen under Display > Board > Sprites. Each button now
carries the piece cut out of the sheet the board draws with: the ink as the
icon, and a mask over the piece's body (outline and enclosed interior) so the
button shows around it. The selected button shows the piece on its dark
square instead of darkening the whole button, so the label stays black on
white.

The synthetic sheets draw each promotion piece as an 8 px square at its own
offset: a ring for White (white body, black outline) and a solid square for
Black. The same art is laid out in each of the three sheet formats the board
reads (LEGACY, SPLIT, COLORWAY); LEGACY bakes the dark square into row 1 as a
checkerboard, and the other two have the board draw it.
"""

import logging
from types import SimpleNamespace

import pytest
from PIL import Image

import universalchess.managers.display as display_module
from universalchess.board.settings import Settings
from universalchess.epaper.chess_board import TILE
from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.tests.display_manager_harness import build_display_manager

SELECTED_SHEET = "retro"
DEFAULT_SHEET = "default"
PROMOTION_PIECES = "QRBN"
MENU_KEYS = ["q", "r", "b", "n"]
GLYPH_SIDE = 8
# Each piece's square starts this many pixels in, plus its index in PROMOTION_PIECES,
# so a menu showing the wrong piece shows a square at the wrong offset.
GLYPH_FIRST_ORIGIN = 3
FEN_ORDER = "PRNBQKprnbqk"
COLORWAY_TYPE_ORDER = "KQBNRP"
INK = 0
PAPER = 255
OPAQUE = 255
PROMOTION_ICON_SIZE = 2 * TILE


def _square(piece: str) -> set[tuple[int, int]]:
    origin = GLYPH_FIRST_ORIGIN + PROMOTION_PIECES.index(piece.upper())
    span = range(origin, origin + GLYPH_SIDE)
    return {(x, y) for x in span for y in span}


def _ring(piece: str) -> set[tuple[int, int]]:
    square = _square(piece)
    low = min(x for x, _ in square)
    high = max(x for x, _ in square)
    return {(x, y) for x, y in square if low in (x, y) or high in (x, y)}


def _expected_ink(piece: str) -> set[tuple[int, int]]:
    return _ring(piece) if piece.isupper() else _square(piece)


def _far_from_square(piece: str) -> set[tuple[int, int]]:
    """Tile pixels at least two pixels from the piece's square.

    The COLORWAY board matte grows the silhouette by one pixel, so only pixels
    beyond that ring are certain to show the dark square.
    """
    square = _square(piece)
    low = min(x for x, _ in square) - 1
    high = max(x for x, _ in square) + 1
    return {
        (x, y)
        for x in range(TILE)
        for y in range(TILE)
        if not (low <= x <= high and low <= y <= high)
    }


def _promotion_pieces() -> str:
    return PROMOTION_PIECES + PROMOTION_PIECES.lower()


def _legacy_sheet(*, with_pieces: bool) -> Image.Image:
    """13x2 sheet; each piece baked onto a light square (row 0) and a dark one (row 1)."""
    sheet = Image.new("1", (13 * TILE, 2 * TILE), PAPER)
    if with_pieces:
        for piece in _promotion_pieces():
            left = (FEN_ORDER.index(piece) + 1) * TILE
            body = _square(piece)
            ink = _expected_ink(piece)
            for y in range(TILE):
                for x in range(TILE):
                    if (x, y) in ink:
                        sheet.putpixel((left + x, y), INK)
                    if (x, y) in ink or ((x, y) not in body and (x + y) % 2):
                        sheet.putpixel((left + x, TILE + y), INK)
    return sheet


def _split_sheet(*, with_pieces: bool) -> Image.Image:
    """12x2 sheet; row 0 is the ink glyph, row 1 the black silhouette."""
    sheet = Image.new("1", (12 * TILE, 2 * TILE), PAPER)
    if with_pieces:
        for piece in _promotion_pieces():
            left = FEN_ORDER.index(piece) * TILE
            for x, y in _expected_ink(piece):
                sheet.putpixel((left + x, y), INK)
            for x, y in _square(piece):
                sheet.putpixel((left + x, TILE + y), INK)
    return sheet


def _colorway_sheet(*, with_pieces: bool) -> Image.Image:
    """6x2 RGBA sheet; row 0 the black colourway, row 1 the white one."""
    sheet = Image.new("RGBA", (6 * TILE, 2 * TILE), (0, 0, 0, 0))
    if with_pieces:
        for piece in _promotion_pieces():
            left = COLORWAY_TYPE_ORDER.index(piece.upper()) * TILE
            top = TILE if piece.isupper() else 0
            ink = _expected_ink(piece)
            for x, y in _square(piece):
                level = INK if (x, y) in ink else PAPER
                sheet.putpixel((left + x, top + y), (level, level, level, OPAQUE))
    return sheet


SHEET_BUILDERS = {
    "legacy": _legacy_sheet,
    "split": _split_sheet,
    "colorway": _colorway_sheet,
}


class _Loader:
    """A resource loader holding the selected sheet and a default without pieces."""

    DEFAULT_SPRITE_SHEET = DEFAULT_SHEET

    def __init__(self, build_sheet):
        self._sheets = {
            SELECTED_SHEET: build_sheet(with_pieces=True),
            DEFAULT_SHEET: build_sheet(with_pieces=False),
        }

    def get_chess_sprites(self, name):
        return self._sheets.get(name)


def _read_selected_sheet(section, key, default=None):
    return SELECTED_SHEET if (section, key) == ("game", "chess_sprites") else default


@pytest.fixture
def open_promotion_menu(monkeypatch):
    """Open the promotion menu and return the entries it was built with.

    The menu widget is replaced by one that records its entries and picks the
    queen as soon as it is activated, so ``show_promotion_menu`` returns.
    """
    manager = build_display_manager(monkeypatch).manager
    monkeypatch.setattr(Settings, "read", staticmethod(_read_selected_sheet))

    def open_menu(*_args, entries, on_select, **_kwargs):
        opened.append(entries)
        return SimpleNamespace(
            activate=lambda: on_select("q"),
            deactivate=lambda: None,
            handle_key=lambda _key: None,
        )

    monkeypatch.setattr(display_module, "IconMenuWidget", open_menu)
    opened: list[list[IconMenuEntry]] = []

    def show(loader, *, is_white: bool) -> list[IconMenuEntry]:
        monkeypatch.setattr("universalchess.resources.get_resource_loader", lambda: loader)
        assert manager.show_promotion_menu(is_white) == "q"
        (entries,) = opened
        return entries

    return show


def _pixels_at_tile_scale(image: Image.Image, *, black: bool) -> set[tuple[int, int]]:
    """The black (or non-black) pixels of ``image`` shrunk back to one sprite tile.

    Nearest-neighbour shrinking undoes the menu's 2x scale exactly, so the
    check holds whether the icon is stored at tile size or already doubled.
    """
    tile = image.resize((TILE, TILE), Image.NEAREST).convert("L")
    return {
        (x, y) for x in range(TILE) for y in range(TILE) if (tile.getpixel((x, y)) == INK) == black
    }


def _ink_pixels(image: Image.Image) -> set[tuple[int, int]]:
    return _pixels_at_tile_scale(image, black=True)


def _opaque_pixels(mask: Image.Image) -> set[tuple[int, int]]:
    return _pixels_at_tile_scale(mask, black=False)


@pytest.mark.parametrize("layout", list(SHEET_BUILDERS))
@pytest.mark.parametrize("is_white", [True, False], ids=["white", "black"])
def test_the_promotion_menu_shows_the_selected_sheets_pieces(open_promotion_menu, layout, is_white):
    """Each button carries its piece from the selected sheet, in the promoting colour.

    Why: the menu drew vector pieces of its own, so after choosing a sprite
    sheet the promotion pieces did not match the board. How a regression
    manifests: icon_image is None (vector icons again); the ink is empty (the
    default sheet was read instead of the selected one); the ink is a solid
    square for White or a ring for Black (wrong colour); the square sits at
    another piece's offset (wrong piece); the mask misses the white body or
    reaches past the outline (the button shows through the piece, or a box is
    drawn around it); the icon is not twice the 16 px tile, so nearest
    scaling makes uneven pixels; or the selected icon is not the piece on a
    dark square (no ink away from the piece, or the piece drawn wrongly on it).
    """
    entries = open_promotion_menu(_Loader(SHEET_BUILDERS[layout]), is_white=is_white)

    pieces = PROMOTION_PIECES if is_white else PROMOTION_PIECES.lower()
    assert [entry.key for entry in entries] == MENU_KEYS
    for entry, piece in zip(entries, pieces, strict=True):
        assert entry.icon_image is not None, f"{piece} has no sprite icon"
        assert entry.icon_size == PROMOTION_ICON_SIZE
        assert _ink_pixels(entry.icon_image) == _expected_ink(piece)
        assert _opaque_pixels(entry.icon_mask) == _square(piece)
        selected = entry.selected_icon_image
        assert selected is not None, f"{piece} has no selected icon"
        assert selected.width == selected.height
        selected_ink = _ink_pixels(selected)
        assert selected_ink & _square(piece) == _expected_ink(piece)
        assert selected_ink & _far_from_square(piece), f"{piece} is not on a dark square"


def test_the_promotion_menu_without_a_sprite_sheet_still_offers_every_piece(
    open_promotion_menu, caplog
):
    """With no resource loader the menu still opens, unpictured, and says why.

    Why: promotion blocks the game until a piece is chosen, so a missing sheet
    must not stop the menu from opening; it is a broken install and is logged
    as an error. How a regression manifests: show_promotion_menu raises, a
    button is missing, a button carries a picture from somewhere else, or no
    error is logged.
    """
    with caplog.at_level(logging.ERROR):
        entries = open_promotion_menu(None, is_white=True)

    assert [entry.key for entry in entries] == MENU_KEYS
    assert all(entry.icon_image is None for entry in entries)
    assert all(entry.selected_icon_image is None for entry in entries)
    assert any(
        record.levelno == logging.ERROR and "sprite" in record.getMessage().lower()
        for record in caplog.records
    )
