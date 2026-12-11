# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for AlertWidget CHECK / QUEEN alert refresh behavior.

Background / why these tests exist
----------------------------------
The AlertWidget shows either a CHECK alert or a YOUR QUEEN threat alert. These
can replace one another with no intervening hide() - e.g. white's queen is
threatened (QUEEN shown), then on the next move black gives check (CHECK should
show). The widget caches its rendered sprite, and the base Widget.show() only
invalidates/refreshes on a hidden->visible transition. A content switch while the
widget is already visible therefore left the stale cached sprite on screen,
producing the observed "Black has me in check, but YOUR QUEEN is displayed" bug.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from universalchess import i18n
from universalchess.epaper.alert_widget import AlertWidget
from universalchess.managers.display import DisplayManager
from universalchess.managers.protocol import ProtocolManager
from universalchess.resources import get_font
from universalchess.state.chess_game import ChessGameState

SHIPPED_LOCALES = sorted(
    path.stem for path in (Path(i18n.__file__).parent / "locale").glob("*.json")
)

# White king on e1 is in check from the black knight on c2 (knight attacks e1).
# Not checkmate, so the in-check state is stable. Taken from a real game log of
# the reported bug.
IN_CHECK_FEN = "3r2nr/1p1k1pbp/p2pp1p1/2p5/P1P1P3/2N3Pq/1PnP1P1N/R1B1KQ1R w KQ - 4 16"


def _make_widget(led_from_to_hint_callback=None):
    """Build an AlertWidget with a mock game state and a recording update callback.

    Returns (widget, updates) where updates is a list appended to on every
    display-update request.
    """
    game_state = MagicMock()
    updates = []

    def update_cb(full=False, immediate=False):
        updates.append((full, immediate))

    widget = AlertWidget(
        0,
        144,
        128,
        40,
        update_cb,
        game_state=game_state,
        led_from_to_hint_callback=led_from_to_hint_callback,
    )
    return widget, updates


def test_switch_queen_to_check_while_visible_invalidates_and_updates():
    """Switching QUEEN -> CHECK while already visible must re-render and refresh.

    Why: this is the exact reported regression. The QUEEN alert is on screen,
    then a move puts the king in check; the alert type changes while the widget
    stays visible.

    How the regression manifests: before the fix, super().show() saw the widget
    was already visible and did nothing, so _cached_sprite kept the stale QUEEN
    image and no update was requested - the panel showed YOUR QUEEN during check.
    """
    widget, updates = _make_widget()

    widget.show_queen_threat(False, 23, 5)
    assert widget.visible is True
    assert widget._alert_type == AlertWidget.ALERT_QUEEN

    # Simulate the Manager having rendered and cached the QUEEN sprite.
    widget._cached_sprite = Image.new("1", (widget.width, widget.height), 255)
    updates.clear()

    widget.show_check(False, 10, 4)

    assert widget._alert_type == AlertWidget.ALERT_CHECK
    assert widget._cached_sprite is None, (
        "stale QUEEN sprite must be invalidated when switching to CHECK"
    )
    assert len(updates) >= 1, "switching alert content while visible must request a display update"


def test_switch_check_to_queen_while_visible_invalidates_and_updates():
    """The reverse switch (CHECK -> QUEEN while visible) must also refresh.

    Why: symmetric to the reported bug; escaping check into a position where the
    queen is hanging must replace CHECK with YOUR QUEEN rather than leave the
    cached CHECK sprite on screen.
    """
    widget, updates = _make_widget()

    widget.show_check(False, 10, 4)
    widget._cached_sprite = Image.new("1", (widget.width, widget.height), 255)
    updates.clear()

    widget.show_queen_threat(False, 23, 5)

    assert widget._alert_type == AlertWidget.ALERT_QUEEN
    assert widget._cached_sprite is None
    assert len(updates) >= 1


def test_hint_defaults_to_white_mover_and_stores_notation_text():
    """show_hint keeps the formatted text and defaults the mover to White.

    Why: DisplayManager now formats the hint in the selected notation and passes
    the mover color for figurine piece art; callers that omit it (and existing
    behavior) must default to white art rather than crash.
    """
    widget, _ = _make_widget()

    widget.show_hint("e2e4", 12, 28)

    assert widget._alert_type == AlertWidget.ALERT_HINT
    assert widget._hint_text_value == "e2e4"
    assert widget._hint_white_side is True


