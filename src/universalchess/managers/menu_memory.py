"""Open a menu on the row last chosen in it, and remember the row chosen.

Every navigation menu shares one memory, keyed by a menu id, that holds the
key of the row last chosen there. A row is remembered by key, not index,
because rows come and go (Lichess, paired devices, installed engines). A
remembered row that is no longer shown leaves the menu on its own starting row.

Confirmations, pickers and the screens for one item do not use it: a
confirmation opens on Cancel, a picker opens on the current value, and an item
screen's rows belong to that item.
"""

from collections.abc import Callable
from typing import Protocol

from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.managers.menu import MenuManager, MenuSelection


class MenuChoiceMemory(Protocol):
    """Where each menu's last chosen row is kept; MenuContext is the board's."""

    def remember_choice(self, menu_id: str, key: str) -> None:
        """Record ``key`` as the row just chosen in ``menu_id``."""
        ...

    def remembered_choice(self, menu_id: str) -> str | None:
        """Return the row last chosen in ``menu_id``, or None for none."""
        ...


def opening_index(
    entries: list[IconMenuEntry], memory: MenuChoiceMemory, menu_id: str, default: int = 0
) -> int:
    """Return the index ``menu_id`` opens on: its remembered row, else ``default``.

    ``default`` is the menu's own starting row. A remembered row that is not
    shown, or is shown but cannot be selected, leaves the menu on it, so the
    cursor never lands on whichever row took the old one's place or on a heading.
    """
    key = memory.remembered_choice(menu_id)
    if key is None:
        return default
    for index, entry in enumerate(entries):
        if entry.key == key and entry.selectable and entry.enabled:
            return index
    return default


def remember_if_row(
    entries: list[IconMenuEntry], memory: MenuChoiceMemory, menu_id: str, key: str
) -> None:
    """Remember ``key`` for ``menu_id`` when it is one of the rows shown.

    BACK, SHUTDOWN, a lifted piece and the injected refresh keys are not rows,
    so they never replace the choice.
    """
    if any(entry.key == key for entry in entries):
        memory.remember_choice(menu_id, key)


def run_remembered_menu_loop(
    menu_manager: MenuManager,
    build_entries: Callable[[], list[IconMenuEntry]],
    handle_selection: Callable[[MenuSelection], MenuSelection | None],
    *,
    memory: MenuChoiceMemory,
    menu_id: str,
    initial_index: int = 0,
) -> MenuSelection | None:
    """Run ``menu_manager.run_menu_loop`` opening on, and remembering, the chosen row.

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
    )
