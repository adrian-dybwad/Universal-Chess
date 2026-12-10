# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Text display widget."""

from enum import Enum

from PIL import Image, ImageDraw, ImageFont

from universalchess.resources import get_font

from .framework.widget import Widget


class Justify(Enum):
    """Text justification options."""

    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"


class Overflow(Enum):
    """How text that is wider than the widget is brought onto the panel.

    CLIP: one line at the designed size; wider text is drawn at a negative x
        and loses glyphs. The historical default.
    WRAP: word-wrap at the designed size; lines that do not fit the height are
        dropped (same as wrapText=True).
    SHRINK: reduce the font until the text fits on one line (explicit newlines
        still break), down to min_font_size. Does not wrap.
    FIT: wrap when the wrapped lines fit the widget height; otherwise shrink
        like SHRINK. Last resort is WRAP at min_font_size (extra lines drop).
    """

    CLIP = "clip"
    WRAP = "wrap"
    SHRINK = "shrink"
    FIT = "fit"


# Characters a broken word may end a line after, so a version or package name
# breaks at a component boundary ("1:20240709-2~" / "bpo12+1+rpt3") when one
# falls in the second half of the line.
_WORD_BREAK_AFTER = frozenset("-~+/_.:,")


def _split_word(
    word: str, max_width: int, font: ImageFont.FreeTypeFont, draw: ImageDraw.ImageDraw
) -> list[str]:
    """Split ``word`` into pieces each at most ``max_width`` wide, in order, losing nothing.

    Each piece is the longest prefix of what remains that fits, cut back to just
    after the last :data:`_WORD_BREAK_AFTER` character when that leaves at least
    half the prefix. A piece is never empty, so a glyph wider than the whole
    line still advances (and is clipped) rather than looping.
    """
    pieces = []
    rest = word
    while draw.textlength(rest, font=font) > max_width:
        fit = next(
            (
                n
                for n in range(len(rest) - 1, 1, -1)
                if draw.textlength(rest[:n], font=font) <= max_width
            ),
            1,
        )
        breaks = [index + 1 for index in range(fit) if rest[index] in _WORD_BREAK_AFTER]
        cut = breaks[-1] if breaks and breaks[-1] * 2 >= fit else fit
        pieces.append(rest[:cut])
        rest = rest[cut:]
    pieces.append(rest)
    return pieces