def test_hint_renders_figurine_text_without_a_sprite_sheet():
    """A figurine hint renders (falling back to letters) instead of blanking.

    Why: figurine is the default notation, so the hint text can contain a glyph
    the bundled font cannot draw. render() must composite/letter-fallback the
    glyph via move_render rather than leave the panel blank or raise.

    How the regression manifests: if the figurine branch were missing, the
    canvas would stay all-white (extrema (255, 255)) because the glyph draws as
    nothing.
    """
    widget, _ = _make_widget()

    # Black knight-move hint: figurine glyph plus destination square.
    widget.show_hint("\u2658f3", 6, 21, white_side=False)
    assert widget._hint_white_side is False

    img = Image.new("1", (widget.width, widget.height), 255)
    widget.render(img)

    assert img.getextrema() == (0, 255)  # move drawn, not a blank panel


# Columns at the strip's right edge, inside its 1px border: the hint's position
# label sits there, and a short centered move ("e2e4" at the hint font) never
# reaches them.
LABEL_COLUMNS = range(108, 127)


def _has_ink_in_columns(img, columns):
    """True when any pixel in ``columns`` between the border rows is black."""
    return any(img.getpixel((x, y)) == 0 for x in columns for y in range(1, img.height - 1))


def _rendered(widget):
    """The strip as ``widget`` draws it now."""
    img = Image.new("1", (widget.width, widget.height), 255)
    widget.render(img)
    return img


@pytest.mark.parametrize(
    ("label", "expect_ink"), [(None, False), ("2/10", True)], ids=["no-label", "label"]
)
def test_hint_position_label_draws_at_the_right_edge(label, expect_ink):
    """The n/N label of a multi-move hint is drawn beside the move.

    Why: UP/DOWN step through the hint's moves and the label says which one is
    shown. A single-move hint has no label and must look as it always did.

    How the regression manifests: the label never draws (no ink at the right
    edge with a label) or a single-move hint gains a stray label (ink without).
    """
    widget, _ = _make_widget()
    widget.show_hint("e2e4", 12, 28, position_label=label)

    assert _has_ink_in_columns(_rendered(widget), LABEL_COLUMNS) is expect_ink


def test_setting_the_hint_label_redraws_without_flashing_the_leds():
    """Relabelling a shown hint draws the label, refreshes, and leaves the LEDs alone.

    Why: the hint's further moves arrive a moment after ?, and only the label
    changes then.

    How the regression manifests: a second LED flash (the board looks like it is
    offering a new move), no refresh request (the panel keeps the unlabelled
    strip), or no label in the drawn strip.
    """
    flashes = []

    def flash(from_sq, _to_sq, _repeat):
        flashes.append(from_sq)

    widget, updates = _make_widget(led_from_to_hint_callback=flash)
    widget.show_hint("e2e4", 12, 28)
    updates.clear()

    widget.set_hint_position_label("1/10")

    assert len(updates) >= 1
    assert flashes == [12]
    assert _has_ink_in_columns(_rendered(widget), LABEL_COLUMNS)


def test_is_showing_hint_only_true_for_a_visible_hint():
    """is_showing_hint distinguishes a shown hint from other alerts / hidden.

    Why: the ? key toggles the tip off only when a hint is actually displayed;
    it must not report a hint for a CHECK/QUEEN alert or when nothing is shown,
    or the key would dismiss the wrong alert (or no-op incorrectly).
    """
    widget, _ = _make_widget()
    assert widget.is_showing_hint() is False  # nothing shown yet

    widget.show_check(False, 10, 4)
    assert widget.is_showing_hint() is False  # a CHECK alert is not a hint

    widget.show_hint("e2e4", 12, 28)
    assert widget.is_showing_hint() is True

    widget.hide()
    assert widget.is_showing_hint() is False  # hidden hint no longer "showing"


def _make_widget_with_leds(lighting_error):
    """Build an AlertWidget whose LED callback raises ``lighting_error``."""

    def light(*_args):
        raise lighting_error

    return AlertWidget(
        0,
        144,
        128,
        40,
        lambda *_a, **_k: None,
        game_state=MagicMock(),
        led_from_to_hint_callback=light,
    )


