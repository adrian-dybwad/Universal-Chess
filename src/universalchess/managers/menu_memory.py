# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Open a menu on the row its cursor was last on, and record the cursor as it moves.

Every navigation menu shares one memory, keyed by a menu id, that holds the
key of the row the cursor was last on there. It is written on every cursor
move as well as on a selection, because a menu is also left without
selecting anything: PLAY into the game, a long press to shut down, a lifted
piece or a connecting app. A row is remembered by key, not index, because rows
come and go (Lichess, paired devices, installed engines). A remembered row
that is no longer shown leaves the menu on its own starting row.

Confirmations, pickers and the screens for one item do not use it: a
confirmation opens on Cancel, a picker opens on the current value, and an item
screen's rows belong to that item.
"""

from collections.abc import Callable, Sequence
from typing import Protocol

from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.managers.menu import MenuManager, MenuSelection


class MenuCursorMemory(Protocol):
    """Where each menu's cursor row is kept; MenuContext is the board's."""

    def remember_row(self, menu_id: str, key: str) -> None:
        """Record ``key`` as the row the cursor is on in ``menu_id``."""
        ...

    def remembered_row(self, menu_id: str) -> str | None:
        """Return the row the cursor was last on in ``menu_id``, or None for none."""
        ...


class ShowMenu(Protocol):
    """Shows ``entries`` and returns the key of the result, as board_app's ``_show_menu``."""

    def __call__(
        self,
        entries: list[IconMenuEntry],
        initial_index: int = 0,
        on_index_change: Callable[[int], None] | None = None,
    ) -> str:
        """Show the menu on ``initial_index``, reporting each cursor move."""
        ...


def opening_index(
    entries: Sequence[IconMenuEntry], memory: MenuCursorMemory, menu_id: str, default: int = 0
) -> int:
    """Return the index ``menu_id`` opens on: its remembered row, else ``default``.

    ``default`` is the menu's own starting row. A remembered row that is not
    shown, or is shown but cannot be selected, leaves the menu on it, so the
    cursor never lands on whichever row took the old one's place or on a heading.
    """
    key = memory.remembered_row(menu_id)
    if key is None:
        return default
    for index, entry in enumerate(entries):
        if entry.key == key and entry.selectable and entry.enabled:
            return index
    return default


def cursor_recorder(
    shown_entries: Callable[[], Sequence[IconMenuEntry]], memory: MenuCursorMemory, menu_id: str
) -> Callable[[int], None]:
    """Return an ``on_index_change`` callback that remembers the row under the cursor.

    ``shown_entries`` returns the entries currently on screen, because a menu
    loop rebuilds them between showings.
    """

    def record(index: int) -> None:
        entries = shown_entries()
        if 0 <= index < len(entries):
            memory.remember_row(menu_id, entries[index].key)

    return record


def remember_if_row(
    entries: Sequence[IconMenuEntry], memory: MenuCursorMemory, menu_id: str, key: str
) -> None:
    """Remember ``key`` for ``menu_id`` when it is one of the rows shown.

    BACK, SHUTDOWN, a lifted piece and the injected refresh keys are not rows,
    so they never replace the cursor row.
    """
    if any(entry.key == key for entry in entries):
        memory.remember_row(menu_id, key)


def show_remembered_menu(
    show_menu: ShowMenu,
    entries: list[IconMenuEntry],
    *,
    memory: MenuCursorMemory,
    menu_id: str,
    default: int = 0,
) -> str:
    """Show ``entries`` once on the remembered row, remembering the cursor and the result.

    For a menu its caller loops over itself (the main menu, Settings,
    Positions). ``default`` is the menu's own starting row.
    """
    result = show_menu(
        entries,
        initial_index=opening_index(entries, memory, menu_id, default),
        on_index_change=cursor_recorder(lambda: entries, memory, menu_id),
    )
    remember_if_row(entries, memory, menu_id, result)
    return result


def run_remembered_menu_loop(
    menu_manager: MenuManager,
    build_entries: Callable[[], list[IconMenuEntry]],
    handle_selection: Callable[[MenuSelection], MenuSelection | None],
    *,
    memory: MenuCursorMemory,
    menu_id: str,
    initial_index: int = 0,
) -> MenuSelection | None:
    """Run ``menu_manager.run_menu_loop`` on the remembered row, remembering the cursor.

    ``initial_index`` is the menu's own starting row, used when nothing is
    remembered or the remembered row is not shown.
    """
    shown: list[IconMenuEntry] = []

    def build_and_keep() -> list[IconMenuEntry]:
        shown[:] = build_entries()
        return list(shown)

    def remember_then_handle(selection: MenuSelection) -> MenuSelection | None:
        remember_if_row(shown, memory, menu_id, selection.key)
        return handle_selection(selection)

    return menu_manager.run_menu_loop(
        build_and_keep,
        remember_then_handle,
        initial_index=opening_index(build_entries(), memory, menu_id, initial_index),
        on_index_change=cursor_recorder(lambda: shown, memory, menu_id),
    )
