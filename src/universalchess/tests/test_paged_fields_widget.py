# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the paged name/value field list.

The System Info readout is a list of fields, each a small name over its value.
Laid out as plain text, the names and values look the same and a page break can
fall between a name and its value. This view draws the two parts in different
sizes and measures page breaks in pixels, moving a whole field to the next page
rather than splitting it.

The invariants that matter: nothing is lost or reordered across pages, a field
that fits on a page is never split, nothing is drawn into the footer band, and a
field taller than a page still shows all of its lines.
"""

import pytest
from PIL import Image, ImageDraw

from universalchess.epaper.paged_fields import FieldPart, PagedFieldsWidget
from universalchess.epaper.paged_text import NavigationHint
from universalchess.resources import get_font

pytestmark = pytest.mark.usefixtures("bundled_fonts")

WIDTH = 112
HEIGHT = 222


def _widget(**kwargs) -> PagedFieldsWidget:
    """A field list the size of the Info dialog body, with a no-op update callback."""
    return PagedFieldsWidget(0, 0, WIDTH, HEIGHT, lambda *_a, **_k: None, **kwargs)


def _short_fields(count: int) -> list[tuple[str, str]]:
    """``count`` fields whose name and value are each one short, non-wrapping line."""
    return [(f"N{index}", f"V{index}") for index in range(count)]


def _all_pages(widget: PagedFieldsWidget) -> list[list[tuple[int, FieldPart, str]]]:
    """The layout of every page, walking the cursor from the first page."""
    pages = []
    for _ in range(widget.page_count):
        pages.append(widget.page_layout)
        widget.next_page()
    return pages


def _footer_ink(widget: PagedFieldsWidget) -> bool:
    """Whether anything is drawn in the footer band."""
    sprite = Image.new("L", (widget.width, widget.height), 255)
    widget.render(sprite)
    pixels = sprite.convert("1").load()
    footer_top = widget.height - widget.FOOTER_HEIGHT
    return any(
        pixels[x, y] == 0 for y in range(footer_top, widget.height) for x in range(widget.width)
    )


def test_no_fields_is_no_pages_and_no_footer():
    """With nothing to show there is nothing to page and no footer to draw.

    Why: a "Page 1 of 0" footer, or a cursor that claims to move, would make an
    empty readout look like a rendering fault.

    Failure: a page is reported, the cursor moves, or the footer band has ink.
    """
    widget = _widget()

    assert widget.page_count == 0
    assert widget.current_page == 0
    assert widget.page_layout == []
    assert widget.next_page() is False
    assert _footer_ink(widget) is False


def test_each_field_is_its_name_then_its_value_in_two_sizes():
    """A field lays out as its name line above its value line, the name smaller.

    Why: the size difference is what lets a reader tell a name from a value at a
    glance; with equal sizes the readout is an undifferentiated column of text.

    Failure: the parts are swapped or merged, or the name is not shorter than
    the value line.
    """
    widget = _widget(fields=[("Hostname", "dgt-test")])

    assert [(part, text) for _y, part, text in widget.page_layout] == [
        (FieldPart.NAME, "Hostname"),
        (FieldPart.VALUE, "dgt-test"),
    ]
    assert widget.line_height(FieldPart.NAME) < widget.line_height(FieldPart.VALUE)
    name_y, value_y = (y for y, _part, _text in widget.page_layout)
    assert value_y == name_y + widget.line_height(FieldPart.NAME)


def test_a_value_is_drawn_heavier_than_its_name():
    """The value line is bold, so readings stand out from the labels above them.

    Why: a size step alone (10pt over 12pt) is too slight to tell a name from a
    value at a glance on a 1-bit panel. With both fonts set to the same size,
    the same text drawn as name and as value can differ only by weight, so the
    value's extra ink isolates the bold.

    Failure: the value has no more black pixels than the name, because it is
    drawn in the regular weight.
    """
    size = 12
    widget = _widget(fields=[("Same", "Same")], name_font_size=size, value_font_size=size)
    sprite = Image.new("1", (widget.width, widget.height), 255)
    widget.render(sprite)
    pixels = sprite.load()
    (name_y, _name_part, _), (value_y, _value_part, _) = widget.page_layout
    line_height = widget.line_height(FieldPart.NAME)

    def ink(top: int) -> int:
        return sum(
            pixels[x, y] == 0 for y in range(top, top + line_height) for x in range(widget.width)
        )

    assert ink(value_y) > ink(name_y)


def test_fields_are_separated_by_the_gap_and_never_split_across_pages():
    """Every page holds whole fields, separated by the field gap, in order.

    Why this test exists: this is the reason the view exists. Splitting by line
    strands a name at the foot of one page with its value at the top of the
    next. Enough one-line fields for several pages are laid out, so a split
    would show as a page ending on a NAME line or starting on a VALUE line.

    Failure: a page boundary falls inside a field, two fields touch with no gap,
    or a field is lost, duplicated or reordered.
    """
    count = 30
    widget = _widget(fields=_short_fields(count))
    assert widget.page_count > 1, "the fixture must span several pages"

    seen = []
    for page in _all_pages(widget):
        parts = [part for _y, part, _text in page]
        assert parts == [FieldPart.NAME, FieldPart.VALUE] * (len(parts) // 2), parts
        # Each value line is followed, after the gap, by the next field's name.
        for value_index in range(1, len(page) - 1, 2):
            value_y, next_name_y = page[value_index][0], page[value_index + 1][0]
            assert next_name_y == value_y + widget.line_height(FieldPart.VALUE) + widget.FIELD_GAP
        seen.extend(text for _y, _part, text in page)

    assert seen == [text for name, value in _short_fields(count) for text in (name, value)]


def test_every_page_stays_inside_the_body_area():
    """No line on any page extends into the footer band.

    Why: pages measured against the whole panel would draw the last field over
    the page indicator. The layout is checked arithmetically on every page and
    by ink on a single page with the footer suppressed, where any ink in the
    band can only come from a field.

    Failure: a line's bottom passes the body height, or the band has ink.
    """
    widget = _widget(fields=_short_fields(30))
    for page in _all_pages(widget):
        for y, part, _text in page:
            assert y + widget.line_height(part) <= widget.body_height

    single = _widget(fields=_short_fields(1), footer_on_single_page=False)
    assert _footer_ink(single) is False


def test_a_field_taller_than_a_page_continues_on_the_next_without_loss():
    """A field that cannot fit on any page is split by line, losing nothing.

    Why: a fault explanation (a Bluetooth advertising fault runs to a paragraph)
    can be taller than a page; keeping fields whole must not drop it.

    Failure: lines of the long value are missing, or the field after it is lost.
    """
    widget = _widget()
    value_lines = [f"L{index}" for index in range(widget.body_height // 10)]
    widget.set_fields([("Long", "\n".join(value_lines)), ("Next", "After")])

    texts = [text for page in _all_pages(widget) for _y, _part, text in page]

    assert widget.page_count >= 2
    assert texts == ["Long", *value_lines, "Next", "After"]


def test_a_nameless_field_shows_only_its_value():
    """A field with an empty name draws just its value, with no blank name line.

    Why: the incomplete-shutdown warning is a statement, not a reading, so it
    has no name; an empty name line would push it down and read as a gap.

    Failure: a NAME line is laid out for the empty name.
    """
    widget = _widget(fields=[("", "Warning"), ("Hostname", "dgt-test")])

    assert [(part, text) for _y, part, text in widget.page_layout] == [
        (FieldPart.VALUE, "Warning"),
        (FieldPart.NAME, "Hostname"),
        (FieldPart.VALUE, "dgt-test"),
    ]


def test_a_long_value_wraps_to_the_panel_width():
    """A value wider than the panel wraps onto further VALUE lines.

    Why: device names and OS editions run past 112px; drawing them on one line
    clips the end off the panel.

    Failure: the value is a single line, or words are lost in the wrap.
    """
    value = "Raspberry Pi OS (bookworm), Lite edition with a long name"
    widget = _widget(fields=[("OS", value)])

    value_lines = [text for _y, part, text in widget.page_layout if part is FieldPart.VALUE]
    assert len(value_lines) > 1
    assert " ".join(value_lines) == value


@pytest.mark.parametrize(
    "value",
    ["1:20240709-2~bpo12+1+rpt3", "(firmware-brcm80211)", "6.12.47+rpt-rpi-v8-extra-long"],
)
def test_a_value_with_no_spaces_is_broken_to_fit_the_width(value):
    """A single token wider than the panel is broken across lines, losing nothing.

    Why this test exists: firmware versions, package names and kernel releases
    have no spaces, so a wrap that only breaks at spaces left them on one line
    and the panel clipped the end -- "1:20240709-2~bpo12+1+rpt3" showed as
    "1:20240709-2~bpo1". Each value here is wider than WIDTH at the value font.

    Failure: a VALUE line is wider than the panel (the end is clipped on
    screen), or the lines do not join back to the value (characters lost or
    added at a break).
    """
    widget = _widget(fields=[("Name", value)])
    font = get_font(PagedFieldsWidget.DEFAULT_VALUE_FONT_SIZE)
    measure = ImageDraw.Draw(Image.new("1", (1, 1)))
    assert measure.textlength(value, font=font) > WIDTH, "the fixture must be wider than the panel"

    value_lines = [text for _y, part, text in widget.page_layout if part is FieldPart.VALUE]

    assert len(value_lines) > 1
    assert all(measure.textlength(line, font=font) <= WIDTH for line in value_lines)
    assert "".join(value_lines) == value


def test_the_cursor_cycles_only_when_asked_and_the_footer_counts_pages():
    """Paging matches the text view: stop at the ends unless wrapping, footer numbered.

    Why: the Info dialog pages cyclically like every other UP/DOWN pager on the
    board, and the footer is the reader's only sign the list continues.

    Failure: a bare next_page wraps, wrap=True stops, or the label is off by one.
    """
    widget = _widget(fields=_short_fields(30), hint=NavigationHint.UP_DOWN)

    assert widget.footer_label == f"Page 1 of {widget.page_count}"
    assert widget.previous_page() is False
    assert widget.previous_page(wrap=True) is True
    assert widget.current_page == widget.page_count
    assert widget.next_page() is False
    assert widget.next_page(wrap=True) is True
    assert widget.current_page == 1
    assert widget.next_page() is True
    assert widget.footer_label == f"Page 2 of {widget.page_count}"


def test_larger_fonts_need_more_pages():
    """Font sizes set the line heights, and so how many fields fit on a page.

    Why: the board's Text Size setting scales the dialog. Scaling the font
    without re-measuring would keep the page breaks and overflow the panel.

    Failure: the larger fonts produce no more pages for the same fields.
    """
    small = _widget(fields=_short_fields(30), name_font_size=8, value_font_size=10)
    large = _widget(fields=_short_fields(30), name_font_size=12, value_font_size=15)

    assert large.page_count > small.page_count
