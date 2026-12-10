# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests that Positions is a main-menu entry on the board, as on the web.

Background / why these tests exist
----------------------------------
Positions was a Settings entry on the board while the web renders it as its own
page, reached from the main navigation rather than from inside Settings. So the
two interfaces disagreed about what kind of thing it is: a device setting, or a
way to start playing.

Setting up a position is the latter -- it begins a game from a chosen start,
which is what the row does when selected. It now sits in the board's main menu
beside Settings as a half-width pair, after PLAY / Lichess / Original Centaur.

The main menu is rendered from the shared ``main`` container but dispatched by
row key inside the main loop's ``_main_loop_pass()``, so a row added to the
container without a matching branch renders and then does nothing when
selected. That coupling is invisible in either file alone, so it is asserted
against the application module's source: the branch is a statement about the
code, and reading it with ``ast`` states it directly.
"""

import ast
import json
from pathlib import Path

import universalchess
from universalchess.epaper.icon_menu import IconMenuWidget
from universalchess.epaper.status_bar import STATUS_BAR_HEIGHT
from universalchess.menus.catalog.entry_builder import build_menu_entries
from universalchess.menus.catalog.loader import load_catalog
from universalchess.tests.app_source import function_node

# The panel the board renders the menu into, below the status bar. Mirrors what
# main() hands the MenuManager.
DISPLAY_WIDTH = 128
DISPLAY_HEIGHT = 296

CATALOG_JSON = Path(universalchess.__file__).resolve().parent / "menus" / "catalog" / "menu.json"

POSITIONS_NODE = "main.positions"
POSITIONS_KEY = "Positions"
LICHESS_NODE = "players.lichess"
LICHESS_KEY = "Lichess"
CENTAUR_NODE = "main.centaur"
ROOT_DISPATCH = "_main_loop_pass"
SETTINGS_DISPATCH = "_handle_settings"

# The rows Positions is placed between, by catalog id.
PLAY_NODE = "main.play"
SETTINGS_NODE = "main.settings"


def _catalog():
    return load_catalog()


def _compared_strings(function_name):
    """String literals the function compares against, i.e. the keys it dispatches.

    Includes ``in (...)`` membership tests as well as equality, since the root
    loop routes several tokens to the same branch that way.
    """
    compared = set()
    for node in ast.walk(function_node(function_name)):
        if not isinstance(node, ast.Compare):
            continue
        for comparator in node.comparators:
            if isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
                compared.add(comparator.value)
            elif isinstance(comparator, (ast.Tuple, ast.List, ast.Set)):
                compared.update(
                    element.value
                    for element in comparator.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                )
    return compared


def _raw_nodes():
    """The catalog as authored, keyed by id (needed for the ``key`` field)."""
    return {n["id"]: n for n in json.loads(CATALOG_JSON.read_text())["nodes"]}


def test_positions_is_a_main_menu_entry():
    """The main menu lists Positions directly.

    Why this test exists: this is the placement the web has -- Positions is a
    page of its own, not something inside Settings -- and it is what the move is
    for. Setting up a position starts a game, so it belongs with the other ways
    into one.

    How a regression manifests: the row returns to Settings, so the board again
    files a way of starting a game among the device settings.
    """
    catalog = _catalog()
    assert catalog.has_node(POSITIONS_NODE)
    assert POSITIONS_NODE in catalog.child_ids("main")


def test_positions_sits_with_settings_after_the_play_paths():
    """Positions sits next to Settings, after PLAY / Lichess / Original Centaur.

    Why this test exists: Positions and Settings are the half-width pair at the
    bottom of the root menu. They belong after the ways into a game (PLAY,
    Lichess, Original Centaur) so the primary actions stay full width.

    How a regression manifests: Positions returns between PLAY and Lichess,
    or Settings is no longer its neighbour.
    """
    children = _catalog().child_ids("main")
    assert children.index(PLAY_NODE) < children.index(LICHESS_NODE)
    assert children.index(LICHESS_NODE) < children.index(CENTAUR_NODE)
    assert children.index(CENTAUR_NODE) < children.index(POSITIONS_NODE)
    assert children.index(POSITIONS_NODE) + 1 == children.index(SETTINGS_NODE)


def test_positions_is_no_longer_a_settings_entry():
    """Settings no longer offers Positions.

    Why this test exists: leaving the old row would give the board two routes to
    the same screen and restore the mismatch this change removes.

    How a regression manifests: ``settings.positions`` resolves again, so
    Positions appears in both the main menu and Settings while the web has it in
    one place.
    """
    catalog = _catalog()
    assert not catalog.has_node("settings.positions")
    assert POSITIONS_NODE not in catalog.child_ids("settings")


def test_positions_keeps_the_key_and_platforms_it_is_dispatched_by():
    """The row keeps its dispatch key and stays on both platforms.

    Why this test exists: the root loop routes on the key, and the web needs the
    definition to keep supplying the page's label and icon. Moving the node
    between containers must not quietly change either.

    How a regression manifests: the key drifts and selecting Positions does
    nothing, or the node is narrowed to one platform and the other loses it.
    """
    node = _catalog().get_node(POSITIONS_NODE)
    assert node["key"] == POSITIONS_KEY
    assert node["type"] == "submenu"
    assert sorted(node.get("platforms", ["board", "web"])) == ["board", "web"]


def test_selecting_positions_from_the_main_menu_opens_it():
    """The root loop dispatches the Positions key.

    Why this test exists: the branch moved with the row. Without it the row
    renders and selecting it falls through to the end of the loop, redrawing the
    main menu -- which reads as a dead or frozen board rather than as missing
    wiring.

    How a regression manifests: the catalog gains the row and the main loop
    never matches its key, so Positions is unreachable from anywhere.
    """
    assert POSITIONS_KEY in _compared_strings(ROOT_DISPATCH)


def test_settings_no_longer_dispatches_positions():
    """The Settings handler stops routing a row it no longer shows.

    Why this test exists: dispatch left behind for a row that is gone is
    indistinguishable from dispatch still in use, and invites someone to restore
    the row it appears to support.

    How a regression manifests: both handlers claim Positions and it becomes
    unclear which menu owns it.
    """
    assert POSITIONS_KEY not in _compared_strings(SETTINGS_DISPATCH)


def test_lichess_lobby_is_a_main_menu_entry():
    """The main menu lists Lichess directly, after PLAY.

    Why this test exists: the lobby is a way into a game, not a Players setting.
    How a regression manifests: the row returns under Players, so starting a
    Lichess game is buried behind Settings → Players.
    """
    catalog = _catalog()
    assert catalog.has_node(LICHESS_NODE)
    assert LICHESS_NODE in catalog.child_ids("main")


def test_lichess_lobby_sits_between_play_and_centaur():
    """Lichess is ordered after PLAY and before Original Centaur.

    Why this test exists: the requested placement is Play, then Lichess when
    an account exists, then Original Centaur. How a regression manifests: it
    sits below Settings or above PLAY.
    """
    children = _catalog().child_ids("main")
    assert children.index(PLAY_NODE) < children.index(LICHESS_NODE)
    assert children.index(LICHESS_NODE) < children.index(CENTAUR_NODE)


def test_lichess_lobby_is_no_longer_a_players_entry():
    """Players no longer offers the Lichess lobby row.

    Why this test exists: leaving the old row would give two routes to the
    same screen. How a regression manifests: Players still lists players.lichess.
    """
    assert LICHESS_NODE not in _catalog().child_ids("settings.players")


def test_root_dispatch_handles_lichess():
    """Selecting Lichess on the main menu must have a dispatch branch.

    Why this test exists: the menu is rendered from the catalog but dispatched
    by row key. How a regression manifests: the row draws and does nothing.
    """
    assert LICHESS_KEY in _compared_strings(ROOT_DISPATCH)


def test_the_main_menu_still_fits_on_one_screen():
    """Play, Lichess, Original Centaur, and the Positions/Settings pair fit.

    Why this test exists: the main menu allocates height by visual row, so a
    pair that still consumed two stacked units would shrink PLAY and could
    start scrolling. PLAY is more than twice the height of every other row;
    Positions and Settings share a y and half the width.

    How a regression manifests: a later row or a raised weight pushes the
    total past the screen, or the pair stacks full-width again.
    """
    entries = build_menu_entries("main")
    widget = IconMenuWidget(
        0,
        STATUS_BAR_HEIGHT,
        DISPLAY_WIDTH,
        DISPLAY_HEIGHT - STATUS_BAR_HEIGHT,
        lambda *_a, **_k: None,
        entries=entries,
    )

    assert len(widget._buttons) == len(entries), "the main menu scrolls: a row is off screen"
    by_key = {button.key: button for button in widget._buttons}
    assert by_key["Positions"].y == by_key["Settings"].y
    assert by_key["Positions"].x == 0
    assert by_key["Settings"].x == by_key["Positions"].width
    assert by_key["Positions"].width + by_key["Settings"].width == DISPLAY_WIDTH
    assert by_key["Positions"].label == ""
    assert by_key["Settings"].label == ""
    assert by_key["Positions"].icon_name == "positions"
    assert by_key["Settings"].icon_name == "settings"
    heights = {button.key: button.height for button in widget._buttons}
    assert min(heights.values()) >= widget.min_button_height
    play_height = heights["Universal"]
    assert all(
        play_height >= 2 * height for key, height in heights.items() if key != "Universal"
    ), f"PLAY is no longer more than twice the height of every other row: {heights}"


def test_play_row_keeps_inset_around_the_logo_and_label():
    """The 80px knight and 32px PLAY label must sit inside the button frame.

    Why this test exists: when Lichess, Centaur, and the pair each took a
    full-height unit, the top cell was 112px and the 80+4+32 stack overflowed
    the 2px stroke. Those rows are 0.8 so PLAY is 2.4; the stack has spare
    pixels inside the same frame the other rows use.

    How a regression manifests: content_height minus the logo+gap+label is
    under 8px, or border_width is 0, so the artwork kisses the edges or
    the row looks unlike every other button.
    """
    entries = build_menu_entries("main")
    widget = IconMenuWidget(
        0,
        STATUS_BAR_HEIGHT,
        DISPLAY_WIDTH,
        DISPLAY_HEIGHT - STATUS_BAR_HEIGHT,
        lambda *_a, **_k: None,
        entries=entries,
    )
    play = next(button for button in widget._buttons if button.key == "Universal")
    assert play.border_width == 2
    chrome = 2 * (play.margin + play.border_width + play.padding)
    content_height = play.height - chrome
    stack = play.icon_size + 4 + play.font_size
    inset = content_height - stack
    assert inset >= 8, (
        f"PLAY only has {inset}px spare around the logo+label "
        f"(height={play.height}, content={content_height}, stack={stack})"
    )


def test_every_main_menu_row_can_actually_be_selected():
    """Each row in the main container has a dispatch branch in the main loop.

    Why this test exists: the main menu is rendered from the catalog but
    dispatched by row key, and nothing connects the two. This is the general
    invariant behind the Positions move rather than a check of that one row --
    the same gap that would silently break any future main-menu entry.

    How a regression manifests: a row is added to the container without its
    branch and does nothing when selected, with no error to explain why.
    """
    raw = _raw_nodes()
    dispatched = _compared_strings(ROOT_DISPATCH)
    undispatched = [
        f"{child_id} (key={raw[child_id].get('key')!r})"
        for child_id in _catalog().child_ids("main")
        if raw[child_id].get("key") not in dispatched
    ]
    assert undispatched == [], (
        f"these main-menu rows render but {ROOT_DISPATCH}() never matches their "
        f"key, so selecting them does nothing: {undispatched}"
    )