def _show_check(widget):
    widget.show_check(is_black_in_check=False, attacker_square=10, king_square=4)


def _show_queen_threat(widget):
    widget.show_queen_threat(is_black_queen_threatened=False, attacker_square=23, queen_square=5)


def _show_hint(widget):
    widget.show_hint("e2e4", 12, 28)


_LIGHTING_ALERTS = pytest.mark.parametrize(
    "show", [_show_check, _show_queen_threat, _show_hint], ids=["check", "queen", "hint"]
)


@_LIGHTING_ALERTS
def test_a_board_that_cannot_light_the_leds_still_shows_the_alert(caplog, show):
    """A serial failure lighting the squares is a warning, and the alert is drawn.

    Why: the LEDs go to the board over its serial port, which can fail; the
    strip on the panel is the alert the player reads and must not depend on it.

    How a regression manifests: the record is an error rather than a warning,
    because the expected failure is logged as a defect, or the alert is still
    hidden, because the failure stopped it being shown. Every alert starts
    hidden and is made visible only after its LEDs are lit.
    """
    error = OSError("serial port gone")
    widget = _make_widget_with_leds(error)

    show(widget)

    warnings = [r for r in caplog.records if str(error) in r.getMessage()]
    assert [(r.levelname, r.exc_info) for r in warnings] == [("WARNING", None)]
    assert widget.visible is True


@_LIGHTING_ALERTS
def test_a_defect_lighting_the_leds_raises(show):
    """A failure other than the serial port's raises to the caller.

    Why: the check and queen alerts arrive through the game state's observer
    dispatch, which logs a raising observer with its traceback; the hint is
    shown from the help key. Catching every exception here hid defects as one
    error line with no traceback.

    How a regression manifests: the call returns normally, because the defect
    was swallowed and logged without its traceback.
    """
    error = RuntimeError("defect lighting the squares")
    widget = _make_widget_with_leds(error)

    with pytest.raises(RuntimeError) as raised:
        show(widget)

    assert raised.value is error


def _make_widget_for_state(state):
    """Build an AlertWidget observing the given ChessGameState.

    Returns (widget, updates). Mirrors how DisplayManager constructs a fresh
    AlertWidget (hidden by default) bound to the singleton game state.
    """
    updates = []

    def update_cb(full=False, immediate=False):
        updates.append((full, immediate))

    widget = AlertWidget(0, 144, 128, 40, update_cb, game_state=state)
    return widget, updates


def test_refresh_alerts_shows_check_on_freshly_built_widget():
    """A widget created while a check is already active must show CHECK on refresh.

    Why: when a transient UI (king-lift resign menu, kings-in-center menu) is
    cancelled, DisplayManager._init_widgets() rebuilds every widget, producing a
    brand-new AlertWidget that starts hidden. The check/threat alert is only ever
    raised by push_move()/reset(); rebuilding mid-check therefore silently drops
    it ("remove and replace a piece, the check alert goes away" bug). The rebuild
    path must re-derive the alert from the authoritative ChessGameState via
    refresh_alerts().

    How the regression manifests: without refresh_alerts() re-emitting the check,
    the freshly built widget stays hidden (visible False / _alert_type None) even
    though the position is still in check.
    """
    state = ChessGameState()
    state.set_position(IN_CHECK_FEN)
    assert state.is_check is True

    # Fresh widget (as produced by a rebuild) starts hidden and unaware of check.
    widget, _ = _make_widget_for_state(state)
    assert widget.visible is False
    assert widget._alert_type is None

    state.refresh_alerts()

    assert widget.visible is True, "rebuilt widget must show the still-active check"
    assert widget._alert_type == AlertWidget.ALERT_CHECK


def test_refresh_alerts_hides_when_no_check_or_threat():
    """refresh_alerts() on a quiet position must clear a stale visible alert.

    Why: rebuilding widgets when there is no check/threat (the common case) must
    not leave an alert showing. refresh_alerts() routes through the same
    no-alert -> alert_clear path used after a move.

    How the regression manifests: if refresh_alerts() failed to fire alert_clear,
    a widget left visible from a prior state would remain on screen with no
    underlying threat.
    """
    state = ChessGameState()  # starting position: no check, no threat
    widget, _ = _make_widget_for_state(state)

    # Force the widget visible as if a prior alert had been shown.
    widget.show_check(False, 10, 4)
    assert widget.visible is True

    state.refresh_alerts()

    assert widget.visible is False
    assert widget._alert_type is None


