# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Status-bar widget showing the Bluetooth radio and connection state.

Querying and toggling the radio live in ``universalchess.connectivity.bluetooth``.
"""

from PIL import Image, ImageDraw

from universalchess.state import get_system
from universalchess.state.system import BT_CONNECTED, BT_DISABLED

from .framework.widget import Widget


class BluetoothStatusWidget(Widget):
    """Bluetooth status indicator widget showing connection state.

    Displays a Bluetooth icon with different states:
    - Solid icon when connected
    - Outline icon when enabled but not connected
    - Icon with X overlay when disabled

    Args:
        x: X position
        y: Y position
        width: Widget width in pixels
        height: Widget height in pixels
        update_callback: Callback to trigger display updates. Must not be None.

    """

    def __init__(self, x: int, y: int, width: int, height: int, update_callback):
        super().__init__(x, y, width, height, update_callback)
        self._width = width
        self._height = height
        self._state = get_system()
        self._state.on_bluetooth_change(self._on_bluetooth_change)

        # Set initial visibility based on state
        self.visible = self._state.bt_enabled

    def _on_bluetooth_change(self) -> None:
        """Called when Bluetooth state changes."""
        self.visible = self._state.bt_enabled
        self.invalidate_and_update()

    def stop(self) -> None:
        """Unregister from state."""
        self._state.remove_observer(self._on_bluetooth_change)

    def _draw_bluetooth_icon(self, draw: ImageDraw.Draw, connected: bool = False) -> None:
        """Draw the Bluetooth rune (ᛒ) onto the sprite, matching the menu glyph.

        The stem's top and bottom connect to two distinct right-hand vertices,
        and two long diagonals run from each right vertex to the opposite left
        tip, crossing the stem at its centre. Scales to fit within width x height
        with a 1px margin. (An earlier version collapsed both right arrows onto a
        single mid-right point, pinching the right side.)

        Args:
            draw: ImageDraw object for the sprite
            connected: If True, draw with thicker lines (connected state)

        """
        margin = 1
        icon_h = self._height - 2 * margin
        line_width = 2 if connected else 1

        # Centre the glyph in the sprite. The rune is narrower than it is tall,
        # so the horizontal reach is a fraction of the width; the vertices sit
        # ~0.43 of the stem half-height above/below centre (Material proportion).
        cx = self._width // 2
        cy = margin + icon_h // 2
        half_h = icon_h // 2
        horiz = max(2, int(self._width * 0.32))
        vy = max(1, int(half_h * 0.43))

        top = (cx, cy - half_h)
        bottom = (cx, cy + half_h)
        upper_right = (cx + horiz, cy - vy)
        lower_right = (cx + horiz, cy + vy)
        upper_left = (cx - horiz, cy - vy)
        lower_left = (cx - horiz, cy + vy)

        draw.line([top, bottom], fill=0, width=line_width)
        draw.line([top, upper_right], fill=0, width=line_width)
        draw.line([bottom, lower_right], fill=0, width=line_width)
        draw.line([upper_right, lower_left], fill=0, width=line_width)
        draw.line([lower_right, upper_left], fill=0, width=line_width)

    def _draw_disabled_cross(self, draw: ImageDraw.Draw) -> None:
        """Draw a cross overlay to indicate Bluetooth is disabled.

        Uses 1px margin to match the icon margin.
        """
        margin = 1
        x1 = margin
        y1 = margin
        x2 = self._width - margin - 1
        y2 = self._height - margin - 1

        draw.line([(x1, y1), (x2, y2)], fill=0, width=1)
        draw.line([(x2, y1), (x1, y2)], fill=0, width=1)

    def render(self, sprite: Image.Image) -> None:
        """Render Bluetooth status icon onto sprite."""
        draw = ImageDraw.Draw(sprite)

        # Read state
        bt_state = self._state.bt_state

        # Sprite is pre-filled white

        if bt_state == BT_DISABLED:
            # Draw icon with cross overlay
            self._draw_bluetooth_icon(draw, connected=False)
            self._draw_disabled_cross(draw)
        elif bt_state == BT_CONNECTED:
            # Draw solid icon
            self._draw_bluetooth_icon(draw, connected=True)
        else:
            # Disconnected - draw outline icon
            self._draw_bluetooth_icon(draw, connected=False)
