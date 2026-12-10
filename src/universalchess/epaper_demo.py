#!/usr/bin/env python3
# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Demo cycling through the e-paper widgets, including the greyscale backgrounds.

Drives the panel directly, so stop the board service first, then run
``python -m universalchess.epaper_demo``. Ctrl+C or SIGTERM ends it.
"""

import logging
import random
import signal
import time
from collections.abc import Callable

from universalchess.app.display_boot import init_display
from universalchess.epaper import (
    BallWidget,
    CheckerboardWidget,
    ChessBoardWidget,
    GameAnalysisWidget,
    GameOverWidget,
    Manager,
    SplashScreen,
    TextWidget,
)
from universalchess.state.analysis import AnalysisState
from universalchess.state.chess_game import ChessGameState

log = logging.getLogger(__name__)

PANEL_WIDTH = 128
PANEL_HEIGHT = 296
STATUS_BAR_HEIGHT = 16
BALL_RADIUS = 8
BALL_SIZE = BALL_RADIUS * 2

DEMO_POSITIONS = (
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",  # Starting position
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",  # Italian Game
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/3P1N2/PPP2PPP/RNBQK2R b KQkq - 0 3",  # Ruy Lopez
    "rnbqkb1r/pppp1ppp/5n2/4p3/2PP4/8/PP2PPPP/RNBQKBNR w KQkq e6 0 3",  # Queen's Gambit
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",  # King's Pawn
    "rnbqkb1r/pppppppp/5n2/8/3PP3/8/PPP2PPP/RNBQKBNR b KQkq d3 0 2",  # French Defense
)

GREYSCALE_LABELS = (
    ("No background (0)", 0),
    ("Very light (1)", 1),
    ("Light (2)", 2),
    ("Medium (3)", 3),
    ("Heavy (4)", 4),
    ("Solid black (5)", 5),
)

WRAPPED_TEXT = (
    "This is a demonstration of the text wrapping feature in the TextWidget. "
    "When wrapText is enabled, the widget automatically wraps text to fit within "
    "its specified width and height. The text is broken into multiple lines "
    "based on word boundaries and the available space. This is useful for "
    "displaying longer descriptions, instructions, or other multi-line content "
    "on the e-paper display."
)


class PanelNotInitializedError(RuntimeError):
    """No controller drove the panel, so there is nothing to show the demo on."""

    def __init__(self) -> None:
        """Name the failure; the bring-up has already logged its cause."""
        super().__init__("The e-paper panel did not initialize; the log names the cause")


class EPaperDemo:
    """Shows each demo mode in turn on a panel manager, animating the first.

    The demo owns its game and analysis state rather than the application's
    singletons, so it can run beside nothing else and leaves no state behind.
    Time is passed in to ``start`` and ``step`` so the loop can be driven by a
    test as well as by the wall clock.
    """

    MODE_NAMES = (
        "All widgets",
        "Greyscale backgrounds",
        "Splash screen",
        "Game over",
        "Wrapped text",
    )
    MODE_SECONDS = 10.0
    POSITION_SECONDS = 5.0
    TICK_SECONDS = 0.1

    def __init__(self, display: Manager, rng: random.Random | None = None):
        self._display = display
        self._rng = rng if rng is not None else random.Random()  # noqa: S311  # nosec B311 - simulated display values
        self._builders: dict[str, Callable[[], None]] = dict(
            zip(
                self.MODE_NAMES,
                (
                    self._show_all_widgets,
                    self._show_greyscale_backgrounds,
                    self._show_splash_screen,
                    self._show_game_over,
                    self._show_wrapped_text,
                ),
                strict=True,
            )
        )
        self.running = False
        self._mode_index = 0
        self._mode_started = 0.0
        self._position_changed = 0.0
        self._position_index = 0
        self._game_state: ChessGameState | None = None
        self._analysis: AnalysisState | None = None
        self._ball: BallWidget | None = None
        self._ball_x = PANEL_WIDTH // 2
        self._ball_y = 150
        self._ball_vx = 2
        self._ball_vy = 2

    def start(self, now: float) -> None:
        """Show the first mode and start the loop's timers at ``now``."""
        self.running = True
        self._show_mode(0, now)

    def stop(self) -> None:
        """Ask the loop to end after the current step."""
        self.running = False

    def step(self, now: float) -> None:
        """Advance the demo to ``now``: change mode when it is due, else animate."""
        if now - self._mode_started >= self.MODE_SECONDS:
            self._show_mode((self._mode_index + 1) % len(self.MODE_NAMES), now)
            return
        if self._mode_index != 0:
            return
        self._move_ball()
        if now - self._position_changed >= self.POSITION_SECONDS:
            self._next_position()
            self._position_changed = now
        self._analysis.set_score(round(self._rng.uniform(-2.0, 2.0), 1))

    def _show_mode(self, index: int, now: float) -> None:
        name = self.MODE_NAMES[index]
        log.info("Demo mode: %s", name)
        self._mode_index = index
        self._mode_started = now
        self._position_changed = now
        self._ball = None
        self._builders[name]()

    def _show_all_widgets(self) -> None:
        self._display.clear_widgets()
        text_height = 16
        for bg_level in range(6):
            self._display.add_widget(
                TextWidget(
                    0,
                    STATUS_BAR_HEIGHT + 4 + bg_level * text_height,
                    PANEL_WIDTH,
                    text_height,
                    self._display.update,
                    text=f"Background {bg_level}",
                    background=bg_level,
                    font_size=12,
                )
            )

        self._game_state = ChessGameState()
        self._game_state.set_position(DEMO_POSITIONS[self._position_index])
        self._display.add_widget(
            ChessBoardWidget(0, 116, self._display.update, self._game_state, flip=False)
        )

        self._analysis = AnalysisState()
        self._analysis.set_score(0.5)
        self._display.add_widget(
            GameAnalysisWidget(
                0, 244, PANEL_WIDTH, 52, self._display.update, analysis_state=self._analysis
            )
        )
        self._display.add_widget(
            CheckerboardWidget(0, 264, PANEL_WIDTH, 32, self._display.update, square_size=4)
        )
        self._ball = BallWidget(
            self._ball_x, self._ball_y, self._display.update, radius=BALL_RADIUS
        )
        self._display.add_widget(self._ball)

    def _show_greyscale_backgrounds(self) -> None:
        self._display.clear_widgets()
        row_height = 40
        for row, (text, bg_level) in enumerate(GREYSCALE_LABELS):
            self._display.add_widget(
                TextWidget(
                    0,
                    STATUS_BAR_HEIGHT + 4 + row * row_height,
                    PANEL_WIDTH,
                    row_height,
                    self._display.update,
                    text=text,
                    background=bg_level,
                    font_size=18,
                )
            )

    def _show_splash_screen(self) -> None:
        self._display.clear_widgets(addStatusBar=False)
        self._display.add_widget(SplashScreen(self._display.update, message="DEMO"))

    def _show_game_over(self) -> None:
        self._display.clear_widgets()
        game_over = GameOverWidget(
            0,
            STATUS_BAR_HEIGHT,
            PANEL_WIDTH,
            PANEL_HEIGHT - STATUS_BAR_HEIGHT,
            self._display.update,
            game_state=ChessGameState(),
            led_off_callback=lambda: None,
        )
        game_over.set_result("1-0", "checkmate", move_count=24)
        game_over.show()
        self._display.add_widget(game_over)

    def _show_wrapped_text(self) -> None:
        self._display.clear_widgets()
        self._display.add_widget(
            TextWidget(
                5,
                STATUS_BAR_HEIGHT + 4,
                PANEL_WIDTH - 10,
                PANEL_HEIGHT - STATUS_BAR_HEIGHT - 20,
                self._display.update,
                text=WRAPPED_TEXT,
                background=2,
                font_size=14,
                wrapText=True,
            )
        )

    def _move_ball(self) -> None:
        """Move the ball one tick, bouncing it off the panel edges."""
        self._ball_x += self._ball_vx
        self._ball_y += self._ball_vy
        if not 0 < self._ball_x < PANEL_WIDTH - BALL_SIZE:
            self._ball_vx = -self._ball_vx
            self._ball_x = min(max(self._ball_x, 0), PANEL_WIDTH - BALL_SIZE)
        if not 0 < self._ball_y < PANEL_HEIGHT - BALL_SIZE:
            self._ball_vy = -self._ball_vy
            self._ball_y = min(max(self._ball_y, 0), PANEL_HEIGHT - BALL_SIZE)
        self._ball.set_position(self._ball_x, self._ball_y)

    def _next_position(self) -> None:
        self._position_index = (self._position_index + 1) % len(DEMO_POSITIONS)
        self._game_state.set_position(DEMO_POSITIONS[self._position_index])


def run(
    demo: EPaperDemo,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run ``demo`` until it is stopped, one step per tick."""
    demo.start(clock())
    while demo.running:
        sleep(EPaperDemo.TICK_SECONDS)
        demo.step(clock())


def main(
    bring_up: Callable[[], tuple[Manager, SplashScreen | None]] = init_display,
) -> None:
    """Bring the panel up as the board does, run the demo until Ctrl+C or SIGTERM, then shut down.

    ``bring_up`` is the boot's own panel selection, so the demo drives whichever
    controller or replacement panel the board uses. It returns a manager with
    no panel instead of raising, having logged why.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%H:%M:%S",
    )
    display, _splash = bring_up()
    try:
        if not display.initialized:
            raise PanelNotInitializedError
        demo = EPaperDemo(display)
        signal.signal(signal.SIGTERM, lambda _signum, _frame: demo.stop())
        try:
            run(demo)
        except KeyboardInterrupt:
            log.info("Interrupted")
    finally:
        display.shutdown()


if __name__ == "__main__":
    main()
