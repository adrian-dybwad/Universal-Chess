# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Icon menu widget for e-paper display.

A menu composed of IconButtonWidget items with keyboard navigation.
Supports callbacks for selection and external key event routing.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image

from .framework.widget import Widget
from .icon_button import IconButtonWidget
from .text_scale import DEFAULT_TEXT_SIZE, normalize_text_size, scale_font

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)


def _get_board():
    """Import and return the board module.

    Deferred to avoid a circular import and premature hardware initialization;
    after the first call the import is a ``sys.modules`` lookup.
    """
    from universalchess.board import board

    return board


@dataclass
class IconMenuEntry:
    """Configuration for a menu entry.

    Attributes:
        key: Unique identifier returned on selection
        label: Display text. Empty or whitespace means icon-only: the
            renderer centers the glyph and does not reserve a text slot.
        icon_name: Icon identifier for rendering
        enabled: Whether the entry is interactable. A disabled entry (False)
                   still renders -- greyed/faded -- and is skipped during
                   navigation and cannot be activated; it is NOT hidden. Hide a
                   row by omitting it (e.g. via the catalog's ``visibleWhen``),
                   never by setting enabled=False.
        selectable: Whether the entry can be focused. Non-selectable entries
                   (headers/readouts) render normally but are skipped during
                   navigation and cannot be activated.
        height_ratio: Relative height weight (default 1.0, use 2.0 for double height)
        max_height: Maximum height in pixels (None for no limit)
        icon_size: Custom icon size in pixels (None uses default based on button height)
        layout: Button layout - 'horizontal' (icon left) or 'vertical' (icon top centered)
        font_size: Font size in pixels (default 16)
        bold: Whether to render text in bold (default False)
        border_width: Width of button border in pixels (default 2). 0 skips
                   the stroke.
        description: Optional long description text rendered below the icon+label area.
                    Displayed as smaller, word-wrapped text spanning the full button width.
        description_font_size: Font size for description text (default 11)
        scale_with_text_size: When True (default), Display > Text Size multiplies
                    font_size, description_font_size, and max_height. False keeps
                    the declared sizes (the Text Size option list previews 13/16/20).
        icon_image: Optional pre-rendered image used as the main icon instead of
                    a drawn icon_name (e.g. a chess-piece sprite preview).
        icon_mask: Optional transparency mask for icon_image (opaque where the
                    image should show); required to composite onto the menu
                    background rather than painting a solid box.
        selected_icon_image: Optional opaque image shown as the icon while the
                    entry is selected, in place of darkening the whole button
                    (see IconButtonWidget).
        trailing_icon_name: Optional icon drawn at the right edge of the button
                    (e.g. "radio_checked"/"radio_empty" to mark a radio selection).
        row: Optional id. Consecutive entries with the same non-empty row share
                    one visual line (half-width columns). None is a full-width
                    band of its own. The board has no left/right keys, so UP/DOWN
                    still visits each half.

    """

    key: str
    label: str
    icon_name: str
    enabled: bool = True
    selectable: bool = True
    # Help tip shown by the e-paper help dialog when this entry is focused and
    # the HELP key is pressed. Sourced from the menu catalog; None when no tip.
    help: str | None = None
    height_ratio: float = 1.0
    max_height: int = None
    icon_size: int = None
    layout: str = "horizontal"
    font_size: int = 16
    bold: bool = False
    border_width: int = 2
    description: str = None
    description_font_size: int = 11
    icon_image: Image.Image | None = None
    icon_mask: Image.Image | None = None
    selected_icon_image: Image.Image | None = None
    trailing_icon_name: str | None = None
    scale_with_text_size: bool = True
    row: str | None = None