class TextWidget(Widget):
    """Text display widget with configurable background dithering, text wrapping, justification, and bold.

    Fonts can be provided directly via the `font` parameter, or loaded via the
    module-level resource loader if set.

    Performance optimizations:
    - Pre-rendered text sprites: text is rendered once and cached until settings change
    - Dirty flag tracking: only re-renders when text or settings actually change
    - Blit-based draw_on(): cached sprite is copied directly without re-rasterizing
    """

    def __init__(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        update_callback,
        text: str = "",
        background: int = -1,
        font_size: int = 12,
        font: ImageFont.FreeTypeFont = None,
        wrapText: bool = False,
        justify: Justify = Justify.LEFT,
        transparent: bool = True,
        bold: bool = False,
        overflow: Overflow = Overflow.CLIP,
        min_font_size: int = 8,
    ):
        """Initialize text widget.

        Args:
            x: X position
            y: Y position
            width: Widget width
            height: Widget height
            update_callback: Callback to trigger display updates. Must not be None.
            text: Text to display
            background: Background dithering level (-1 to 5)
                -1 = transparent (default, inherits parent background)
                0 = no background (white)
                1 = very light dither (~17% black)
                2 = light dither (~33% black)
                3 = medium dither (~50% black, checkerboard)
                4 = heavy dither (~67% black)
                5 = solid black
            font_size: Font size in points (used if font not provided)
            font: Optional PIL ImageFont object. If provided, font_size is ignored
                and Overflow.SHRINK/FIT cannot load smaller sizes (wrap only).
            wrapText: If True, wrap text to fit within widget width and height.
                Equivalent to overflow=WRAP when overflow is left at CLIP.
            justify: Text justification (Justify.LEFT, Justify.CENTER, or Justify.RIGHT)
            transparent: If True (default), background is transparent and text appears
                        over parent widget's pixels. Overrides background=-1.
            bold: If True, simulate bold by drawing text twice with 1px horizontal offset
            overflow: CLIP (default), WRAP, SHRINK, or FIT. See Overflow.
            min_font_size: Floor for SHRINK/FIT, in points (default 8).

        """
        super().__init__(x, y, width, height, update_callback)
        self._text = text
        self.transparent = transparent
        # If transparent is True, force background to -1
        if transparent:
            self.background = -1
        else:
            self.background = max(-1, min(5, background))
        self.font_size = font_size
        self.min_font_size = max(1, min(min_font_size, font_size))
        self.wrapText = wrapText
        # wrapText=True is the historical WRAP switch; an explicit overflow other
        # than CLIP wins so FIT/SHRINK callers can still pass wrapText.
        self.overflow = Overflow.WRAP if wrapText and overflow is Overflow.CLIP else overflow
        self.justify = justify
        self.bold = bold
        self._custom_font = font
        self._font = font if font is not None else self._load_font()
        self._original_font = self._font
        self._layout = None  # (font_size, wrap, font) resolved by overflow
        self._mask = None  # Cached mask image

        # Pre-rendered text sprite cache
        # Key: (text_color,) - we cache one sprite per text color used
        # This allows efficient draw_on() calls that just blit the cached image
        self._sprite_cache = {}  # {text_color: Image}
        self._sprite_cache_key = None  # Hash of settings that affect sprite rendering

    def _load_font(self):
        """Resolve the widget font via the app-wide ResourceLoader.

        Delegates to resources.get_font, which shares one loader and font cache
        across all widgets and falls back to PIL's default font when no loader
        has been registered.
        """
        return get_font(self.font_size)

    def _get_sprite_cache_key(self) -> tuple:
        """Get a hashable key representing all settings that affect sprite rendering.

        If this key changes, all cached sprites must be invalidated.
        """
        return (
            self.text,
            self.width,
            self.height,
            self.font_size,
            self.wrapText,
            self.justify,
            self.bold,
            self.overflow,
            self.min_font_size,
            self.fitted_font_size,
        )

    @property
    def text(self) -> str:
        """The string drawn by this widget."""
        return self._text

    @text.setter
    def text(self, text: str) -> None:
        """Replace the string and drop everything fitted or rendered from the old one.

        Does not request a display update, so an owner that draws this widget
        inside its own render can change several children and refresh once.
        ``set_text`` is the variant that also requests the update.
        """
        if self._text == text:
            return
        self._text = text
        self._invalidate_caches()

    def _invalidate_caches(self) -> None:
        """Invalidate all cached data (sprites, masks, rendered images)."""
        self.invalidate_cache()  # Invalidate base class sprite cache
        self._mask = None
        self._sprite_cache.clear()
        self._sprite_cache_key = None
        self._layout = None
        self._font = self._original_font

    def set_text(self, text: str) -> None:
        """Set the text to display and request a display update if it changed."""
        if self.text != text:
            self.text = text
            self.request_update(full=False)

    def set_wrap_text(self, wrapText: bool) -> None:
        """Enable or disable text wrapping."""
        if self.wrapText != wrapText:
            self.wrapText = wrapText
            self._invalidate_caches()
            self.request_update(full=False)

    def set_background(self, background: int) -> None:
        """Set background dithering level (-1 to 5).

        Args:
            background: -1 for transparent, 0-5 for dithered backgrounds

        """
        background = max(-1, min(5, background))
        if self.background != background:
            self.background = background
            self.transparent = background == -1
            self._invalidate_caches()
            self.request_update(full=False)

    def set_transparent(self, transparent: bool) -> None:
        """Set whether the background is transparent.

        Args:
            transparent: If True, background is transparent (inherits parent)

        """
        if self.transparent != transparent:
            self.transparent = transparent
            if transparent:
                self.background = -1
            elif self.background == -1:
                self.background = 0  # Default to white if was transparent
            self._invalidate_caches()
            self.request_update(full=False)

    def set_justify(self, justify: Justify) -> None:
        """Set text justification."""
        if self.justify != justify:
            self.justify = justify
            self._invalidate_caches()
            self.request_update(full=False)

    def set_bold(self, bold: bool) -> None:
        """Set whether text is rendered bold.

        Bold is simulated by drawing text twice with 1px horizontal offset.

        Args:
            bold: If True, render text in bold

        """
        if self.bold != bold:
            self.bold = bold
            self._invalidate_caches()
            self.request_update(full=False)

    def _text_len(self, text: str, font) -> int:
        """Pixel width of ``text`` in ``font``, using the same measure as wrap."""
        probe = ImageDraw.Draw(Image.new("1", (1, 1), 255))
        try:
            return int(probe.textlength(text, font=font))
        except (AttributeError, ValueError):
            bbox = probe.textbbox((0, 0), text, font=font)
            return bbox[2] - bbox[0]

    def _font_for_size(self, size: int):
        """Font at ``size``, or the custom font when size cannot be reloaded."""
        if self._custom_font is not None:
            return self._custom_font
        return get_font(size)

    def _lines_fit(self, font, size: int, word_wrap: bool) -> bool:
        """True when every line is within width and the block is within height."""
        if not self.text:
            return True
        if word_wrap:
            lines = self._wrap_text(self.text, self.width, font)
        else:
            lines = self.text.split("\n")
        if any(self._text_len(line, font) > self.width for line in lines if line):
            return False
        line_height = size + 2
        n_lines = max(1, len(lines))
        return n_lines * line_height <= self.height

    def _compute_layout(self):
        """Resolve (font_size, wrap, font) for the current overflow mode."""
        designed = self.font_size
        designed_font = self._original_font

        if self.overflow is Overflow.CLIP:
            return designed, False, designed_font
        if self.overflow is Overflow.WRAP:
            return designed, True, designed_font

        allow_wrap = self.overflow is Overflow.FIT
        if self._custom_font is not None:
            sizes = (designed,)
        else:
            sizes = range(designed, self.min_font_size - 1, -1)

        for size in sizes:
            font = self._font_for_size(size)
            # Prefer a single line at this size (keeps headlines on one row
            # when shrinking is enough). Fall back to wrap when FIT allows it.
            if self._lines_fit(font, size, word_wrap=False):
                return size, False, font
            if allow_wrap and self._lines_fit(font, size, word_wrap=True):
                return size, True, font

        # Last resort: wrap at the floor so as much as possible is shown.
        floor = self.min_font_size if self._custom_font is None else designed
        return floor, True, self._font_for_size(floor)

    def _ensure_fitted(self) -> None:
        """Resolve overflow into the font/wrap used for measuring and drawing."""
        if self._layout is not None:
            return
        size, wrap, font = self._compute_layout()
        self._layout = (size, wrap, font)
        self._font = font

    @property
    def fitted_font_size(self) -> int:
        """Font size actually used after overflow fitting."""
        self._ensure_fitted()
        return self._layout[0]

    @property
    def fitted_wrap(self) -> bool:
        """Whether drawing word-wraps after overflow fitting."""
        self._ensure_fitted()
        return self._layout[1]

    def used_height(self) -> int:
        """Pixel height of the lines that will actually be drawn."""
        self._ensure_fitted()
        if not self.text:
            return 0
        size, wrap, font = self._layout
        line_height = size + 2
        if not wrap:
            n_lines = max(1, self.text.count("\n") + 1)
        else:
            n_lines = max(1, len(self._wrap_text(self.text, self.width, font)))
        max_lines = max(1, self.height // line_height)
        return min(self.height, min(n_lines, max_lines) * line_height)

    def _draw_text(self, draw: ImageDraw.Draw, x: int, y: int, text: str, fill: int) -> None:
        """Draw text with optional bold effect.

        Simulates bold by drawing text twice with 1px horizontal offset.

        Args:
            draw: ImageDraw object
            x: X position
            y: Y position
            text: Text to draw
            fill: Color value (0 or 255)

        """
        draw.text((x, y), text, font=self._font, fill=fill)
        if self.bold:
            draw.text((x + 1, y), text, font=self._font, fill=fill)

    def _get_text_width(self, text: str, draw: ImageDraw.Draw) -> int:
        """Get the width of text in pixels.

        Args:
            text: Text to measure
            draw: ImageDraw object for measuring

        Returns:
            Width in pixels

        """
        try:
            bbox = draw.textbbox((0, 0), text, font=self._font)
            return bbox[2] - bbox[0]
        except (AttributeError, ValueError):
            # AttributeError: older PIL versions without textbbox
            # ValueError: textbbox called with non-TrueType font (e.g., default bitmap font)
            return int(draw.textlength(text, font=self._font))

    def _get_left_bearing(self, text: str, draw: ImageDraw.Draw) -> int:
        """Left side bearing of the text in pixels (may be negative).

        A negative value means the first glyph's leftmost ink column sits left of
        the pen origin (x=0). The clock's wide labels/names (W, S, ...) have a -1
        bearing in the bundled Font.ttc.

        Args:
            text: Text to measure.
            draw: ImageDraw object for measuring.

        Returns:
            The x offset of the leftmost ink column relative to the origin, or 0
            when the font (e.g. PIL's default bitmap font) doesn't support
            ``textbbox``.

        """
        try:
            return draw.textbbox((0, 0), text, font=self._font)[0]
        except (AttributeError, ValueError):
            # AttributeError: older PIL without textbbox.
            # ValueError: textbbox on a non-TrueType (bitmap) font.
            return 0

    def _get_x_position(self, text: str, draw: ImageDraw.Draw) -> int:
        """Calculate x position based on justification.

        Args:
            text: Text to position
            draw: ImageDraw object for measuring

        Returns:
            X position in pixels

        """
        if self.justify == Justify.LEFT:
            # Shift right by any negative left side bearing so the first glyph's
            # leftmost ink column is not clipped by the sprite's x=0 edge. Glyphs
            # with a non-negative bearing keep their flush-left x=0 origin, so
            # existing layouts are unchanged. Without this, wide left-justified
            # glyphs (e.g. the clock's "White"/"Stockfish" labels) lost their
            # first column, showing as "/Vhite" / a shaved "S".
            return max(0, -self._get_left_bearing(text, draw))

        text_width = self._get_text_width(text, draw)

        if self.justify == Justify.CENTER:
            return (self.width - text_width) // 2
        if self.justify == Justify.RIGHT:
            return self.width - text_width

        return 0

    def get_mask(self):
        """Get mask for transparent compositing.

        For transparent TextWidgets, returns a mask where text pixels are
        white (opaque) and background pixels are black (transparent).
        This allows the parent widget's background to show through.

        Returns:
            Image mask if transparent, None otherwise

        """
        if not self.transparent:
            return None

        # Create mask where text is white (opaque) and background is black (transparent)
        # We render the text to determine which pixels should be opaque
        if self._mask is None:
            self._mask = self._create_text_mask()
        return self._mask

    def _create_text_mask(self) -> Image.Image:
        """Create a mask image for transparent text compositing.

        Respects bold setting for consistent mask generation.

        Returns:
            1-bit image where white=opaque (text), black=transparent (background)

        """
        # Start with all black (transparent)
        mask = Image.new("1", (self.width, self.height), 0)
        draw = ImageDraw.Draw(mask)
        self._paint_text(draw, 255)
        return mask

    def _paint_text(self, draw: ImageDraw.Draw, fill: int) -> None:
        """Draw the overflow-fitted text onto ``draw``.

        Every layout paints one line at a time. A single ``draw.text()`` of a
        string that still contains ``\\n`` left-aligns later lines to the same
        x (PIL's default ``align``), so centered splash copy with explicit
        breaks ("Loading\\nChallenge...") sat the short line under the left
        edge of the long one. Word-wrap already split; explicit newlines in
        CLIP/FIT/SHRINK must use the same per-line origin.
        """
        self._ensure_fitted()
        size, wrap, _font = self._layout
        if wrap:
            lines = self._wrap_text(self.text, self.width)
        else:
            lines = self.text.split("\n") if self.text else []
        line_height = size + 2
        max_lines = max(1, self.height // line_height)
        for idx, line in enumerate(lines[:max_lines]):
            y_pos = idx * line_height
            if y_pos + line_height > self.height:
                break
            x_pos = self._get_x_position(line, draw)
            self._draw_text(draw, x_pos, y_pos - 1, line, fill)

    def wrap_lines(self, text: str | None = None, *, break_long_words: bool = False) -> list:
        """Return `text` wrapped to this widget's width using its font.

        Public entry point for callers (e.g. a paginating parent widget) that
        need the exact line breaks this widget will render. Defaults to the
        widget's current text. When ``text`` is omitted, the lines match the
        overflow-fitted layout (one line after a shrink, wrapped after FIT).

        Args:
            text: Text to wrap; uses self.text when None.
            break_long_words: Break a word wider than the widget across lines
                (see :meth:`_wrap_text`) instead of leaving it to be clipped.
                For a caller that draws the returned lines itself; the widget's
                own drawing never breaks words.

        Returns:
            List of wrapped lines (respecting explicit newlines).

        """
        if text is None:
            self._ensure_fitted()
            if not self.fitted_wrap:
                return self.text.split("\n") if self.text else []
            return self._wrap_text(self.text, self.width, break_long_words=break_long_words)
        return self._wrap_text(text, self.width, break_long_words=break_long_words)

    def _wrap_text(
        self, text: str, max_width: int, font=None, *, break_long_words: bool = False
    ) -> list:
        """Wrap text to fit within max_width using the widget's font.

        Respects explicit newlines in the text - each newline starts a new line.
        Then wraps long lines to fit within max_width.

        A word wider than max_width is left whole on its own line unless
        ``break_long_words`` is set. Leaving it whole is what lets
        Overflow.FIT see that a wrap does not fit and shrink the font instead,
        so a headline is never broken mid-word; breaking it is for values with
        no spaces (package versions, file names) that must show in full.

        Args:
            text: Text to wrap (may contain \\n for explicit line breaks)
            max_width: Maximum width in pixels
            font: Font to measure with; defaults to the widget's current font.
            break_long_words: Split a word wider than max_width across lines.

        Returns:
            List of wrapped text lines

        """
        if not text:
            return []

        measure_font = font if font is not None else self._font
        temp_image = Image.new("1", (1, 1), 255)
        temp_draw = ImageDraw.Draw(temp_image)

        lines = []

        # First split by explicit newlines
        paragraphs = text.split("\n")

        for paragraph in paragraphs:
            # Handle empty paragraphs (consecutive newlines)
            if not paragraph.strip():
                lines.append("")
                continue

            # Wrap this paragraph
            words = paragraph.split()
            if not words:
                lines.append("")
                continue

            current = ""
            for word in words:
                candidate = f"{current} {word}" if current else word
                if temp_draw.textlength(candidate, font=measure_font) <= max_width:
                    current = candidate
                    continue
                if current:
                    lines.append(current)
                current = word
                if break_long_words:
                    *whole_lines, current = _split_word(word, max_width, measure_font, temp_draw)
                    lines.extend(whole_lines)

            lines.append(current)

        return lines

    def _render_text_sprite(self, text_color: int) -> Image.Image:
        """Render text to a sprite image (no background, just text pixels).

        Creates a white image and draws text in the specified color.
        The resulting image can be blitted onto target images.

        Args:
            text_color: Text color (0=black, 255=white)

        Returns:
            Pre-rendered text sprite image

        """
        # Create white background image
        sprite = Image.new("1", (self.width, self.height), 255)
        draw = ImageDraw.Draw(sprite)
        self._paint_text(draw, text_color)
        return sprite

    def _get_sprite(self, text_color: int) -> Image.Image:
        """Get cached text sprite, rendering if necessary.

        Sprites are cached per text_color and invalidated when any rendering
        setting changes (text, font, justification, etc.).

        Args:
            text_color: Text color (0=black, 255=white)

        Returns:
            Cached or newly rendered text sprite

        """
        # Check if cache is still valid
        current_key = self._get_sprite_cache_key()
        if self._sprite_cache_key != current_key:
            # Settings changed, invalidate all cached sprites
            self._sprite_cache.clear()
            self._sprite_cache_key = current_key

        # Check if we have a cached sprite for this color
        if text_color not in self._sprite_cache:
            self._sprite_cache[text_color] = self._render_text_sprite(text_color)

        return self._sprite_cache[text_color]

    def draw_on(self, target: Image.Image, x: int, y: int, text_color: int | None = None) -> None:
        """Draw text onto a target image using cached sprites.

        Uses pre-rendered text sprites for efficiency. The sprite is rendered
        once and cached until text or settings change. Subsequent calls just
        blit the cached image.

        Note: This method does NOT draw any background - it only draws the text.
        The caller is responsible for any background rendering.

        Args:
            target: Target image to draw onto
            x: X offset on target image
            y: Y offset on target image
            text_color: Text color (0=black, 255=white). If None, auto-determines
                       based on background setting.

        """
        # Determine text color if not specified
        if text_color is None:
            text_fill = 0 if self.background < 3 else 255
        else:
            text_fill = text_color

        # Get cached sprite (rendered on demand)
        sprite = self._get_sprite(text_fill)

        # Create mask for transparent blitting (text pixels only)
        # For black text on white: mask where sprite is black (text) = white (opaque)
        # For white text on white: we need the inverse
        if text_fill == 0:
            # Black text: mask where pixels are black (0)
            mask = Image.eval(sprite, lambda p: 255 if p == 0 else 0)
        else:
            # White text: mask where pixels are white (255) - but sprite bg is also white
            # We need to use the text mask instead
            mask = self._get_sprite_mask()

        # Blit sprite onto target with mask
        target.paste(sprite, (x, y), mask)

    def _get_sprite_mask(self) -> Image.Image:
        """Get mask for white text sprites.

        For white text, we can't distinguish text from background by color.
        We use the cached mask instead.

        Returns:
            Mask image where text pixels are white (opaque)

        """
        if self._mask is None:
            self._mask = self._create_text_mask()
        return self._mask