def test_the_engine_wait_alert_draws_and_is_not_a_hint():
    """The engine-wait alert is shown, drawn, and reported apart from a hint.

    Why: after its reply is taken back by hand the engine waits, and the strip
    is the only place that says TICK lets it move. ? toggles only a hint, so
    the wait must not read as one. How the regression manifests: the alert is
    not visible, renders blank (extrema (255, 255)), reports itself as a hint,
    or stays reported after hide().
    """
    widget, _ = _make_widget()

    widget.show_engine_waits()

    assert widget.visible is True
    assert widget.is_showing_engine_waits() is True
    assert widget.is_showing_hint() is False
    img = Image.new("1", (widget.width, widget.height), 255)
    widget.render(img)
    assert img.getextrema() == (0, 255)

    widget.hide_engine_waits()
    assert widget.visible is False
    assert widget.is_showing_engine_waits() is False


def test_ending_the_engine_wait_leaves_a_later_check_alert_up():
    """hide_engine_waits hides only the wait, never an alert that replaced it.

    Why: the wait ends when the engine is asked to move, and a CHECK can be on
    the strip by then. How the regression manifests: the strip is hidden, so
    the CHECK alert is gone.
    """
    widget, _ = _make_widget()
    widget.show_engine_waits()
    widget.show_check(is_black_in_check=True, attacker_square=10, king_square=60)

    widget.hide_engine_waits()

    assert widget.visible is True
    assert widget.is_showing_engine_waits() is False
    assert widget.is_showing_hint() is False


def test_the_display_shows_and_ends_the_engine_wait_on_the_alert_strip():
    """DisplayManager.show_engine_waits shows the wait; hide_engine_waits ends it.

    Why: they are the callbacks the app hands GameManager for the wait. How
    the regression manifests: the strip does not show the wait, or still
    shows it after it ends.
    """
    widget, _ = _make_widget()
    manager = object.__new__(DisplayManager)
    manager.alert_widget = widget

    manager.show_engine_waits()
    assert widget.is_showing_engine_waits() is True

    manager.hide_engine_waits()
    assert widget.is_showing_engine_waits() is False


def test_the_protocol_hands_the_engine_wait_callbacks_to_the_game():
    """ProtocolManager's engine-wait setters set GameManager's two callbacks.

    Why: the app reaches GameManager's callbacks only through ProtocolManager.
    How the regression manifests: the game keeps no callback, so the display
    is never told the engine waits, or never told the wait ended.
    """
    game_manager = MagicMock()
    protocol = ProtocolManager(game_manager=game_manager)

    def on_wait():
        return None

    def on_wait_end():
        return None

    protocol.set_on_engine_wait(on_wait)
    protocol.set_on_engine_wait_end(on_wait_end)

    assert game_manager.on_engine_wait is on_wait
    assert game_manager.on_engine_wait_end is on_wait_end


@pytest.mark.parametrize("locale", SHIPPED_LOCALES)
def test_the_engine_wait_text_fits_the_alert_strip_in_every_language(locale):
    """Each line of the wait text fits the strip's width, and the lines its height.

    Why: the strip is 128 by 40 pixels and the text names the TICK key, so a
    line cut off at the edge hides the instruction. How the regression
    manifests: the locale's text has a line wider than the strip, or more
    lines than its height holds at the wait font size. Measured with the
    board's font; PIL's default font ignores the size and passed Italian and
    Turkish lines that overflow the strip on the board.
    """
    widget, _ = _make_widget()
    font = get_font(AlertWidget.ENGINE_WAITS_FONT_SIZE)
    ascent, descent = font.getmetrics()
    lines = i18n.translate(locale, "alert.engine_waits").split("\n")

    widest = max(font.getlength(line) for line in lines)
    assert widest <= widget.width, f"{locale}: {lines} is {widest}px wide"
    assert len(lines) * (ascent + descent) <= widget.height
