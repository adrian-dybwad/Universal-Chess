# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the modal paged dialogs: the menu help tip and System -> Info.

Both dialogs are one shell -- a title, a paged body, an instruction line, UP/DOWN
paging that cycles and any other key dismissing -- around different bodies: the
help tip is wrapped text, Info is a list of name/value fields. These tests pin
what the shell gives both, so the two cannot drift apart, and what Info adds.
"""

import pytest
from PIL import Image

from universalchess.epaper.help_dialog import HelpDialogWidget
from universalchess.epaper.info_dialog import InfoDialogWidget
from universalchess.epaper.paged_fields import FieldPart
from universalchess.i18n import t

pytestmark = pytest.mark.usefixtures("bundled_fonts")

PANEL_WIDTH = 128
PANEL_HEIGHT = 296

# Most blank rows allowed between the title's ink and the body's first ink. The
# dialog used to start its body 36px below the title's centre, which left 33
# blank rows -- two lines of body text -- under every title.
MAX_TITLE_TO_BODY_GAP_PX = 12


def _no_update(*_args: object, **_kwargs: object) -> None:
    """Update callback for a dialog rendered directly by the test."""


def _help_dialog() -> HelpDialogWidget:
    return HelpDialogWidget(_no_update, title="USB Gadget", body="Set up a position.")


def _info_dialog(fields: list[tuple[str, str]] | None = None) -> InfoDialogWidget:
    if fields is None:
        fields = [("Hostname", "dgt-test")]
    return InfoDialogWidget(_no_update, title="Info", fields=fields)


def _many_fields() -> list[tuple[str, str]]:
    """Enough short fields to need several pages of the Info dialog."""
    return [(f"Name {index}", f"Value {index}") for index in range(30)]


def _board():
    """The board module, for its Key constants."""
    from universalchess.board import board  # noqa: PLC0415 - deferred like the dialogs' own import

    return board


def _ink_rows(widget) -> list[int]:
    """The rows of the rendered dialog that hold any black pixel."""
    canvas = Image.new("1", (PANEL_WIDTH, PANEL_HEIGHT), 255)
    widget.draw_on(canvas, 0, 0)
    pixels = canvas.load()
    return [y for y in range(PANEL_HEIGHT) if any(pixels[x, y] == 0 for x in range(PANEL_WIDTH))]


@pytest.mark.parametrize("make_dialog", [_help_dialog, _info_dialog], ids=["help", "info"])
def test_the_body_starts_directly_under_the_title(make_dialog):
    """The body begins a few pixels below the title, not a band of blank rows lower.

    Why this test exists: every row above the body is a row the body cannot use,
    and on a 296px panel the old 33-row gap under the title was two lines of
    text per page -- enough to push Info onto an extra page. Both dialogs share
    the shell, so both are checked.

    Failure: the first blank run after the title is taller than
    MAX_TITLE_TO_BODY_GAP_PX, because the body was moved back down or the title
    was moved away from the top.
    """
    rows = _ink_rows(make_dialog())
    title_end = next(index for index in range(1, len(rows)) if rows[index] != rows[index - 1] + 1)

    gap = rows[title_end] - rows[title_end - 1] - 1

    assert 0 < gap <= MAX_TITLE_TO_BODY_GAP_PX, gap


def test_info_holds_its_title_and_fields():
    """The dialog keeps the title flattened to one line and the fields in order.

    Why: the board wiring is checked through these two properties (the title
    must be the menu row's own label), so they must report what is drawn.

    Failure: the title keeps a newline or the fields are reordered or copied
    wrongly.
    """
    fields = [("Hostname", "dgt-test"), ("Version", "2.0.0")]
    dialog = InfoDialogWidget(_no_update, title="System\nInfo", fields=fields)

    assert dialog.title == "System Info"
    assert dialog.fields == tuple(fields)


def test_info_draws_names_smaller_than_values():
    """Info lays out each name in a smaller font than its value.

    Why this test exists: the user-visible point of the field list is that a
    name and a value are told apart at a glance; the dialog must pass a smaller
    name font through to the list at every text size.

    Failure: the name line is as tall as, or taller than, the value line.
    """
    for text_size in ("small", "medium", "large"):
        dialog = InfoDialogWidget(_no_update, title="Info", fields=[], text_size=text_size)
        assert dialog.line_height(FieldPart.NAME) < dialog.line_height(FieldPart.VALUE)


def test_info_pages_on_up_and_down_cyclically_and_other_keys_dismiss():
    """A multi-page Info turns pages on the arrows and closes on anything else.

    Why this test exists: Info pages like the help tips and every other UP/DOWN
    pager on the board. An arrow that closed the dialog would make page two
    unreachable; a key that did not close it would trap the reader until the
    idle timeout.

    Failure: an arrow dismisses or does not wrap, the instruction does not name
    the paging keys, or a non-arrow key leaves the dialog open.
    """
    board = _board()
    dialog = _info_dialog(_many_fields())
    assert dialog.page_count > 1, "the fixture must span several pages"
    assert dialog.instruction == t("help.multi_page_instruction")

    assert dialog.handle_key(board.Key.UP) is True
    assert dialog.current_page == dialog.page_count
    assert dialog.handle_key(board.Key.DOWN) is True
    assert dialog.current_page == 1
    assert dialog.wait_for_dismiss(timeout=0.01) is False, "paging must not dismiss"

    assert dialog.handle_key(board.Key.TICK) is True
    assert dialog.wait_for_dismiss(timeout=0.01) is True


def test_a_one_page_info_says_any_button_and_closes_on_an_arrow():
    """With nothing to page, Info's instruction says any button, and an arrow closes it.

    Why: the instruction line must match what the keys do; an arrow swallowed on
    a single page would make the dialog look stuck.

    Failure: the paged wording appears, or DOWN leaves the dialog open.
    """
    board = _board()
    dialog = _info_dialog()

    assert dialog.page_count == 1
    assert dialog.instruction == t("about.press_any_button")
    assert dialog.handle_key(board.Key.DOWN) is True
    assert dialog.wait_for_dismiss(timeout=0.01) is True