class IconMenuWidget(Widget):
    """Widget displaying a menu of large icon buttons.

    Displays a vertical list of icon buttons with keyboard navigation.
    Supports UP/DOWN for navigation, TICK for selection, BACK for cancel.

    ``refresh_priority`` is True so an in-game overlay (Confirm Move, takeback,
    draw) still paints highlight changes while a timed clock has put the panel
    in clock-driven refresh. show_menu tears the clock widget down; without this
    flag the selection redraw waits for a tick that never comes.

    When there are more entries than can fit on screen (based on min_button_height),
    the menu becomes scrollable. Navigation automatically scrolls to keep the
    selected item visible.

    Can be used in two modes:
    1. Callback mode: Provide on_select callback, call handle_key() externally
    2. Blocking mode: Call wait_for_selection() which blocks until user selects

    Attributes:
        entries: List of menu entry configurations
        selected_index: Currently highlighted entry index
        scroll_offset: Index of first visible entry (for scrolling)

    """

    refresh_priority = True

    def __init__(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        update_callback,
        entries: list[IconMenuEntry],
        selected_index: int = 0,
        on_select: Callable[[str], None] | None = None,
        on_back: Callable[[], None] | None = None,
        on_index_change: Callable[[int], None] | None = None,
        button_height: int = 70,
        button_margin: int = 4,
        background_shade: int = 2,
        min_button_height: int = 45,
        text_size: str = DEFAULT_TEXT_SIZE,
    ):
        """Initialize icon menu widget.

        Args:
            x: X position of widget
            y: Y position of widget
            width: Widget width
            height: Widget height
            update_callback: Callback to trigger display updates. Must not be None.
            entries: List of menu entry configurations
            selected_index: Initial selected entry index
            on_select: Optional callback(key) when entry is selected with TICK
            on_back: Optional callback() when BACK is pressed
            on_index_change: Optional callback(index) fired whenever the cursor
                moves to a different entry. Used to persist the live cursor
                position so it survives a process restart (which interrupts the
                blocked menu before any save-on-exit could run).
            button_height: Height of each button (default 70)
            button_margin: Margin around buttons, passed to each button (default 4)
            background_shade: Dithered background shade 0-16 (default 2 = ~12.5% grey)
            min_button_height: Minimum button height before scrolling (default 45).
                Scaled by ``text_size`` so Large rows are taller.
            text_size: Display > Text Size name (small/medium/large). Scales
                entry fonts and the minimum row height unless an entry sets
                scale_with_text_size=False.

        """
        super().__init__(x, y, width, height, update_callback, background_shade=background_shade)

        # Disabled entries are NOT hidden: they render greyed and are skipped in
        # navigation (see _is_selectable). Hiding a row is done by omitting it
        # (e.g. the catalog's visibleWhen), never by enabled=False, so the user
        # always sees that a currently-unavailable option exists.
        self.entries = list(entries)

        # Clamp selected_index to valid range
        self.selected_index = min(selected_index, max(0, len(self.entries) - 1))

        # If the initial selection is not focusable (non-selectable header or a
        # disabled control), move to the first focusable entry.
        if self.entries and not self._is_selectable(self.selected_index):
            self.selected_index = self._find_first_selectable()

        # Callbacks for external use
        self.on_select = on_select
        self.on_back = on_back
        self.on_index_change = on_index_change

        # Layout
        self.button_height = button_height
        self.button_margin = button_margin
        self._text_size = normalize_text_size(text_size)
        self.min_button_height = scale_font(min_button_height, self._text_size)

        # Scrolling state
        self.scroll_offset = 0  # Index of first visible entry
        self._visible_count = 0  # Number of visual rows that fit on screen
        self._visible_entry_indices: list[int] = []

        # Selection event handling for blocking mode
        self._selection_event = threading.Event()
        self._selection_result: str | None = None
        self._active = False

        # Create button widgets for visible entries
        self._buttons: list[IconButtonWidget] = []
        self._calculate_visible_count()

        # Adjust scroll_offset so selected item is visible before creating buttons
        visual_rows = self._visual_rows()
        selected_row = self._visual_row_index_of(self.selected_index)
        if self._visible_count < len(visual_rows) and selected_row >= self._visible_count:
            self.scroll_offset = selected_row - self._visible_count + 1

        self._create_buttons()

        log.info(
            f"IconMenuWidget: Created with {len(self.entries)} entries, "
            f"{self._visible_count} visible at a time"
        )

    def _handle_child_update(self, full: bool = False, immediate: bool = False):
        """Handle update requests from child widgets by forwarding to parent callback."""
        return self._update_callback(full, immediate)

    def _visual_rows(self) -> list[list[int]]:
        """Group consecutive entries that share a ``row`` id into visual lines.

        An entry with ``row`` None is a full-width band. Consecutive entries with
        the same non-empty ``row`` share one line (half-width columns).
        """
        rows: list[list[int]] = []
        index = 0
        while index < len(self.entries):
            row_id = self.entries[index].row
            if row_id:
                group = [index]
                index += 1
                while index < len(self.entries) and self.entries[index].row == row_id:
                    group.append(index)
                    index += 1
                rows.append(group)
            else:
                rows.append([index])
                index += 1
        return rows

    def _visual_row_index_of(self, entry_index: int) -> int:
        """Visual-row index that contains ``entry_index``, or 0 if none."""
        for row_index, group in enumerate(self._visual_rows()):
            if entry_index in group:
                return row_index
        return 0

    def _row_height_ratio(self, indices: list[int]) -> float:
        """Height weight of a visual row: the max of its members, not the sum.

        Sharing a line must not consume two stacked units or PLAY shrinks and
        the menu can start scrolling.
        """
        return max(self.entries[index].height_ratio for index in indices)

    def _calculate_visible_count(self) -> None:
        """Calculate how many visual rows can fit on screen.

        Uses min_button_height to determine if scrolling is needed.
        Each visual row's minimum height is min_button_height * height_ratio.
        """
        rows = self._visual_rows()
        if not rows:
            self._visible_count = 0
            return

        min_total_height = sum(
            self.min_button_height * self._row_height_ratio(group) for group in rows
        )

        if min_total_height <= self.height:
            self._visible_count = len(rows)
            return

        accumulated_height = 0
        visible = 0
        for group in rows:
            row_min_height = self.min_button_height * self._row_height_ratio(group)
            if accumulated_height + row_min_height <= self.height:
                accumulated_height += row_min_height
                visible += 1
            else:
                break
        self._visible_count = max(1, visible)

    def _create_buttons(self) -> None:
        """Create IconButtonWidget instances for visible visual rows.

        Shared-row members sit side by side at half width. Full-width entries
        occupy the panel. Heights are proportional to each visual row's
        height_ratio within the visible subset.
        """
        self._buttons = []
        self._visible_entry_indices = []

        if not self.entries or self._visible_count == 0:
            return

        visual_rows = self._visual_rows()
        visible_start = self.scroll_offset
        visible_end = min(visible_start + self._visible_count, len(visual_rows))
        visible_groups = visual_rows[visible_start:visible_end]
        if not visible_groups:
            return

        total_ratio = sum(self._row_height_ratio(group) for group in visible_groups)
        available_height = self.height

        current_y = 0
        for group in visible_groups:
            button_height = int(available_height * self._row_height_ratio(group) / total_ratio)
            columns = len(group)
            for column, actual_idx in enumerate(group):
                entry = self.entries[actual_idx]
                column_width = self.width // columns
                x = column * column_width
                width = self.width - x if column == columns - 1 else column_width
                height = self._clamped_button_height(entry, button_height)
                self._buttons.append(
                    self._make_button(
                        entry,
                        x=x,
                        y=current_y,
                        width=width,
                        height=height,
                        selected=(actual_idx == self.selected_index),
                    )
                )
                self._visible_entry_indices.append(actual_idx)
            current_y += button_height

    def _clamped_button_height(self, entry: IconMenuEntry, button_height: int) -> int:
        """Apply max_height when the entry is selectable."""
        max_height = entry.max_height
        if entry.scale_with_text_size and max_height is not None:
            max_height = scale_font(max_height, self._text_size)
        if entry.selectable and max_height is not None and button_height > max_height:
            return max_height
        return button_height

    def _make_button(
        self,
        entry: IconMenuEntry,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        selected: bool,
    ) -> IconButtonWidget:
        """Build one visible button from an entry and its allocated box."""
        if entry.icon_size is not None:
            icon_size = entry.icon_size
        else:
            icon_size = min(36, max(20, height - 24))

        if entry.scale_with_text_size:
            font_size = scale_font(entry.font_size, self._text_size)
            description_font_size = scale_font(entry.description_font_size, self._text_size)
        else:
            font_size = entry.font_size
            description_font_size = entry.description_font_size

        return IconButtonWidget(
            x,
            y,
            width,
            height,
            self._handle_child_update,
            key=entry.key,
            label=entry.label,
            icon_name=entry.icon_name,
            selected=selected,
            enabled=entry.enabled,
            margin=self.button_margin,
            icon_size=icon_size,
            layout=entry.layout,
            font_size=font_size,
            bold=entry.bold,
            border_width=entry.border_width,
            description=entry.description,
            description_font_size=description_font_size,
            icon_image=entry.icon_image,
            icon_mask=entry.icon_mask,
            selected_icon_image=entry.selected_icon_image,
            trailing_icon_name=entry.trailing_icon_name,
        )

    def _ensure_selection_visible(self) -> bool:
        """Ensure the currently selected item is within the visible scroll region.

        Adjusts scroll_offset if the selected item is outside the visible area.

        Returns:
            True if scroll_offset was changed, False otherwise

        """
        if self._visible_count >= len(self._visual_rows()):
            # No scrolling needed - all visual rows visible
            return False

        row_index = self._visual_row_index_of(self.selected_index)
        if row_index < self.scroll_offset:
            self.scroll_offset = row_index
            return True
        if row_index >= self.scroll_offset + self._visible_count:
            self.scroll_offset = row_index - self._visible_count + 1
            return True
        return False

    def _is_selectable(self, index: int) -> bool:
        """Check if the entry at the given index can be focused/activated.

        An entry is focusable only when it is both ``selectable`` (not a
        header/readout) and ``enabled`` (not a disabled/greyed control). Folding
        ``enabled`` in here is what makes a disabled row visible-but-inert: it
        renders, but navigation skips it and TICK (which gates on this) ignores
        it.

        Args:
            index: Entry index to check

        Returns:
            True if entry exists and is focusable, False otherwise

        """
        if 0 <= index < len(self.entries):
            entry = self.entries[index]
            return entry.selectable and entry.enabled
        return False

    def _find_next_selectable(self, start: int, direction: int) -> int:
        """Find the next selectable entry in the given direction.

        Wraps around if reaching the end of the list.

        Args:
            start: Starting index
            direction: 1 for forward/down, -1 for backward/up

        Returns:
            Index of next selectable entry, or start if none found

        """
        if not self.entries:
            return start

        count = len(self.entries)
        current = start

        # Try each entry once
        for _ in range(count):
            current = (current + direction) % count
            if self._is_selectable(current):
                return current

        # No selectable entries found, return original
        return start

    def _find_first_selectable(self) -> int:
        """Find the first selectable entry.

        Returns:
            Index of first selectable entry, or 0 if none found

        """
        for i in range(len(self.entries)):
            if self._is_selectable(i):
                return i
        return 0

    def set_selection(self, index: int) -> None:
        """Set the current selection index, scrolling if needed.

        Automatically adjusts scroll_offset to keep the selected item visible.

        Args:
            index: New selection index

        """
        new_index = max(0, min(index, len(self.entries) - 1))
        if new_index == self.selected_index:
            return

        self.selected_index = new_index

        # Persist the new cursor position immediately. A process restart (SIGTERM)
        # interrupts the blocked menu wait, so persisting only on menu exit would
        # lose the live cursor; the callback writes it on every move instead.
        if self.on_index_change is not None:
            self.on_index_change(new_index)

        # Check if we need to scroll to keep selection visible
        needs_rebuild = self._ensure_selection_visible()

        if needs_rebuild:
            # Rebuild buttons with new scroll position
            self._create_buttons()
        else:
            # Just update selection state on existing buttons
            for vis_idx, button in enumerate(self._buttons):
                actual_idx = self._visible_entry_indices[vis_idx]
                button.set_selected(actual_idx == self.selected_index)

        self.invalidate_and_update(immediate=True)

    def get_selected_key(self) -> str | None:
        """Get the key of the currently selected entry.

        Returns:
            Key string of selected entry, or None if no entries

        """
        if self.entries and self.selected_index < len(self.entries):
            return self.entries[self.selected_index].key
        return None

    def get_selected_help(self) -> str | None:
        """Get the help tip of the currently focused entry.

        Returns the focused entry's ``help`` text (from the catalog), or None if
        there are no entries or the entry has no help. Used by the board help
        dialog when HELP is pressed.
        """
        if self.entries and self.selected_index < len(self.entries):
            return self.entries[self.selected_index].help
        return None

    def render(self, sprite: Image.Image) -> None:
        """Render the menu with all buttons onto the sprite."""
        # Draw background
        self.draw_background_on_sprite(sprite)

        # Draw each button onto sprite
        for button in self._buttons:
            button.draw_on(sprite, button.x, button.y)

    def handle_key(self, key_id) -> bool:
        """Handle key press events.

        Routes key events to navigate menu and trigger selection.
        Can be called externally to send key events to this menu.

        Non-selectable entries are skipped during navigation. Pressing TICK
        on a non-selectable entry does nothing.

        Args:
            key_id: Key identifier from board

        Returns:
            True if key was handled, False otherwise

        """
        if not self._active:
            return False

        board = _get_board()

        if key_id == board.Key.UP:
            # Move up, skipping non-selectable entries, with wrap-around
            next_idx = self._find_next_selectable(self.selected_index, -1)
            self.set_selection(next_idx)
            return True

        if key_id == board.Key.DOWN:
            # Move down, skipping non-selectable entries, with wrap-around
            next_idx = self._find_next_selectable(self.selected_index, 1)
            self.set_selection(next_idx)
            return True

        if key_id == board.Key.TICK:
            # Selection confirmed - only if current entry is selectable
            if not self._is_selectable(self.selected_index):
                # Non-selectable entry - do nothing
                return True

            selected_key = self.get_selected_key()
            # An empty-string key is a valid selectable value (e.g. the Basic
            # time-control preset persists ""), so distinguish it from the
            # genuine "no entries" case (None): only None means there is nothing
            # to select and should back out. Coercing "" to BACK would make Basic
            # unselectable.
            if selected_key is not None:
                self._selection_result = selected_key
                if self.on_select:
                    self.on_select(selected_key)
            else:
                self._selection_result = "BACK"
            self._selection_event.set()
            return True

        if key_id == board.Key.BACK:
            self._selection_result = "BACK"
            if self.on_back:
                self.on_back()
            self._selection_event.set()
            return True

        if key_id == board.Key.HELP:
            self._selection_result = "HELP"
            self._selection_event.set()
            return True

        if key_id == board.Key.LONG_PLAY:
            self._selection_result = "SHUTDOWN"
            self._selection_event.set()
            return True

        return False

    def activate(self) -> None:
        """Activate the menu for key handling.

        Call this before using handle_key() in callback mode.

        Note: Does not clear selection state if a result is already pending.
        This handles the race condition where cancel_selection() is called
        before wait_for_selection() starts waiting.
        """
        self._active = True
        # Only clear if there's no pending result (handles race with cancel_selection)
        if self._selection_result is None:
            self._selection_event.clear()

    def deactivate(self) -> None:
        """Deactivate the menu from key handling."""
        self._active = False

    def wait_for_selection(self, initial_index: int = 0) -> str:
        """Block and wait for user selection via key presses.

        This is the blocking mode of operation. For non-blocking mode,
        use activate(), handle_key(), and deactivate() directly.

        Ensures the initial selection is scrolled into view even if the
        index hasn't changed (e.g., when returning to a parent menu).

        If the initial_index points to a non-selectable entry, the first
        selectable entry is selected instead.

        Args:
            initial_index: Initial selection index (must be selectable)

        Returns:
            Selected entry key, "BACK", "HELP", or "SHUTDOWN"

        """
        # Ensure initial_index points to a selectable entry
        if not self._is_selectable(initial_index):
            initial_index = self._find_first_selectable()

        # Set initial selection
        self.set_selection(initial_index)

        # Ensure the selected item is visible even if selection didn't change
        # This handles the case of returning to a menu where the selected item
        # is not in the visible scroll region
        if self._ensure_selection_visible():
            self._create_buttons()
            self.invalidate_and_update()

        # Activate key handling
        self.activate()

        try:
            log.info("IconMenuWidget: Waiting for selection...")
            result = self.wait_for_result()
            log.info(f"IconMenuWidget: Selection result='{result}'")
            return result
        finally:
            self.deactivate()

    def wait_for_result(self) -> str:
        """Block until a selection, cancel, or stop sets the result, and return it.

        The key is returned as set: an empty-string key is a valid selection
        (the Basic time-control preset persists ""), so only an absent result
        reads as "BACK" -- the nothing-selected meaning both menu callers give
        it. Returns at once when the result was set before the wait began.
        Leaves activation to the caller.

        Returns:
            Selected entry key, "BACK", "HELP", "SHUTDOWN", or the result given
            to :meth:`cancel_selection`.

        """
        self._selection_event.wait()
        if self._selection_result is None:
            return "BACK"
        return self._selection_result

    def cancel_selection(self, result: str = "CANCELLED") -> None:
        """Cancel the current selection wait with a custom result.

        This is useful for external events (like BLE connection) that need
        to interrupt the menu and trigger a specific action.

        Args:
            result: The result to return from wait_for_selection

        """
        self._active = False
        self._selection_result = result
        self._selection_event.set()

    def stop(self) -> None:
        """Stop the widget and release any blocked waits."""
        self._active = False
        self._selection_result = "BACK"
        self._selection_event.set()
        super().stop()


def create_icon_menu_entries(entries_config: list[dict]) -> list[IconMenuEntry]:
    """Helper to create IconMenuEntry list from config dictionaries.

    Args:
        entries_config: List of dicts with 'key', 'label', 'icon_name',
                       and optional 'enabled', 'height_ratio', 'max_height',
                       'icon_size', 'layout', 'font_size', 'bold',
                       'description', 'description_font_size',
                       'scale_with_text_size'

    Returns:
        List of IconMenuEntry objects

    """
    return [
        IconMenuEntry(
            key=e["key"],
            label=e["label"],
            icon_name=e["icon_name"],
            enabled=e.get("enabled", True),
            height_ratio=e.get("height_ratio", 1.0),
            max_height=e.get("max_height", None),
            icon_size=e.get("icon_size", None),
            layout=e.get("layout", "horizontal"),
            font_size=e.get("font_size", 16),
            bold=e.get("bold", False),
            description=e.get("description", None),
            description_font_size=e.get("description_font_size", 11),
            scale_with_text_size=e.get("scale_with_text_size", True),
        )
        for e in entries_config
    ]
