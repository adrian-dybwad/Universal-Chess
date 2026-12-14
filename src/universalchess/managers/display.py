# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Display manager for game-related UI widgets.

This module provides a centralized manager for all game display widgets,
handling widget lifecycle, menu presentation, and display state management.
It separates UI concerns from game logic (GameManager) and protocol handling (ProtocolManager).

Note: This is distinct from the lower-level epaper Manager class which handles
framebuffer rendering. This DisplayManager orchestrates game-specific widgets.

Responsibilities:
- Create and manage ChessBoardWidget, GameAnalysisWidget, MoveListWidget
- Handle promotion menu display and selection
- Handle back button menu (resign/draw/cancel)
- Restore display after menu interactions
- React to game events (new game, moves, etc.)
"""

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import chess
import chess.engine

from universalchess.board import board
from universalchess.board.logging import log
from universalchess.epaper import chess_board as chess_board_module
from universalchess.epaper.alert_widget import AlertWidget
from universalchess.epaper.chess_board import ChessBoardWidget
from universalchess.epaper.chess_clock import ChessClockWidget
from universalchess.epaper.coach_text import CoachTextWidget
from universalchess.epaper.framework.render_wait import wait_for_render
from universalchess.epaper.game_analysis import GameAnalysisWidget
from universalchess.epaper.game_over import GameOverWidget
from universalchess.epaper.hint_list import HintListPage, HintListRow, HintListWidget
from universalchess.epaper.icon_menu import IconMenuEntry, IconMenuWidget
from universalchess.epaper.move_list import MoveListWidget
from universalchess.epaper.setup_status import SetupStatusWidget
from universalchess.epaper.splash_screen import SplashScreen
from universalchess.epaper.text_scale import DEFAULT_TEXT_SIZE, read_text_size
from universalchess.i18n import t
from universalchess.managers.game_layout import (
    clock_widget_visible,
    compute_clock_analysis_layout,
)
from universalchess.managers.hint_lines import (
    HINT_LINES_ANALYSIS_SECONDS,
    HINT_MULTIPV_MIN,
    HintLines,
    format_hint_score,
)
from universalchess.managers.pause_warning import CANCEL_INDEX, pause_warning_entries
from universalchess.menus.client_connected_confirm import (
    build_client_connected_confirm_entries,
    cancel_index,
)
from universalchess.services import get_chess_clock_service
from universalchess.services.engine_registry import EngineHandle, get_engine_registry
from universalchess.state import get_chess_clock as get_clock_state
from universalchess.state import get_chess_game
from universalchess.state.diagram_orientation import get_diagram_orientation
from universalchess.state.time_control import TimeControl
from universalchess.utils.chess_notation import format_move

if TYPE_CHECKING:
    from PIL import Image

# Promotion menu rows: the piece letter the menu returns, and its label key.
_PROMOTION_CHOICES = (
    ("q", "piece.queen"),
    ("r", "piece.rook"),
    ("b", "piece.bishop"),
    ("n", "piece.knight"),
)

# The in-game menus' New Game hands the screen on: the pause warning follows,
# and confirming it rebuilds the game.
_NEW_GAME_REPLACES_SCREEN = frozenset({"new_game"})

# Starting position FEN
STARTING_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def _teardown_step(description: str, step: Callable[[], object]) -> None:
    """Run one step of the game display's teardown.

    Teardown boundary: a step that fails is logged with its traceback, and the
    steps after it still run, so one widget's defect does not leave the clock
    running or the engine held. Each step is logged before it runs, so the
    last line before a hang at shutdown names the step that hung.
    """
    log.info("[DisplayManager] Teardown: %s", description)
    try:
        step()
    except Exception:
        log.exception("[DisplayManager] Error %s", description)


def _stop_analysis_service() -> None:
    from universalchess.services.analysis import get_analysis_service

    get_analysis_service().stop()


def _run_on_daemon_thread(work: Callable[[], None]) -> None:
    """Run ``work`` on its own daemon thread so a key press never waits on it."""
    threading.Thread(target=work, name="hint-lines", daemon=True).start()


class DisplayManager:
    """Manager for game display widgets.

    Manages the lifecycle of game-related widgets and handles UI interactions
    like menus. Provides a clean interface for game logic to update the display
    without knowing about widget implementation details.

    Note: This is distinct from the lower-level epaper Manager class. This
    DisplayManager orchestrates game-specific widgets at a higher level.

    Layout (below status bar at y=16):
    - Chess board: y=16, height=128 (16 pixels per square * 8)
    - Clock widget: y=144, height=72 (turn indicator / time - prominent display)
    - Analysis widget: y=216, height=80 (eval bar and history graph)

    Attributes:
        chess_board_widget: The chess board display widget
        clock_widget: The chess clock / turn indicator widget
        analysis_widget: The game analysis/evaluation widget
        move_list_widget: The paged move-history scoresheet
        analysis_engine: UCI engine for position analysis

    """

    # Header labels for the shared board-area coach panel, distinguishing a
    # move-review comment from an on-demand hint tip so the reader knows which is
    # which when a tip is shown on top of a review.
    _REVIEW_HEADER = "Coach"
    _TIP_HEADER = "Coach's Tip"
    # How long the "Draw declined" splash stays up before the board is rebuilt
    # and play resumes.
    _DRAW_DECLINED_MESSAGE_SECONDS = 1.5
    # The ? hint's moves for UP/DOWN, replaced on every hint (see show_hint_lines).
    _hint_lines: HintLines | None = None
    # True while a hint's coach statement occupies the board-area coach panel.
    # Kept separate from analysis-review's use of the same panel so a played move
    # or ? toggle clears only the hint's panel and gives the board area back to the
    # hint's list, the review comment it interrupted, or the board.
    _hint_coach_active = False
    # The last move-review statement pushed to the panel. Saved so that a hint tip
    # shown on top of an active review can restore the review comment when the tip
    # is dismissed, rather than only the board.
    _review_coach_text = ""
    # Whether TICK can open a coach tip for the listed hint, named in the list's footer.
    _hint_tip_available = False
    # The (fen, move) a TICK-opened coach tip describes, or None when no such tip is
    # open; a tip landing for any other move is dropped (see show_hint_tip).
    _hint_tip_for: tuple[str, chess.Move] | None = None
    # Board-area list of the hint's moves; built with the other game widgets.
    hint_list_widget: HintListWidget | None = None
    # Runs the hint's MultiPV search off the key thread.
    _run_in_background = staticmethod(_run_on_daemon_thread)

    def __init__(
        self,
        flip_board: bool = False,
        show_analysis: bool = True,
        analysis_engine_path: str | None = None,
        initial_fen: str | None = None,
        time_control: int = 0,
        show_board: bool = True,
        show_clock: bool = True,
        show_graph: bool = True,
        analysis_mode: bool = True,
        led_from_to_hint_callback: Callable[[int, int, int], None] | None = None,
        led_off_callback: Callable[[], None] | None = None,
        time_control_spec: TimeControl = None,
        engine_move_clock_delay_seconds: int = 1,
        defer_widgets: bool = False,
        face_far_end: bool = False,
    ):
        """Initialize the display controller.

        Args:
            flip_board: If True, display board from black's perspective
            face_far_end: If True, rotate the whole framebuffer 180 so menus
                face a solo human sitting at player 2. Independent of
                ``flip_board``: Black on player 1 remaps squares without
                turning the panel.
            show_analysis: If True, show analysis widget (default visible)
            analysis_engine_path: Path to UCI engine for analysis (e.g., ct800)
            initial_fen: FEN string for initial position. If None, uses starting position.
            time_control: Time per player in minutes (0 = disabled/untimed, shows turn only)
            show_board: If True, show the chess board widget
            show_clock: If True, show the untimed turn-indicator widget.
                Timed games always show the clock so remaining time is visible.
            show_graph: If True, show the history graph in analysis widget
            analysis_mode: If True, create the analysis engine and eval widget
                (may be hidden by show_analysis). The move-list widget is always
                created.
            led_from_to_hint_callback: LED callback (from_sq, to_sq, repeat) for hint-style
                                       LEDs (slow speed, dim intensity). Used for check/queen alerts.
            led_off_callback: LED callback () to turn off all LEDs. Used for pause.
            defer_widgets: If True, skip the first ``_init_widgets`` paint.
                ``_init_widgets`` clears the panel, so constructing this manager
                during a Lichess seek would wipe the "Waiting for game" splash
                before the e-paper showed it. The caller shows that splash first
                and calls :meth:`show_game_widgets` when the stream connects.

        Note: Player names are read from PlayersState by the clock widget.
              Hand-brain hints are set per-player via set_brain_hint().

        """
        self._led_from_to_hint = led_from_to_hint_callback
        self._led_off = led_off_callback

        self.set_orientation(board_from_black=flip_board, face_far_end=face_far_end)
        self._show_analysis = show_analysis
        self._analysis_mode = analysis_mode  # Whether to create analysis engine/widget at all
        self._time_control = time_control  # Minutes per player (0 = disabled)
        # Full time-control spec (increment / delay / stages / asymmetric). When
        # not provided by the caller, fall back to a symmetric sudden-death
        # control derived from the legacy minutes so existing callers/tests keep
        # working unchanged.
        self._time_control_spec = (
            time_control_spec
            if time_control_spec is not None
            else TimeControl.sudden_death_minutes(time_control)
        )

        # Game state - authoritative source for position
        # Set initial position if provided, otherwise use game state's current position
        self._game_state = get_chess_game()
        if initial_fen and initial_fen != STARTING_FEN:
            self._game_state.set_position(initial_fen)
        self._show_board = show_board
        self._show_clock = show_clock
        self._show_graph = show_graph
        self._observe_hint_position()
        # Move-history notation for the move-list widget;
        # refreshed from settings in _reload_display_settings before each rebuild.
        self._notation = "figurine"
        # Display text size (small/medium/large) scaling the coach panel and
        # move-list fonts; refreshed in _reload_display_settings before each
        # rebuild so a menu change takes effect on the next widget rebuild.
        self._text_size = DEFAULT_TEXT_SIZE

        # Widgets
        self.chess_board_widget = None
        self.clock_widget = None
        self.analysis_widget = None
        self.move_list_widget = None
        self.coach_text_widget = None
        self._analysis_engine_handle = None  # EngineHandle from registry
        # A ``?`` press awaiting the analysis of a specific position, as
        # (fen, callback). Only the most recent request is held; see request_hint.
        self._pending_hint = None
        # Guards _hint_lines, because the hint's MultiPV search lands on a
        # background thread.
        self._hint_lines_lock = threading.Lock()
        self.alert_widget = None
        self.game_over_widget = None
        # Invoked with the selected ply (or None) so the coach coordinator can
        # lazily fetch/show a statement; set via set_coach_selection_callback.
        self._coach_selection_callback = None
        self.setup_status_widget = None
        # Settings snapshot the current widget layout was built from, set at the
        # end of a successful _init_widgets. None until the first build; used by
        # layout_needs_rebuild to detect a layout-affecting settings change.
        self._layout_signature = None

        # Suspend/resume state. The game can be suspended back to the full menu
        # (clock paused, LEDs off) while its managers stay alive; resume() then
        # rebuilds the board and restores LEDs via this callback.
        self._on_resume_callback = None

        # Menu state
        self._menu_active = False
        self._current_menu = None
        self._menu_result_callback = None
        # Optional resolver consulted when the human selects "Draw" in the back
        # menu. Injected by the app layer (it needs the players/board); returns
        # True if the opponent accepts (end the game) or False if it declines
        # (resume play). When unset, a draw is accepted, preserving the
        # human-vs-human "agree to draw" behaviour.
        self._draw_offer_resolver = None
        # True while this manager paused a running clock to show a game-overlay
        # menu (resign/draw). Gates the resume-on-cancel so a clock that was
        # already paused/stopped (or never started) is not spuriously started.
        self._clock_paused_for_menu = False

        # Key callback for routing during menu
        self._original_key_callback = None
        self._key_callback = None

        # Store engine path for async initialization
        self._analysis_engine_path = analysis_engine_path
        self._engine_init_thread = None

        # Get ChessClock singleton for this game
        # The clock persists across widget creation/destruction
        self._clock = get_chess_clock_service()
        self._clock.configure(self._time_control_spec)
        # Grace delay for the engine-move clock hand-off (engine "presses its
        # clock" when it shows a move). Set on the persistent clock service so it
        # survives reset() and applies for the whole game.
        self._clock.set_engine_move_delay_seconds(engine_move_clock_delay_seconds)

        # Initialize widgets first (fast, non-blocking) unless the caller is
        # holding a waiting splash on the panel (Lichess seek).
        if not defer_widgets:
            self._init_widgets()

        # Initialize analysis engine asynchronously (slow, done in background)
        if analysis_engine_path:
            self._init_analysis_engine_async(analysis_engine_path)

    def show_game_widgets(self) -> None:
        """Paint the game board/clock/analysis, replacing whatever is on the panel.

        Used after construction with ``defer_widgets=True`` so a waiting splash
        can occupy the panel until a Lichess game stream connects. Safe to call
        later to rebuild the same layout.
        """
        self._init_widgets()

    def set_orientation(self, *, board_from_black: bool, face_far_end: bool) -> None:
        """Set diagram perspective and whether the panel faces player 2.

        Square remapping (Black at the bottom of the diagram) is not enough
        when the seated player is at the far end: abort, takeback, and
        next-game menus paint through the panel snapshot, so the whole
        framebuffer rotates 180 as well. Must be set before
        :meth:`show_game_widgets` so the first board paint matches. Does not
        rebuild chess widgets by itself. The diagram side is published so the
        web board is drawn from the same side.
        """
        self._flip_board = bool(board_from_black)
        self._face_far_end = bool(face_far_end)
        self._sync_panel_content_rotation()
        get_diagram_orientation().set_board_from_black(self._flip_board)

    def reorient(self, *, board_from_black: bool, face_far_end: bool) -> None:
        """Turn a game already on screen to another seat.

        The board and clock widgets take their side when built, so a change
        rebuilds them after :meth:`set_orientation`. An unchanged orientation
        does nothing: the rebuild clears the panel with a full refresh.
        """
        if (bool(board_from_black), bool(face_far_end)) == (self._flip_board, self._face_far_end):
            return
        self.set_orientation(board_from_black=board_from_black, face_far_end=face_far_end)
        self.show_game_widgets()

    def _sync_panel_content_rotation(self) -> None:
        """Point the panel at the seated player, or restore the menu orientation.

        The epaper Manager is longer-lived than this game DisplayManager. Leaving
        content rotation at 180 after the game would draw the main menu upside
        down.
        """
        panel = getattr(board, "display_manager", None)
        if panel is None or not hasattr(panel, "set_content_rotation"):
            return
        panel.set_content_rotation(180 if self._face_far_end else 0)

    def _init_analysis_engine_async(self, engine_path: str):
        """Initialize the UCI analysis engine asynchronously via registry.

        Acquires the engine from the registry, which may reuse an existing
        instance if another consumer (player engine) is using the same binary.

        Args:
            engine_path: Path to the UCI engine executable

        """

        def _on_engine_ready(handle: EngineHandle):
            log.info(f"[DisplayManager] Analysis engine ready: {handle.path}")

            # Store handle for hints
            self._analysis_engine_handle = handle

            # Set engine handle on AnalysisService
            from universalchess.services.analysis import get_analysis_service

            analysis_service = get_analysis_service()
            analysis_service.set_engine_handle(handle)
            analysis_service.start()

        def _on_engine_error(e: Exception):
            log.warning(f"[DisplayManager] Could not initialize analysis engine: {e}")
            self._analysis_engine_handle = None

        log.info(f"[DisplayManager] Starting analysis engine initialization: {engine_path}")
        get_engine_registry().acquire_async(
            engine_path, on_ready=_on_engine_ready, on_error=_on_engine_error
        )

    def _reload_display_settings(self):
        """Reload display settings from config file.

        Called when display menu changes settings during a game.
        """
        from universalchess.board.settings import Settings

        def load_bool(key: str, default: bool) -> bool:
            val = Settings.read("game", key, "true" if default else "false")
            return val.lower() == "true"

        self._show_board = load_bool("show_board", True)
        self._show_clock = load_bool("show_clock", True)
        self._show_analysis = load_bool("show_analysis", True)
        self._show_graph = load_bool("show_graph", True)
        self._notation = Settings.read("game", "notation", "figurine")
        self._text_size = read_text_size()

        # Re-apply the selected chess sprite sheet so the board widget rebuilt by
        # _init_widgets() reflects a sprite change made in the display menu (hot
        # reload). The board widget reads the module-level sprites at construction.
        self._reload_chess_sprites()

        log.info(
            f"[DisplayManager] Reloaded display settings: board={self._show_board}, "
            f"clock={self._show_clock}, analysis={self._show_analysis}, "
            f"graph={self._show_graph}"
        )

    def _reload_chess_sprites(self):
        """Load the sprite sheet selected in settings and set it module-wide.

        No-op if the resource loader is unavailable or no sheet can be loaded
        (the previously set sprites remain in effect).
        """
        sprites = self._selected_chess_sprites()
        if sprites is not None:
            chess_board_module.set_chess_sprites(sprites)

    def _selected_chess_sprites(self) -> "Image.Image | None":
        """Return the sprite sheet selected in settings, else the default sheet, else None.

        The board and the promotion menu both draw from this, so the pieces
        offered for promotion match the pieces on the board.
        """
        from universalchess import resources as resources_module
        from universalchess.board.settings import Settings

        loader = resources_module.get_resource_loader()
        if loader is None:
            return None

        selected_sheet = Settings.read("game", "chess_sprites", loader.DEFAULT_SPRITE_SHEET)
        sprites = loader.get_chess_sprites(selected_sheet)
        if sprites is None and selected_sheet != loader.DEFAULT_SPRITE_SHEET:
            log.warning(
                "[DisplayManager] Sprite sheet '%s' not found, using default", selected_sheet
            )
            selected_sheet = loader.DEFAULT_SPRITE_SHEET
            sprites = loader.get_chess_sprites(selected_sheet)
        if sprites is not None:
            log.info("[DisplayManager] Chess sprites: '%s'", selected_sheet)
        return sprites

    def _init_widgets(self):
        """Create and add widgets to the display manager.

        Layout:
        - Status bar: y=0, height=16
        - Chess board: y=16, height=128
        - Clock widget: y=144, height=72 (prominent turn/time display)
        - Analysis widget: y=216, height=80 (eval bar and history)

        Widget creation rules:
        - Clock widget: Always shown for a timed game; otherwise shown only if
          show_clock=True (untimed turn indicator)
        - Analysis widget: Created if analysis mode enabled, hidden if show_analysis=False
        - Move-list widget: Always created (hidden until UP/DOWN selects a ply)
        - Coach-text widget: Always created (hidden until a ply is selected)
        - Board widget: Always created, hidden if show_board=False
        """
        # Reload settings from config in case they changed (e.g., via display menu)
        self._reload_display_settings()

        if not board.display_manager:
            log.error("[DisplayManager] No epaper manager available")
            return

        # Clear any existing widgets (performs full refresh to clear e-paper ghosting)
        board.display_manager.clear_widgets()

        # Create chess board widget at y=16 (below status bar)
        # Widget subscribes to game_state and updates automatically
        self.chess_board_widget = ChessBoardWidget(
            0, 16, board.display_manager.update, game_state=self._game_state, flip=self._flip_board
        )

        # Note: Widgets subscribe to state directly for updates:
        # - ChessBoardWidget observes ChessGameState for position
        # - ChessClockWidget observes ChessGameState for turn indicator
        # - ChessClockWidget observes ChessClockState for times
        # - GameAnalysisWidget observes AnalysisState

        # Always add board widget, but hide if show_board=False
        board.display_manager.add_widget(self.chess_board_widget)
        if self._show_board:
            log.info("[DisplayManager] Chess board widget initialized (visible)")
        else:
            self.chess_board_widget.hide()
            log.info("[DisplayManager] Chess board widget initialized (hidden)")

        # Calculate dynamic layout based on which widgets are shown
        # Available space: y=144 to y=296 (152 pixels total)
        # Layout depends on what's enabled:
        # - Clock needs more space if timed mode, less if just turn indicator
        # - Analysis uses fixed height when visible

        # Determine analysis widget height based on visibility
        if self._show_analysis:
            if self._show_graph:
                # Full analysis: score text + graph
                analysis_height = 80
            else:
                # Score text only (no graph)
                analysis_height = 54
        else:
            analysis_height = 0

        # Clock gets remaining space
        clock_height = 152 - analysis_height
        clock_height = max(clock_height, 36)  # Minimum for turn indicator

        clock_y = 144
        analysis_y = clock_y + clock_height

        log.info(
            f"[DisplayManager] Layout: clock_height={clock_height}, analysis_height={analysis_height}"
        )

        # Store the normal geometry plus the compact move-history geometry so
        # paging can shrink the clock and grow the analysis widget at runtime
        # (see _apply_compact_layout). The compact clock height fits two clock
        # rows in timed mode or a single turn-text line in untimed mode.
        self._clock_y = clock_y
        self._normal_clock_height = clock_height
        self._display_bottom = analysis_y + analysis_height
        self._compact_clock_height = 52 if self._time_control_spec.is_timed else 24

        # Create clock widget directly below board
        # Shows times if timed, otherwise shows turn indicator only
        # flip matches board orientation so clock top matches board top
        # Hand-brain hints are shown in the clock widget via set_brain_hint()
        timed_mode = self._time_control_spec.is_timed

        # Remaining (Lichess snapshot, resume) is already on the clock.
        # Reseeding from the spec while the countdown was still stopped
        # restored initial time over that snapshot, so the e-paper sat ahead
        # of the Lichess browser until a later gameState. configure() seeds
        # a new local game; do not overwrite remaining here.

        # The clock's tick drives the display heartbeat (flush_now) so the panel
        # refreshes on a steady once-per-second cadence while a timed game runs;
        # other widgets' routine changes are deferred by the Manager and fold
        # into this refresh instead of preempting it.
        self.clock_widget = ChessClockWidget(
            0,
            clock_y,
            128,
            clock_height,
            board.display_manager.update,
            timed_mode=timed_mode,
            flip=self._flip_board,
            on_tick_refresh=board.display_manager.flush_now,
            text_size=self._text_size,
        )
        # Timed games always show the clock (remaining time). show_clock only
        # gates the untimed turn indicator; hiding a running clock left a blank
        # reserved band and no visible time.
        if clock_widget_visible(timed_mode=timed_mode, show_clock=self._show_clock):
            board.display_manager.add_widget(self.clock_widget)
            if timed_mode:
                log.info(
                    f"[DisplayManager] Clock widget initialized (visible, y={clock_y}, height={clock_height}, time_control={self._time_control} min)"
                )
            else:
                log.info(
                    f"[DisplayManager] Clock widget initialized (visible, turn indicator only, y={clock_y}, height={clock_height})"
                )
        else:
            log.info("[DisplayManager] Clock widget disabled (untimed mode)")

        # Create analysis widget below clock - only if analysis_mode is enabled
        # Widget observes AnalysisState for display updates
        # AnalysisService handles running analysis and updating AnalysisState
        if self._analysis_mode:
            bottom_color = "black" if self.chess_board_widget.flip else "white"
            self.analysis_widget = GameAnalysisWidget(
                0,
                analysis_y,
                128,
                analysis_height if analysis_height > 0 else 80,
                board.display_manager.update,
                bottom_color=bottom_color,
                show_graph=self._show_graph,
            )

            if not self._show_analysis:
                self.analysis_widget.hide()

            board.display_manager.add_widget(self.analysis_widget)
            log.info(
                f"[DisplayManager] Analysis widget initialized (visible={self._show_analysis}, graph={self._show_graph})"
            )
        else:
            self.analysis_widget = None
            log.info("[DisplayManager] Analysis mode disabled - no analysis widget created")

        # Move list is independent of analysis: always created so UP/DOWN can
        # page the scoresheet even when the eval panel is off or never built.
        # Occupies the same slot as analysis when that panel is shown; compact
        # layout repositions it into the space reclaimed from the clock.
        move_list_height = analysis_height if analysis_height > 0 else 80
        self.move_list_widget = MoveListWidget(
            0,
            analysis_y,
            128,
            move_list_height,
            board.display_manager.update,
            notation=self._notation,
            game_state=self._game_state,
            text_size=self._text_size,
        )
        board.display_manager.add_widget(self.move_list_widget)
        log.info("[DisplayManager] Move-list widget initialized (hidden until a ply is selected)")

        # Coach-text widget occupies the board area; shown while a move is
        # selected (board hidden) and hidden on the home/board view. Always
        # created with the move list so review works with analysis off.
        self.coach_text_widget = CoachTextWidget(
            0,
            16,
            128,
            128,
            board.display_manager.update,
            text_size=self._text_size,
        )
        board.display_manager.add_widget(self.coach_text_widget)

        # The ? hint's move list shares the board area; hidden until a hint offers
        # more than one move (see _sync_board_area).
        self.hint_list_widget = HintListWidget(0, 16, 128, 128, board.display_manager.update)
        board.display_manager.add_widget(self.hint_list_widget)

        # A move-history selection shrinks the clock and grows the move list
        # (compact layout), hides the board, and shows the coach text for the
        # selected ply; home (selection 0) restores the full layout and the
        # board. Recreated together on a settings rebuild, so this wires the
        # current pair each time.
        self.move_list_widget.set_selection_change_callback(self._on_analysis_selection_change)

        # Create alert widget for CHECK/QUEEN warnings (y=144, overlays clock widget)
        # Alert widget is hidden by default and shown when check or queen threat occurs
        self.alert_widget = AlertWidget(
            0,
            144,
            128,
            40,
            board.display_manager.update,
            led_from_to_hint_callback=self._led_from_to_hint,
        )
        # Alerts (check/queen/hint) are time-sensitive: they must appear at once
        # rather than waiting for the next clock tick, so they refresh immediately
        # even while the clock is the sole refresher for routine updates.
        self.alert_widget.refresh_priority = True
        board.display_manager.add_widget(self.alert_widget)
        log.info("[DisplayManager] Alert widget initialized (hidden)")

        # Create game over widget (y=144, same position as clock)
        # Widget observes ChessGameState and shows/hides itself automatically:
        # - Shows on game_over event (checkmate, stalemate, resignation, etc.)
        # - Hides on position_change when game is no longer over (new game started)
        # ChessClockWidget also observes game_over and manages its own visibility.
        self.game_over_widget = GameOverWidget(
            0,
            144,
            128,
            72,
            board.display_manager.update,
            led_off_callback=self._led_off,
            text_size=self._text_size,
        )
        # Game over is a terminal, time-sensitive result screen: refresh at once
        # (the clock is stopped on game over, but this keeps the panel current
        # even before the defer-to-clock flag is cleared).
        self.game_over_widget.refresh_priority = True
        board.display_manager.add_widget(self.game_over_widget)
        log.info("[DisplayManager] Game over widget initialized (hidden, observes game state)")

        # The freshly created alert widget is hidden and unaware of any check /
        # queen threat already present in the position. Re-derive the alert from
        # the authoritative game state so a rebuild mid-check (e.g. after the
        # king-lift resign or kings-in-center menu is cancelled) re-shows it rather
        # than silently dropping it.
        self._game_state.refresh_alerts()

        # Record the settings this layout was built from so an in-place new game
        # can tell whether the widgets still match current settings (see
        # layout_needs_rebuild). Captured after a successful build only.
        self._layout_signature = self._compute_layout_signature()

    def _compute_layout_signature(self) -> tuple:
        """Snapshot the settings that determine the built widget layout.

        Covers which widgets exist and how they are sized/laid out: the board /
        clock / analysis / graph visibility, the notation and text size, and
        whether the clock is timed (timed vs untimed changes the clock widget's
        layout and height). Compared against a later recompute to detect a
        layout-affecting change; excludes purely observed runtime state (times,
        turn) which the widgets track live.
        """
        return (
            self._show_board,
            # Timed games always show the clock, so toggling Show Clock mid-game
            # must not rebuild a timed layout. Untimed still keys on the setting.
            clock_widget_visible(
                timed_mode=self._time_control_spec.is_timed,
                show_clock=self._show_clock,
            ),
            self._show_analysis,
            self._show_graph,
            self._notation,
            self._text_size,
            self._time_control_spec.is_timed,
        )

    def layout_needs_rebuild(self) -> bool:
        """True when a layout-affecting setting differs from the built widgets.

        The widget layout is fixed when :meth:`_init_widgets` builds it and its
        signature recorded. A time-control change is deferred to the next new game
        and applied via :meth:`set_time_control_spec`, which can flip ``is_timed``
        without recreating the widgets. An in-place new game (``EVENT_NEW_GAME``:
        board reset or setup-mode adoption) consults this so it rebuilds the
        layout when -- and only when -- the built widgets no longer match the
        current settings, keeping every new-game start consistent with a full
        ``_start_game_mode`` start regardless of how the game began.
        """
        return self._layout_signature != self._compute_layout_signature()

    def set_key_callback(self, callback: Callable[[board.Key], None]):
        """Set the key callback for routing keys during normal play.

        Args:
            callback: Function(key) to call for key events

        """
        self._key_callback = callback

    def request_hint(self, board_obj, on_hint) -> None:
        """Produce a hint for ``board_obj`` and hand it to ``on_hint``.

        The background AnalysisService already searches every position the game
        reaches and keeps its principal variation, so the hint reuses that work
        instead of running a second search for the same position:

        - result already in: ``on_hint`` is called immediately, no engine call;
        - search in flight: the request is held and resolved when the result for
          *this* position arrives (matching on FEN, so a result for another
          position -- a takeback re-evaluation, review navigation -- cannot
          answer it);
        - background analysis switched off: falls back to a fresh ``play()``
          search, because nothing else will ever populate the PV and ``?`` must
          keep working for those users.

        Only the most recent request is outstanding; pressing ``?`` again for a
        new position discards the previous one rather than showing a hint the
        user has moved past.

        ``on_hint`` may be invoked on the analysis worker thread.

        Args:
            board_obj: chess.Board for the position to hint.
            on_hint: Callable receiving the chess.Move once one is available.
                Never called when no hint can be produced.

        """
        fen = board_obj.fen()
        from universalchess.services.analysis import get_analysis_service

        service = get_analysis_service()

        if self._analysis_mode_enabled():
            result = service.get_position_analysis(fen)
            if result is not None and result.best_move:
                on_hint(chess.Move.from_uci(result.best_move))
                return

            self._pending_hint = (fen, on_hint)
            service.on_position_analysed(self._on_analysis_for_pending_hint)
            log.info(f"[DisplayManager] Hint pending analysis of {fen[:30]}...")
            return

        move = self.get_hint_move(board_obj)
        if move is not None:
            on_hint(move)

    def _analysis_mode_enabled(self) -> bool:
        """Whether background position analysis is running for this game."""
        from universalchess.board.settings import Settings

        return Settings.read("game", "analysis_mode", "true").lower() == "true"

    def _on_analysis_for_pending_hint(self, result) -> None:
        """Resolve a hint that was waiting on this position's analysis."""
        pending = self._pending_hint
        if pending is None:
            return
        fen, on_hint = pending
        if result.fen != fen or not result.best_move:
            return

        self._pending_hint = None
        from universalchess.services.analysis import get_analysis_service

        get_analysis_service().remove_position_listener(self._on_analysis_for_pending_hint)
        on_hint(chess.Move.from_uci(result.best_move))

    def get_hint_move(self, board_obj, time_limit: float = 1.0):
        """Search the analysis engine directly for a hint move.

        The fallback used when background analysis is off; ``request_hint`` is
        the entry point that prefers the already-computed principal variation.

        Args:
            board_obj: chess.Board object to analyze
            time_limit: Analysis time limit in seconds (default 1.0 for hints)

        Returns:
            chess.Move object if a hint is available, None otherwise

        """
        if not self._analysis_engine_handle:
            log.warning("[DisplayManager] No analysis engine available for hint")
            return None

        try:
            # Clear any strength limit first: the analysis handle is pooled per
            # binary, so a reduced-ELO opponent on the same engine would
            # otherwise make the hint suggest a deliberately weakened move.
            result = self._analysis_engine_handle.play(
                board_obj,
                chess.engine.Limit(time=time_limit),
                options=self._analysis_engine_handle.full_strength_options(),
            )
            if result.move:
                log.info(f"[DisplayManager] Hint move: {result.move.uci()}")
                return result.move
        except (chess.engine.EngineError, TimeoutError) as e:
            # The engine died, refused the search, or did not answer in time.
            log.warning("[DisplayManager] No hint move from the engine: %r", e)

        return None

    def show_hint(self, move) -> None:
        """Show a single hint move on the display and LEDs (a Hand+Brain hint).

        Drops the moves of any earlier ``?`` hint and their list, so UP/DOWN
        cannot replace this move with one of those.

        Args:
            move: chess.Move object to show as hint

        """
        if not move:
            return
        with self._hint_lines_lock:
            self._hint_lines = None
            self._render_hint(move, None)
            self._sync_board_area()

    def show_hint_lines(
        self,
        board_obj: chess.Board,
        best_move: chess.Move,
        line_count: int,
        *,
        tip_available: bool,
    ) -> None:
        """Show the ``?`` hint's best move now and fetch its next-best moves.

        The best move goes on the strip and LEDs at once. When ``line_count`` is
        above 1, one MultiPV search for that many lines runs on the analysis
        engine in the background; when it lands, the moves are listed with their
        evaluations in place of the board diagram, the strip is labelled ``n/N``,
        and ``step_hint`` moves the selection. Lines that land after the hint was
        dismissed or replaced by another hint are dropped, and a search that
        fails leaves the best move alone on the strip.

        Args:
            board_obj: chess.Board of the hinted position (the game board).
            best_move: The best move, already known from the background analysis.
            line_count: Number of moves to offer (``hint_multipv``).
            tip_available: Whether TICK opens a coach tip, named in the list's footer.

        """
        shown = HintLines.single(board_obj.fen(), best_move)
        with self._hint_lines_lock:
            self._hint_lines = shown
            self._hint_tip_available = tip_available
            self._render_hint(best_move, None)
            self._sync_board_area()
        handle = self._analysis_engine_handle
        if line_count <= HINT_MULTIPV_MIN or handle is None:
            return
        search_board = board_obj.copy()
        self._run_in_background(
            lambda: self._add_hint_lines(handle, search_board, shown, line_count)
        )

    def _add_hint_lines(
        self, handle: EngineHandle, board_obj: chess.Board, shown: HintLines, line_count: int
    ) -> None:
        """Run the hint's MultiPV search and list its moves if the hint is still up."""
        try:
            # Full strength for the same reason as get_hint_move: the handle is
            # pooled, and a reduced-ELO opponent may have weakened it.
            infos = handle.analyse(
                board_obj,
                chess.engine.Limit(time=HINT_LINES_ANALYSIS_SECONDS),
                multipv=line_count,
                options=handle.full_strength_options(),
            )
        except (chess.engine.EngineError, TimeoutError) as e:
            log.warning("[DisplayManager] No further hint moves from the engine: %r", e)
            return
        lines = shown.with_engine_lines(infos, line_count)
        with self._hint_lines_lock:
            if self._shown_hint_lines() is not shown:
                return
            self._hint_lines = lines
            # The selected move is the one already shown, so only the label changes
            # on the strip and the LEDs are not flashed again.
            self.alert_widget.set_hint_position_label(lines.position_label)
            self._show_hint_page(lines)
            self._sync_board_area()
        log.info("[DisplayManager] Hint offers %d moves", len(lines.entries))

    def step_hint(self, direction: int) -> HintLines | None:
        """Select the hint's next (1) or previous (-1) move, wrapping at the ends.

        The strip, the LEDs and the list's selection follow the selected move.
        While a TICK-opened coach tip covers the list, the key closes the tip and
        returns to the list without stepping, so the LEDs stay on the move the
        tip described.

        Returns:
            The hint with the selected move as ``current``, or None when no
            multi-move hint for the position on the board is showing; the key
            then keeps its other meaning.

        """
        with self._hint_lines_lock:
            lines = self._shown_hint_lines()
            if lines is None:
                return None
            if self._hint_tip_for is not None:
                self.hide_hint_coach()
                return lines
            if not lines.offers_alternatives:
                return None
            lines = lines.step(direction)
            self._hint_lines = lines
            self._render_hint(lines.current, lines.position_label)
            self._show_hint_page(lines)
        return lines

    def open_hint_tip(self, loading_text: str) -> HintLines | None:
        """Cover the board area with the coach tip panel for the selected hint move.

        Called on TICK. ``loading_text`` shows until the caller delivers the tip
        through ``show_hint_tip``, so the key answers at once although the tip
        takes a network round trip.

        Returns:
            The hint whose selected move the tip is for, or None when no hint for
            the position on the board is showing or a coach panel is already up
            (TICK then pages it).

        """
        with self._hint_lines_lock:
            lines = self._shown_hint_lines()
            if lines is None or self._hint_coach_active:
                return None
            self._hint_tip_for = (lines.fen, lines.current)
            self.show_hint_coach(loading_text)
        return lines

    def show_hint_tip(self, hint: HintLines, text: str) -> None:
        """Show ``text`` as the tip for ``hint``'s selected move if its panel is still up for it.

        By the time a tip arrives, UP/DOWN may have returned to the list or the
        hint may be gone; the tip is dropped then, so the panel never describes
        a move other than the one on the LEDs.
        """
        with self._hint_lines_lock:
            if self._hint_tip_for != (hint.fen, hint.current) or self.coach_text_widget is None:
                return
            self.coach_text_widget.set_text(text)

    def _shown_hint_lines(self) -> HintLines | None:
        """Return the hint's moves while that hint is on the strip for the position on the board."""
        lines = self._hint_lines
        if lines is None or not self.is_hint_showing() or lines.fen != self._game_state.board.fen():
            return None
        return lines

    def _show_hint_page(self, lines: HintLines) -> None:
        """Put the selected move's page of the hint on the board-area list."""
        if self.hint_list_widget is None:
            return
        board_obj = self._game_state.board
        first_rank = lines.page_first_rank
        rows = tuple(
            HintListRow(
                rank=first_rank + offset,
                move_text=format_move(board_obj, entry.move, self._notation),
                score_text=format_hint_score(entry.score, board_obj.turn),
            )
            for offset, entry in enumerate(lines.page)
        )
        header = t(
            "hint_list.header",
            first=first_rank,
            last=first_rank + len(rows) - 1,
            total=len(lines.entries),
        )
        self.hint_list_widget.set_page(
            HintListPage(
                header=header,
                rows=rows,
                selected_row=lines.page_row,
                white_side=board_obj.turn == chess.WHITE,
                footer=t("hint_list.tick_for_tip") if self._hint_tip_available else None,
            )
        )

    def _render_hint(self, move: chess.Move, position_label: str | None) -> None:
        """Put ``move`` and its position label on the alert strip and LEDs."""
        if self.alert_widget:
            # Format the hint in the selected notation. format_move needs the
            # position before the move; the hint is for the current position, so
            # the authoritative game board is that position and also gives the
            # mover's color for figurine piece art.
            board_obj = self._game_state.board
            move_text = format_move(board_obj, move, self._notation)
            white_side = board_obj.turn == chess.WHITE
            from_sq = move.from_square
            to_sq = move.to_square

            self.alert_widget.show_hint(
                move_text, from_sq, to_sq, white_side=white_side, position_label=position_label
            )
            log.info("[DisplayManager] Showing hint: %s %s", move_text, position_label or "")

    def show_engine_waits(self) -> None:
        """Show the engine-wait alert (GameManager.on_engine_wait)."""
        if self.alert_widget is not None:
            self.alert_widget.show_engine_waits()

    def hide_engine_waits(self) -> None:
        """End the engine-wait alert, leaving any alert that replaced it (on_engine_wait_end)."""
        if self.alert_widget is not None:
            self.alert_widget.hide_engine_waits()

    def is_hint_showing(self) -> bool:
        """True when a move hint is currently displayed on the alert widget."""
        return self.alert_widget is not None and self.alert_widget.is_showing_hint()

    def hide_hint(self) -> None:
        """Hide a currently displayed move hint (the ? key toggles it off).

        Only hides when a hint is showing, so a concurrent CHECK/QUEEN alert is
        never dismissed by the ? key. Also drops the hint's list and coach panel
        so the board area is restored together with the hint move.
        """
        if self.alert_widget is not None and self.alert_widget.is_showing_hint():
            self.alert_widget.hide()
            self._forget_hint()
            log.info("[DisplayManager] Hint toggled off")

    def show_hint_coach(self, text: str) -> None:
        """Show a hinted move's coach statement in the board-area coach panel.

        Reuses the coach-text panel (also used for move review) to display the
        coaching remark for the hinted move, covering the board diagram or the
        hint's list while shown - the physical board still shows the move via the
        hint LEDs and the alert strip still shows the move text. The panel header
        is switched to the tip label so it reads clearly as the hint's tip,
        distinct from a move-review comment. It is shown even while a move is
        selected in the analysis review (which shares the panel): the review
        comment is saved and restored when the tip is dismissed. Thread-safe: the
        text blit and show are display-safe and this is called from the coach
        worker thread.
        """
        if not text or self.coach_text_widget is None:
            return
        self._hint_coach_active = True
        self.coach_text_widget.set_header(self._TIP_HEADER)
        self.coach_text_widget.set_text(text)
        self._sync_board_area()

    def hide_hint_coach(self) -> None:
        """Hide the hint's coach panel, giving the board area back to what it covered.

        No-op unless a hint coach panel is active. When an analysis-review
        selection is active (owns the same panel), the saved review comment is
        restored under the review header; the panel that then owns the board
        area is chosen by ``_sync_board_area``.
        """
        if not self._hint_coach_active:
            return
        self._hint_coach_active = False
        self._hint_tip_for = None
        if self.coach_text_widget is not None:
            self.coach_text_widget.set_header(self._REVIEW_HEADER)
            if self.is_move_review_active():
                # Restore the review comment that the tip interrupted.
                self.coach_text_widget.set_text(self._review_coach_text)
        self._sync_board_area()

    def _sync_board_area(self) -> None:
        """Show the one panel that owns the board area and hide the others.

        The hint's coach tip, the hint's move list, the move-review comment and
        the board diagram share the 128x128 region under the status bar. The tip
        is on top; then the list, while a multi-move hint is on the strip; then
        the review comment, while a played move is selected; otherwise the board
        diagram, when enabled in settings. Panels are hidden before one is shown
        so two are never visible together.
        """
        tip = self._hint_coach_active
        lines = self._hint_lines
        listing = (
            not tip and lines is not None and lines.offers_alternatives and self.is_hint_showing()
        )
        review = not tip and not listing and self.is_move_review_active()
        panels = (
            (self.hint_list_widget, listing),
            (self.coach_text_widget, tip or review),
            (self.chess_board_widget, self._show_board and not (tip or listing or review)),
        )
        for widget, visible in panels:
            if widget is not None and not visible:
                widget.hide()
        for widget, visible in panels:
            if widget is not None and visible:
                widget.show()

    def page_coach_text(self) -> bool:
        """Advance the coach panel to its next page if a statement is on screen.

        Called from the OK (checkmark) key handler: while a move-review comment or
        a hint tip occupies the board-area coach panel, OK pages the statement
        (wrapping to the first page after the last) with a partial refresh instead
        of forcing a full-screen refresh.

        Returns:
            True when the coach panel is visible with text and was paged, so the
            caller skips its default full-refresh; False otherwise, so the caller
            falls back to the full refresh.

        """
        coach = self.coach_text_widget
        if coach is None or not coach.visible or not coach.text:
            return False
        return coach.next_page()

    def _observe_hint_position(self) -> None:
        """Forget the hint when the game leaves its position.

        After every move the game state raises exactly one of CHECK, YOUR QUEEN
        or alert-clear, and each replaces the hint on the alert strip.
        """
        self._game_state.on_alert_clear(self._on_hint_position_left)
        self._game_state.on_check(self._on_hint_position_left)
        self._game_state.on_queen_threat(self._on_hint_position_left)

    def _on_hint_position_left(self, *_alert: object) -> None:
        """Drop the hint's moves, list and coach panel after a move.

        Runs before the alert strip replaces the hint (this observer registers
        first), so it does not consult the strip; mirroring the strip here keeps
        the list and the tip from lingering over the board in a position they do
        not describe.
        """
        self._forget_hint()

    def _forget_hint(self) -> None:
        """Drop the hint's moves and coach panel and give the board area back."""
        with self._hint_lines_lock:
            self._hint_lines = None
            self.hide_hint_coach()
            self._sync_board_area()

    def step_analysis_selection(self, direction: int) -> bool:
        """Step the move-list widget's ply selection via the UP/DOWN keys.

        Selection 0 is the board (and eval panel, if shown); 1..N select an
        individual played move (ply), whose row is highlighted while the board
        area is replaced by that move's coach statement. UP (direction -1) and
        DOWN (direction +1) wrap around, so stepping past the last move returns
        home and restores the board. No-op (returns False) when there is no
        move-list widget, so the caller can fall back to normal key routing.
        The list is independent of the analysis widget: UP/DOWN still consume
        the key when Show Analysis or Live Analysis is off.

        Args:
            direction: -1 to step up, +1 to step down.

        Returns:
            True if the key was consumed by the selection, False otherwise.

        """
        if self.move_list_widget is None:
            return False
        self.move_list_widget.step_selection(direction)
        return True

    def select_analysis_ply(self, ply: int) -> bool:
        """Programmatically select a coach ply (1-based) to restore the coach view.

        Mirrors a UP/DOWN move selection -- driving the board/coach swap and the
        coach-statement fetch via the selection-change callback -- but from a
        saved value rather than a key press. Used to bring the game screen back
        up on the exact move the user was reviewing after a restart. No-op
        (returns False) when there is no move-list widget.

        Args:
            ply: 1-based ply to select; 0 (or less) selects the board view.

        Returns:
            True if applied, False when there is no move-list widget.

        """
        if self.move_list_widget is None:
            return False
        self.move_list_widget.select_ply(ply)
        return True

    def current_analysis_selection(self) -> int:
        """Return the current move-list selection (0 = board view; N = ply).

        Used to persist the reviewed move so a restart reopens the same coach
        panel. Returns 0 when there is no move-list widget.
        """
        if self.move_list_widget is None:
            return 0
        return self.move_list_widget.selection

    def is_move_review_active(self) -> bool:
        """True when a played move is highlighted in the move list.

        UP/DOWN review selects a ply (1..N); selection 0 is the board (and eval
        panel, if shown). A long-press OK opens the takeback/new-game overlay
        only while this is True, so a short OK on the board view still pages
        coach text or refreshes.
        """
        return (
            self.move_list_widget is not None and self.move_list_widget.selected_ply() is not None
        )

    def set_coach_selection_callback(self, callback) -> None:
        """Register a callback invoked with the selected ply (or None).

        The coach coordinator uses this to lazily fetch/persist and display the
        coach statement for the selected move. Called with the 1-based ply when a
        move is selected and with None when the analysis view is selected.
        """
        self._coach_selection_callback = callback

    def _on_analysis_selection_change(self, selection: int) -> None:
        """Swap board/coach, eval panel, and clock layout when the ply changes.

        selection 0 (home): restore the full clock layout and the chess board,
        hide the move list and coach text, and show the eval panel only when
        Show Analysis is on. A selected ply: shrink the clock / grow the move
        list, hide the eval panel and board, show the coach-text panel, and
        notify the coach coordinator so it resolves the statement for that ply.
        A showing hint's list or coach tip keeps the board area either way (see
        _sync_board_area).
        """
        reviewing = selection != 0
        self._apply_compact_layout(reviewing)

        ply = self.move_list_widget.selected_ply() if self.move_list_widget else None
        if ply is None:
            if self.move_list_widget is not None:
                self.move_list_widget.hide()
            if self._show_analysis and self.analysis_widget is not None:
                self.analysis_widget.show()
            elif self.analysis_widget is not None:
                self.analysis_widget.hide()
        else:
            if self.analysis_widget is not None:
                self.analysis_widget.hide()
            if self.move_list_widget is not None:
                self.move_list_widget.show()
        # The board area goes to the review comment while a ply is selected and
        # back to the board on home, unless a hint's list or tip owns it.
        self._sync_board_area()

        if self._coach_selection_callback is not None:
            self._coach_selection_callback(ply)

    def set_coach_text(self, text: str) -> None:
        """Push a move-review coach statement to the coach-text panel.

        The text is recorded so a hint tip shown on top of the review can restore
        it on dismiss. While a hint tip occupies the panel the text is only
        recorded (not blitted) so a late-arriving review result does not overwrite
        the visible tip; it is restored when the tip is hidden. Thread-safe blit.
        """
        self._review_coach_text = text
        if self._hint_coach_active:
            return
        if self.coach_text_widget is not None:
            self.coach_text_widget.set_header(self._REVIEW_HEADER)
            self.coach_text_widget.set_text(text)

    def _apply_compact_layout(self, compact: bool) -> None:
        """Resize the clock and move-list widgets for the compact page layout.

        Called on every move-list selection change: when a ply is highlighted
        (compact=True) the clock shrinks and the move-list widget grows into the
        reclaimed space so more moves fit; home (compact=False) restores the
        full clock. The eval panel keeps its normal geometry and is only
        shown/hidden -- it is never the compact-layout target.

        Only geometry is mutated here and caches are invalidated -- no refresh is
        requested. The refresh is driven by the move-list widget's own
        selection-change update (step_selection/select_ply call
        invalidate_and_update right after this callback), so paging performs a
        single coordinated redraw that re-renders both resized widgets.
        """
        clock = self.clock_widget
        move_list = self.move_list_widget
        if clock is None:
            return

        layout = compute_clock_analysis_layout(
            compact=compact,
            clock_y=self._clock_y,
            normal_clock_height=self._normal_clock_height,
            compact_clock_height=self._compact_clock_height,
            display_bottom=self._display_bottom,
        )

        if clock.height != layout.clock_height:
            clock.height = layout.clock_height
            clock.invalidate_cache()

        # Compact grows the list into the reclaimed clock space. Home leaves the
        # (hidden) list alone: applying the non-compact analysis slot would set
        # its height to 0 when Show Analysis is off.
        if compact and move_list is not None:
            if move_list.y != layout.analysis_y or move_list.height != layout.analysis_height:
                move_list.y = layout.analysis_y
                move_list.height = layout.analysis_height
                move_list.invalidate_cache()

        # Untimed clock also drops its indicator circle when compact. Suppress its
        # own refresh; the move-list selection update repaints both widgets.
        clock.set_hide_turn_indicator(compact, refresh=False)

    def set_clock_times(self, white_seconds: int, black_seconds: int) -> None:
        """Set the chess clock times for both players.

        Args:
            white_seconds: White's time in seconds
            black_seconds: Black's time in seconds

        """
        self._clock.set_times(white_seconds, black_seconds)

    def sync_clock_to_position(self) -> None:
        """Baseline the clock's move counters to the position now on the board.

        For the resume path, once the stored moves have been replayed. This
        manager configures the clock in its constructor, which the resume runs
        while the board is still empty; without this the first turn event after
        the replay would credit an increment for every replayed ply.
        """
        self._clock.sync_move_counters_to_position()

    def sync_clock_refresh_mode(self) -> None:
        """Point the Manager at clock-driven refresh iff the clock is counting.

        Clock-driven mode (routine widget updates only mark the framebuffer dirty
        and ride the clock's tick) is correct only while a timed game's clock is
        actually counting -- i.e. running and not paused, so a tick is guaranteed
        to flush the deferred content. When the clock is paused, stopped, or the
        game is untimed, no tick fires, so routine updates must refresh normally
        (coalesced) to stay responsive. Called after every clock transition; the
        Manager flushes any pending content when the mode turns off, so pausing
        never leaves the screen stale.
        """
        if not board.display_manager:
            return
        counting = (
            self._time_control_spec.is_timed
            and self._clock.is_running
            and not self._clock.is_paused
        )
        board.display_manager.set_defer_to_clock(counting)

    def start_clock(self) -> None:
        """Start the chess clock countdown.

        For timed games (time_control > 0), starts the countdown.
        For untimed games, this is a no-op since the turn indicator comes from
        ChessGameState which the clock widget observes directly.

        Note: Turn indicator (whose turn it is) comes from ChessGameState, not
        from manual clock switching. The ChessClockWidget observes game state
        directly for turn changes.
        """
        if self._time_control_spec.is_timed:
            # Timed mode: start the countdown
            self._clock.start()
            self.sync_clock_refresh_mode()

    def pause_clock(self) -> None:
        """Pause the chess clock."""
        self._clock.pause()
        self.sync_clock_refresh_mode()

    def resume_clock(self) -> None:
        """Resume the chess clock after a pause."""
        self._clock.resume()
        self.sync_clock_refresh_mode()

    def pause_clock_for_menu(self) -> None:
        """Pause a running clock while a game-overlay menu is shown.

        Called for this manager's own overlays (resign/draw, move list) and by a
        caller that shows its own over the game, such as the Lichess session's
        offer menus, which pair it with :meth:`resume_clock_after_menu`.

        Two problems are fixed by pausing here. First, the meta-decision of
        whether to resign or offer a draw must not be charged to the player on
        move. Second, and the reason a still-running clock made the menu
        unusable: a counting clock puts the Manager in clock-driven refresh mode,
        where routine widget updates only mark the framebuffer dirty and ride the
        clock widget's per-tick flush. Opening the menu tears the clock widget
        down (see clear_widgets), so no tick fires to flush deferred content -
        the menu's selection-highlight redraws queued forever and arrow-key
        navigation appeared frozen. Pausing flips the clock out of the counting
        state, which sync_clock_refresh_mode turns into immediate (coalesced)
        refreshes, restoring responsive navigation.

        Only a clock that is actually counting is paused, so a not-yet-started or
        already-paused clock is left untouched (and, via the guard flag, is not
        spuriously resumed when the menu is cancelled).
        """
        if self._clock.is_running and not self._clock.is_paused:
            self.pause_clock()
            self._clock_paused_for_menu = True

    def resume_clock_after_menu(self) -> None:
        """Resume a clock paused by pause_clock_for_menu (menu was cancelled).

        Resumes only when this manager paused the clock for the menu, so a clock
        that was already paused/stopped before the menu opened is not started.
        Resign/draw outcomes end the game (their handlers stop the clock) and so
        must not resume; only cancel and takeback return to live play on the
        same game.
        """
        if self._clock_paused_for_menu:
            self._clock_paused_for_menu = False
            self.resume_clock()

    def stop_clock(self) -> None:
        """Stop the chess clock completely."""
        self._clock.stop()
        self.sync_clock_refresh_mode()

    @property
    def time_control_spec(self) -> TimeControl:
        """The time control the live clock and clock widget are currently built from.

        Read by the settings-apply path to compare against freshly resolved
        settings and decide whether to reconfigure the live clock (see
        time_control_change_requires_reconfigure).
        """
        return self._time_control_spec

    def set_time_control_spec(self, time_control_spec: TimeControl) -> None:
        """Re-resolve the active time control for an in-place new game.

        The spec is captured once at construction. A board-reset new game (pieces
        returned to the start position) and physical setup-mode adoption restart
        play while reusing this manager, so a time-control setting changed since
        game start (notably the delay mode) would otherwise be ignored. The app
        layer resolves the current settings into a spec and pushes it here so the
        clock is reconfigured before the following reset_clock() seeds it, keeping
        an in-place new game consistent with a full _start_game_mode start.

        Args:
            time_control_spec: Freshly resolved control (see state/time_control.py).

        """
        self._time_control_spec = time_control_spec
        self._clock.configure(time_control_spec)

    def reset_clock(self) -> None:
        """Reset the chess clock to initial time and stop it.

        Called when a new game starts to reset clock state.
        The clock will not start until the first move is made. A reset clock
        is no longer paused for a menu, so a later resume_clock_after_menu
        leaves it stopped instead of starting the new game's clock.
        """
        self._clock_paused_for_menu = False
        self._clock.reset()
        self.sync_clock_refresh_mode()
        log.info(f"[DisplayManager] Clock reset: {self._time_control_spec.describe()}")

    def apply_clock_move(self) -> None:
        """Apply time-control effects for any moves completed on the clock.

        Delegates to the clock service, which reads the game's move stack and
        credits increment / Bronstein giveback / stage time for each newly
        completed move. Safe to call on every turn event: the service is
        idempotent against repeated calls.
        """
        self._clock.notify_move_completed()

    def suspend(self) -> None:
        """Suspend the running game so the full menu can take over the screen.

        Pauses the clock and turns LEDs off, but shows no overlay widget - the
        caller replaces the screen with the full menu. The game managers stay
        alive so resume() can restore the board and clock. This replaces the old
        in-place pause overlay; "suspended" state is tracked by the caller (the
        game managers being alive while the menu shows), not by this manager.
        """
        self._clock.pause()
        self.sync_clock_refresh_mode()
        if self._led_off:
            self._led_off()
        else:
            log.warning("[DisplayManager] LED off callback not set, skipping LED off")
        log.info("[DisplayManager] Game suspended")

    def resume(self) -> None:
        """Resume a suspended game and rebuild the game screen.

        Recreates the board/clock/analysis widgets via _init_widgets() (which
        performs a full refresh to clear menu ghosting), resumes the clock for
        the previously active player, and restores LEDs via the resume callback.
        """
        self._init_widgets()
        self._clock.resume()
        self.sync_clock_refresh_mode()
        if self._on_resume_callback:
            try:
                self._on_resume_callback()
            except Exception:
                # Callback boundary: the game is resumed whether or not its LEDs are restored.
                log.exception("[DisplayManager] Resume callback failed")
        log.info("[DisplayManager] Game resumed")

    def on_setup_display(self, active: bool, fen: str | None = None) -> None:
        """Drive the display while Chessnut puzzle setup mode is active.

        Replaces the turn indicator with a "SETUP MODE" status panel and redraws
        the board from the evolving setup FEN. Idempotent: repeated active calls
        only refresh the board. Injected into GameManager via
        set_setup_display_handler so the emulator can signal setup progress.

        Args:
            active: True to show setup status (and redraw with ``fen``); False to
                hide it and restore the normal turn indicator.
            fen: Placement (or full) FEN to draw on the board while active.

        """
        if active:
            self._show_setup_status()
            if fen and self.chess_board_widget:
                self.chess_board_widget.set_fen(fen)
        else:
            self._hide_setup_status()

    def _show_setup_status(self) -> None:
        """Show the setup status panel in the turn-indicator region (idempotent)."""
        if self.setup_status_widget is not None:
            return
        # Hide the turn indicator while setup suspends normal play.
        if self.clock_widget:
            self.clock_widget.hide()
        self.setup_status_widget = SetupStatusWidget(
            0,
            144,
            128,
            72,
            board.display_manager.update,
            text_size=self._text_size,
        )
        board.display_manager.add_widget(self.setup_status_widget)
        log.info("[DisplayManager] Setup status shown (turn indicator hidden)")

    def _hide_setup_status(self) -> None:
        """Remove the setup status panel and restore the turn indicator."""
        if self.setup_status_widget is not None:
            board.display_manager.remove_widget(self.setup_status_widget)
            self.setup_status_widget = None
            log.info("[DisplayManager] Setup status hidden")
        if self.clock_widget:
            self.clock_widget.show()

    def get_clock_times(self) -> tuple:
        """Get the current clock times for both players.

        Returns:
            Tuple of (white_seconds, black_seconds)

        """
        return self._clock.get_times()

    def set_on_flag(self, callback) -> None:
        """Set callback for when a player's time expires (flag).

        Args:
            callback: Function(color: str) where color is 'white' or 'black'

        """
        # Observers register on state, control goes through service
        get_clock_state().on_flag(callback)

    def set_on_resume(self, callback) -> None:
        """Set callback for when game is resumed from pause.

        Called after clock resumes to allow restoration of LEDs for pending moves.

        Args:
            callback: Function() called when game resumes

        """
        self._on_resume_callback = callback

    def set_brain_hint(self, color: str, piece_symbol: str) -> None:
        """Set the brain hint piece type for a player in Hand+Brain mode.

        Shows the piece letter in the clock widget next to the player's timer,
        replacing the turn indicator circle.

        Args:
            color: 'white' or 'black'
            piece_symbol: Piece symbol (K, Q, R, B, N, P) or empty to clear

        """
        if self.clock_widget:
            self.clock_widget.set_brain_hint(color, piece_symbol)

    def clear_brain_hint(self, color: str) -> None:
        """Clear the brain hint for a player.

        Args:
            color: 'white' or 'black'

        """
        if self.clock_widget:
            self.clock_widget.clear_brain_hint(color)

    def _promotion_entries(self, *, is_white: bool) -> list:
        """Build one menu entry per promotion piece, pictured from the board's sprite sheet.

        Each icon is the promoting side's piece cut out of its square, shown at
        twice the 16 px sprite tile so nearest-neighbour scaling keeps every
        sprite pixel square. The selected button shows the piece on its dark
        square instead of darkening the whole button, so the label stays black
        on white. Without a sheet the board cannot draw its pieces
        either; that is a broken install, logged as an error, and the entries
        are offered by name under the generic promotion icon so the game is not
        left waiting on a menu that cannot open.
        """
        sheet = self._selected_chess_sprites()
        if sheet is None:
            log.error("[DisplayManager] No chess sprite sheet; promotion pieces are unpictured")
        entries = []
        for key, label_key in _PROMOTION_CHOICES:
            piece = key.upper() if is_white else key
            cutout = None if sheet is None else chess_board_module.piece_cutout(sheet, piece)
            image, mask = cutout if cutout is not None else (None, None)
            on_dark_square = (
                None
                if image is None
                else chess_board_module.compose_piece_tile(sheet, piece, on_dark_square=True)
            )
            entries.append(
                IconMenuEntry(
                    key=key,
                    label=t(label_key),
                    icon_name="promotion",
                    icon_size=2 * chess_board_module.TILE,
                    icon_image=image,
                    icon_mask=mask,
                    selected_icon_image=on_dark_square,
                )
            )
        return entries

    def show_promotion_menu(self, is_white: bool) -> str:
        """Show promotion piece selection menu.

        Blocks until user selects a piece or timeout.

        Args:
            is_white: True if white pawn is promoting

        Returns:
            Promotion piece letter ('q', 'r', 'b', 'n')

        """
        entries = self._promotion_entries(is_white=is_white)

        # Selection synchronization
        selection_event = threading.Event()
        selected_piece = ["q"]  # Default to queen

        def on_select(entry_key: str):
            selected_piece[0] = entry_key
            selection_event.set()

        # Create and display menu
        promotion_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=entries,
            on_select=on_select,
            text_size=self._text_size,
        )
        promotion_menu.activate()
        self._menu_active = True
        self._current_menu = promotion_menu

        # Clear display and show menu
        if board.display_manager:
            board.display_manager.clear_widgets(addStatusBar=False)
            wait_for_render(
                board.display_manager.add_widget(promotion_menu),
                2.0,
                "[DisplayManager] Promotion menu",
            )

        # Route keys to menu
        self._original_key_callback = self._key_callback
        self._key_callback = lambda key: promotion_menu.handle_key(key)

        # Wait for selection
        selection_event.wait(timeout=60.0)

        # Restore key callback
        self._key_callback = self._original_key_callback

        # Cleanup
        promotion_menu.deactivate()
        self._menu_active = False
        self._current_menu = None

        # Restore game display
        self._init_widgets()

        log.info(f"[DisplayManager] Promotion selected: {selected_piece[0]}")
        return selected_piece[0]

    def _finalize_menu_selection(
        self,
        menu,
        result: str,
        *,
        shutdown_result: str,
        results_replacing_screen: frozenset[str] = _NEW_GAME_REPLACES_SCREEN,
    ) -> None:
        """Finalize a non-blocking game menu after the user makes a selection.

        Shared completion path for the BACK menu and the king-lift resign menu.
        Deactivates the menu, maps the special BACK/SHUTDOWN keys to result
        strings, rebuilds the board, then invokes the stored result callback.

        The board is rebuilt for every outcome that returns to the board (all
        results except the shutdown "exit" and "new_game", which tears the
        current managers down), and the rebuild happens BEFORE the
        result callback runs. This ordering is the fix for menu-driven game
        endings: a resign/draw selection sets the game result inside its
        callback, and the rebuilt board carries a GameOverWidget freshly
        subscribed to the game state, so it catches the game_over event and
        shows the end-of-game screen over the board - mirroring the natural
        checkmate flow (where the board, and its GameOverWidget, is already on
        screen). If the board were not rebuilt first (the previous behaviour,
        which restored it only for "cancel"), resign/draw would set the result
        while no GameOverWidget existed, so the end screen never appeared.

        A "draw" selection is an offer: when a draw-offer resolver is set (an
        engine opponent), it is consulted here. A declined offer is downgraded to
        "cancel" so the game resumes (clock restarted, no GameOverWidget) after a
        brief "Draw declined" splash; an accepted offer stays "draw" and ends the
        game.

        Args:
            menu: The active menu widget that produced the selection.
            result: The selection the menu reported (see
                :meth:`IconMenuWidget.wait_for_result`).
            shutdown_result: Result to report when the SHUTDOWN key was pressed.
                "exit" powers the device off (BACK menu); "cancel" ignores it
                (king-lift resign menu, which must never trigger a shutdown).
            results_replacing_screen: Results whose handler puts something else
                on screen -- the pause warning, then a rebuilt game -- so the
                board is not rebuilt. The client-connected question passes
                none: its New Game starts the next game on this screen, and
                skipping the rebuild there left the question on the panel for
                good.

        """
        log.info(f"[DisplayManager] Menu result: {result}")

        self._menu_active = False
        menu.deactivate()
        self._current_menu = None

        if result == "BACK":
            result = "cancel"
        elif result == "SHUTDOWN":
            result = shutdown_result

        # A draw is an OFFER, not an automatic agreement: let the opponent decide.
        # An accepted offer stays "draw" (ends the game like the previous
        # behaviour); a declined offer is turned into "cancel" so the shared
        # resume path below restarts the clock and no GameOverWidget fires.
        if result == "draw" and self._draw_offer_resolver is not None:
            accepted = True
            try:
                accepted = bool(self._draw_offer_resolver())
            except Exception:
                # Callback boundary: a resolver failure must not strand the game
                # mid-menu; fall back to accepting (the pre-resolver behaviour).
                log.exception("[DisplayManager] Draw offer resolver failed, accepting")
            if not accepted:
                log.info("[DisplayManager] Draw offer declined by opponent - resuming game")
                self.show_splash(t("game.draw_declined"))
                time.sleep(self._DRAW_DECLINED_MESSAGE_SECONDS)
                result = "cancel"

        # Rebuild the board (and its GameOverWidget) before the callback for
        # every on-board outcome; shutdown and results_replacing_screen skip
        # it. See docstring.
        if result != "exit" and result not in results_replacing_screen:
            self._init_widgets()

        # Resume a clock paused for this overlay only when returning to live
        # play on the same game. Resign/draw end the game (their handlers stop
        # the clock) and exit powers off, so those outcomes clear the guard
        # flag without resuming. new_game keeps it for the answer's handler:
        # from the BACK menu the pause warning follows and either the new game
        # tears these managers down or Cancel resumes the clock the move list
        # paused; from the client-connected question the new game's
        # reset_clock clears it, or the handler resumes it when the app left
        # before the answer and the game is kept.
        if result in ("cancel", "takeback"):
            self.resume_clock_after_menu()
        elif result != "new_game":
            self._clock_paused_for_menu = False

        if self._menu_result_callback:
            self._menu_result_callback(result)

    def _finish_menu_when_selected(
        self,
        menu: IconMenuWidget,
        *,
        shutdown_result: str,
        description: str,
        results_replacing_screen: frozenset[str] = _NEW_GAME_REPLACES_SCREEN,
    ) -> None:
        """Finish ``menu`` on a worker thread once the user selects an entry.

        A defect while finishing cancels the menu, so the game is not left
        behind an overlay that no longer answers keys.

        Args:
            menu: The activated, non-blocking menu widget.
            shutdown_result: Passed to :meth:`_finalize_menu_selection`.
            description: Names the menu in the log.
            results_replacing_screen: Passed to :meth:`_finalize_menu_selection`.

        """

        def wait_for_selection() -> None:
            try:
                result = menu.wait_for_result()
                self._finalize_menu_selection(
                    menu,
                    result,
                    shutdown_result=shutdown_result,
                    results_replacing_screen=results_replacing_screen,
                )
            except Exception:
                # Thread boundary: the menu is cancelled and the game goes on.
                log.exception("[DisplayManager] Error finishing the %s", description)
                self._menu_active = False
                self._current_menu = None
                if self._menu_result_callback:
                    self._menu_result_callback("cancel")

        threading.Thread(target=wait_for_selection, daemon=True).start()

    def set_draw_offer_resolver(self, resolver) -> None:
        """Set the resolver consulted when the human offers a draw.

        Args:
            resolver: Callable() -> bool returning True if the opponent accepts
                the draw (end the game) or False if it declines (resume play).
                Pass None to always accept (human-vs-human agreement).

        """
        self._draw_offer_resolver = resolver

    def show_back_menu(
        self,
        on_result: Callable[[str], None],
        is_two_player: bool = False,
        allow_abort: bool = False,
        allow_leave: bool = False,
    ):
        """Show the back button menu (resign/draw/cancel).

        Non-blocking - calls on_result when user makes a selection.

        Args:
            on_result: Callback function(result: str) with result:
                      'resign', 'resign_white', 'resign_black', 'draw', 'cancel',
                      'exit', 'abort' when allow_abort is True, or 'leave' when
                      allow_leave is True
            is_two_player: If True, show separate resign options for white and black
            allow_abort: If True, add Abort (timed Lichess, while abort is legal)
            allow_leave: If True, add Leave (correspondence: disconnect, do not end)

        """
        log.info(f"[DisplayManager] Showing back menu (two_player={is_two_player})")

        # Pause a running clock before the overlay replaces the board: it stops
        # charging the resign/draw decision to the player on move and keeps the
        # menu navigable (see pause_clock_for_menu).
        self.pause_clock_for_menu()

        if is_two_player:
            # In 2-player mode, show separate resign options for each side
            # White flag (white fill, black border) for white resigns
            # Black flag (black fill, white border) for black resigns
            entries = [
                IconMenuEntry(
                    key="resign_white", label=t("game.resign_white"), icon_name="resign_white"
                ),
                IconMenuEntry(
                    key="resign_black", label=t("game.resign_black"), icon_name="resign_black"
                ),
                IconMenuEntry(key="draw", label=t("game.draw"), icon_name="draw"),
                IconMenuEntry(key="cancel", label=t("common.cancel"), icon_name="cancel"),
            ]
        else:
            entries = [
                IconMenuEntry(key="resign", label=t("game.resign"), icon_name="resign"),
                IconMenuEntry(key="draw", label=t("game.draw"), icon_name="draw"),
                IconMenuEntry(key="cancel", label=t("common.cancel"), icon_name="cancel"),
            ]
            if allow_leave:
                entries.insert(
                    0, IconMenuEntry(key="leave", label=t("game.leave"), icon_name="exit")
                )
            if allow_abort:
                entries.insert(
                    0, IconMenuEntry(key="abort", label=t("game.abort"), icon_name="cancel")
                )

        # Create menu - default to Cancel (last item)
        back_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=entries,
            selected_index=len(entries) - 1,  # Default to Cancel (last item)
            text_size=self._text_size,
        )

        self._open_overlay_menu(back_menu, on_result, "Back menu")

        # SHUTDOWN powers the device off from the BACK menu.
        self._finish_menu_when_selected(back_menu, shutdown_result="exit", description="back menu")

    def cancel_menu(self):
        """Cancel the active menu by simulating a BACK key press.

        This is called when an external event (like pieces being returned to position)
        should dismiss the menu. It uses the standard BACK key handling path to ensure
        proper cleanup and display restoration.
        """
        if self._menu_active and self._current_menu:
            log.info("[DisplayManager] Cancelling menu via simulated BACK key")

            self._current_menu.handle_key(board.Key.BACK)

    def show_king_lift_resign_menu(self, king_color, on_result: Callable[[str], None]):
        """Show resign confirmation menu when king is held off board for 3+ seconds.

        Non-blocking - calls on_result when user makes a selection.

        Args:
            king_color: chess.WHITE or chess.BLACK - the color of the lifted king
            on_result: Callback function(result: str) with result:
                      'resign' or 'cancel'

        """
        color_name = "white" if king_color else "black"
        color_label = t("chess.color.white") if king_color else t("chess.color.black")
        # Use same resign icons as kings-in-center: resign_white for white, resign_black for black
        icon_name = "resign_white" if king_color else "resign_black"
        log.info(f"[DisplayManager] Showing king-lift resign menu for {color_name}")

        # Pause a running clock so the resign gesture is not charged to the mover
        # and the menu stays navigable (see pause_clock_for_menu).
        self.pause_clock_for_menu()

        entries = [
            IconMenuEntry(
                key="resign", label=t("game.resign_color", color=color_label), icon_name=icon_name
            ),
            IconMenuEntry(key="cancel", label=t("common.no"), icon_name="cancel"),
        ]

        # Create menu - default to No (cancel)
        resign_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=entries,
            selected_index=1,  # Default to No (cancel)
            text_size=self._text_size,
        )

        self._open_overlay_menu(resign_menu, on_result, "Resign menu")

        # Play a beep to indicate the gesture was recognized
        board.beep(board.SOUND_GENERAL)

        # This menu must never power the device off, so SHUTDOWN is treated as
        # cancel rather than exit.
        self._finish_menu_when_selected(
            resign_menu, shutdown_result="cancel", description="king-lift resign menu"
        )

    def show_move_list_action_menu(
        self, on_result: Callable[[str], None], *, takeback_enabled: bool
    ):
        """Show take-back / new-game options for the highlighted move-list ply.

        Non-blocking -- calls on_result when the user makes a selection.
        Opened by a long-press OK (LONG_TICK) while a played move is highlighted;
        a short OK still pages coach text or refreshes.

        Args:
            on_result: Callback(result: str) with 'takeback', 'new_game', or
                'cancel'.
            takeback_enabled: False when the highlighted ply is already the tip
                or the players cannot take back (the row stays visible, greyed).

        """
        from universalchess.menus.move_list_menu import build_move_list_action_entries

        log.info(
            f"[DisplayManager] Showing move-list action menu (takeback_enabled={takeback_enabled})"
        )

        self.pause_clock_for_menu()
        entries = build_move_list_action_entries(takeback_enabled=takeback_enabled)
        selected_index = 0
        for index, entry in enumerate(entries):
            if entry.enabled:
                selected_index = index
                break

        action_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=entries,
            selected_index=selected_index,
            text_size=self._text_size,
        )

        self._open_overlay_menu(action_menu, on_result, "Move-list menu")

        # LONG_PLAY is handled globally as shutdown; if it reached this overlay
        # it must dismiss, not power off.
        self._finish_menu_when_selected(
            action_menu, shutdown_result="cancel", description="move-list action menu"
        )

    def show_new_game_pause_warning(self, on_result: Callable[[str], None]) -> None:
        """Warn that a new game pauses this one, after "New game" on the move list.

        Non-blocking -- calls on_result when the user answers. The clock stays
        paused from the move-list overlay until then.

        Args:
            on_result: Callback(result: str) with 'new_game' (confirmed) or
                'cancel'.

        """
        log.info("[DisplayManager] Showing new-game pause warning")

        self.pause_clock_for_menu()
        warning_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=pause_warning_entries(confirm_key="new_game"),
            selected_index=CANCEL_INDEX,
            text_size=self._text_size,
        )

        self._open_overlay_menu(warning_menu, on_result, "New-game pause warning")

        # LONG_PLAY is handled globally as shutdown; if it reached this overlay
        # it must dismiss, not power off.
        self._finish_menu_when_selected(
            warning_menu, shutdown_result="cancel", description="new-game pause warning"
        )

    def show_client_connected_confirm(
        self, emulator: str | None, on_result: Callable[[str], None]
    ) -> None:
        """Ask whether a chess app that connected during this game may replace it.

        Non-blocking -- calls on_result when the user answers. The header names
        the app and the focus starts on Cancel, since New Game pauses the game
        being played (see ``menus.client_connected_confirm``). The clock is
        paused while the question is up.

        Args:
            emulator: The board the app is speaking as, or None when it names
                none (RFCOMM).
            on_result: Callback(result: str) with 'new_game' or 'cancel'.

        """
        log.info("[DisplayManager] Showing client-connected confirmation (emulator=%s)", emulator)

        self.pause_clock_for_menu()
        entries = build_client_connected_confirm_entries(emulator, IconMenuEntry)
        confirm_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            board.display_manager.update,
            entries=entries,
            selected_index=cancel_index(entries),
            text_size=self._text_size,
        )

        self._open_overlay_menu(confirm_menu, on_result, "Client-connected confirmation")

        # LONG_PLAY is handled globally as shutdown; if it reached this overlay
        # it must dismiss, not power off.
        self._finish_menu_when_selected(
            confirm_menu,
            shutdown_result="cancel",
            description="client-connected confirmation",
            results_replacing_screen=frozenset(),
        )

    def _open_overlay_menu(
        self, menu: IconMenuWidget, on_result: Callable[[str], None], description: str
    ) -> None:
        """Show ``menu`` in place of the game screen and route keys to it.

        The panel draws only the widgets added to it, so a menu that is routed
        keys without being added takes input while the board stays on screen.

        Args:
            menu: The menu widget to show.
            on_result: Callback the menu's selection is reported to.
            description: Names the menu in the render-wait log.

        """
        self._menu_result_callback = on_result
        self._current_menu = menu
        self._menu_active = True

        if board.display_manager:
            board.display_manager.clear_widgets(addStatusBar=False)
            wait_for_render(
                board.display_manager.add_widget(menu), 2.0, f"[DisplayManager] {description}"
            )

        menu.activate()

    def handle_key(self, key):
        """Route key events to active menu or external callback.

        Args:
            key: Key that was pressed (board.Key enum)

        """
        if self._menu_active and self._current_menu:
            self._current_menu.handle_key(key)
        elif self._key_callback:
            self._key_callback(key)

    def is_menu_active(self) -> bool:
        """Check if a menu is currently being displayed.

        Returns:
            True if a menu is active

        """
        return self._menu_active

    def show_splash(self, message: str):
        """Show a splash screen with a message.

        Args:
            message: Message to display

        """
        try:
            if board.display_manager:
                board.display_manager.clear_widgets(addStatusBar=False)
                # Fill the whole screen (no status-bar gap); the status bar was
                # not added above, so the splash covers the full 296px height.
                splash = SplashScreen(
                    board.display_manager.update,
                    message=message,
                    leave_room_for_status_bar=False,
                )
                wait_for_render(
                    board.display_manager.add_widget(splash), 2.0, "[DisplayManager] Splash"
                )
        except Exception:
            # The splash is shown on the way into and out of the app; a failure
            # to draw it must not stop startup or shutdown.
            log.exception("[DisplayManager] Error showing splash")

    def cleanup(self, for_shutdown: bool = False):
        """Clean up resources (analysis engine, widgets) and clear display.

        Args:
            for_shutdown: If True, skip creating new widgets (faster shutdown)

        """
        log.info(f"[DisplayManager] Starting cleanup (for_shutdown={for_shutdown})...")
        # Not published: the web keeps drawing the finished game from the side it
        # was played; the next game's constructor publishes its own side.
        self._flip_board = False
        self._face_far_end = False
        self._sync_panel_content_rotation()

        # Wait for engine init thread if still running (brief wait)
        if self._engine_init_thread is not None and self._engine_init_thread.is_alive():
            self._engine_init_thread.join(timeout=1.0)
            if self._engine_init_thread.is_alive():
                log.warning("[DisplayManager] Engine init thread did not exit within timeout")

        # The widgets unsubscribe from the game state.
        for widget in (
            self.chess_board_widget,
            self.analysis_widget,
            self.move_list_widget,
            self.game_over_widget,
        ):
            if widget is not None:
                _teardown_step(f"cleaning up {type(widget).__name__}", widget.cleanup)

        _teardown_step("stopping the clock service", self._clock.stop)
        _teardown_step("stopping the analysis service", _stop_analysis_service)

        # Unsubscribe the hint observer so a rebuilt manager does not accumulate
        # stale observers on the game-state singleton.
        self._game_state.remove_observer(self._on_hint_position_left)

        # Release analysis engine handle back to registry
        if self._analysis_engine_handle:
            handle = self._analysis_engine_handle
            self._analysis_engine_handle = None
            _teardown_step(
                "releasing the analysis engine", lambda: get_engine_registry().release(handle)
            )

        # Clear widgets - skip creating status bar during shutdown
        if board.display_manager:
            _teardown_step(
                "clearing the display",
                lambda: board.display_manager.clear_widgets(addStatusBar=not for_shutdown),
            )

        log.info("[DisplayManager] Cleanup complete")
