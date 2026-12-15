# Game Manager
#
# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.
#
# This script manages a chess game, passing events and moves back to the calling script with callbacks.
# The calling script is expected to manage the display using the centralized epaper service.
# Calling script initialises with subscribeGame(eventCallback, moveCallback, keyCallback)
# eventCallback feeds back events such as start of game, gameover
# moveCallback feeds back the chess moves made on the board
# keyCallback feeds back key presses from keys under the display

import threading
import time
from collections.abc import Callable, Iterable, Sequence

import chess

from universalchess.board import board
from universalchess.board.logging import log
from universalchess.board.move_indication import find_indicated_moves
from universalchess.board.piece_events import piece_events_for_move

# Event constants - used throughout game logic
from universalchess.managers.events import (
    EVENT_BLACK_TURN,
    EVENT_NEW_GAME,
    EVENT_WHITE_TURN,
)
from universalchess.players.base import PlayerType
from universalchess.services import ChessClockService, get_chess_clock_service
from universalchess.services.analysis import get_analysis_service
from universalchess.services.game_broadcast import set_current_game_id, set_pending_move
from universalchess.services.pgn_time import pgn_time_control_tag
from universalchess.state import get_chess_game
from universalchess.state.chess_game import ChessGameState
from universalchess.utils.led import NOOP_LED_CALLBACKS, LedCallbacks

from .correction_flow import (
    handle_field_event_in_correction_mode,
    handle_field_event_in_transcription,
)
from .correction_guidance import provide_correction_guidance, provide_transcription_guidance
from .correction_mode import CorrectionMode
from .database import (
    clear_game_result,
    close_game_db_context,
    create_game_db_context_if_enabled,
    database_write,
    delete_last_move,
    update_game_result,
)
from .deferred_imports import (
    _get_linear_sum_assignment,
    _get_models,
)
from .field_events import FieldEventContext, process_field_event
from .move_persistence import (
    persist_move_and_maybe_create_game,
    update_live_clocks,
    update_move_analysis,
)
from .move_state import (
    BOARD_WIDTH,
    INVALID_SQUARE,
    MIN_UCI_MOVE_LENGTH,
    MoveState,
)
from .player_moves import (
    PlayerMoveContext,
    ask_promotion_piece,
    check_and_handle_promotion,
    complete_destination_only_move,
    execute_complete_move,
    mark_move_made,
    on_player_move,
)
from .post_move import handle_game_end, validate_physical_board_after_move
from .starting_position import interpret_physical_start, is_starting_position_state
from .task_worker import GameTaskWorker
from .transcription import PieceStep, Transcription, squares_moved_by

# Board constants
BOARD_SIZE = 64

# Display constants
PROMOTION_DISPLAY_LINE = 13

# Game constants
STARTING_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
# Stored as Game.source; the web's game list and PGN file names show it.
LOCAL_GAME_SOURCE = "local"


class GameManager:
    """Manages chess game state, moves, and board interactions.

    The logical chess board (self.chess_board) is the AUTHORITY for game state.
    The physical board state must conform to the logical board state.
    When there's a mismatch, correction mode guides the user to fix the physical board.
    """

    # Class default so tests that build via ``__new__`` (skipping __init__)
    # still see a False session when the ``led`` property is read.
    _remote_app_session = False
    _resyncing_physical_board = False
    _board_guidance_count = 0
    _playing_move = False
    _indicated_move_waiting = None

    def __init__(
        self,
        save_to_database: bool = True,
        *,
        practice: bool = False,
        task_worker: GameTaskWorker | None = None,
        clock_service: ChessClockService | None = None,
        prompt_worker: GameTaskWorker | None = None,
    ):
        """Initialize GameManager.

        Args:
            save_to_database: If True, game moves are saved to the database.
                             If False, database operations are disabled.
            practice: True for a practice game started from a position; the
                game is stored with its practice flag set.
            task_worker: Runs post-move work in order. Defaults to a
                GameTaskWorker thread; it is started here either way.
            clock_service: The game clock. Defaults to the process-wide service.
            prompt_worker: Asks the user for the piece of a promotion an app
                lit. The lights arrive on the Bluetooth thread and the answer
                takes as long as the user does, so the question runs here.
                Defaults to its own GameTaskWorker thread; started here either way.

        """
        # Game state - holds the authoritative chess.Board
        # All mutations go through _game_state methods (push_move, pop_move, reset, etc.)
        # which automatically notify observers
        self._game_state = get_chess_game()
        # Clear any prior variant/start FEN so a new game starts standard by
        # default. A Chess960 game re-applies its start via configure_start after
        # this constructor (see _start_game_mode); using the variant-aware reset()
        # here would instead restore a previous game's 960 start.
        self._game_state.reset_to_standard()

        # Read-only reference to board for queries (legal_moves, piece_at, etc.)
        # DO NOT mutate directly - use _game_state methods instead
        self.chess_board = self._game_state.board

        self.move_state = MoveState()
        self.correction_mode = CorrectionMode()

        # Serializes piece events with moves indicated from other threads (an
        # engine's search, a Lichess stream, an app's lights).
        self._game_lock = threading.RLock()
        # True while a move is being played. A move indicated meanwhile (an
        # engine answering inside that move's turn switch) waits in
        # _indicated_move_waiting and is played once the first move is done, so
        # every listener hears the two moves in the order they were played.
        self._playing_move = False
        self._indicated_move_waiting: chess.Move | None = None

        # Chessnut setup mode: when True, physical lift/place events are tracked as
        # a board setup by the Chessnut emulator (not interpreted as chess moves).
        # The emulator toggles this via set_setup_mode_active().
        self._setup_mode_active = False

        # Web-move mode: armed when a move is played from the web Control page and
        # disarmed by the first physical piece event. While armed the physical
        # board is intentionally decoupled -- web moves apply as complete moves,
        # engine/non-human replies auto-apply (rather than waiting for a physical
        # placement), and post-move physical validation (correction mode) is
        # suppressed. Touching a real piece hands control back to the board.
        self._web_move_mode = False

        # Remote-app session: a Pegasus/Millennium/Chessnut app is connected.
        # The game follows the session: the user's legal moves, and on the
        # app's seat only the move the app lit (RemoteAppPlayer). The app owns
        # the clock and the lights: no UC clock flag, and no LED writes except
        # correction guidance, during which the emulators hold the app's lights.
        self._remote_app_session = False

        # Colour the connected app plays, when it replaced an engine; None when
        # unknown. Only a move lit for this seat is taken as the app's move.
        self._remote_app_color: chess.Color | None = None
        # on_app_color_found(color): the app lit a move for ``color``, the side
        # that is not its recorded seat, so it plays that side. The handler
        # moves the seat (set_remote_app_color) before the move is handed over.
        self.on_app_color_found = None
        # (fen, from_square, to_square) of the app's lit promotion while the
        # user is asked for its piece; None otherwise. Cleared when the session
        # starts or ends, so an answer given after that plays nothing.
        self._app_promotion_asked: tuple[str, int, int] | None = None

        # Set when the first physical touch after web play, during a remote-app
        # session, finds the pieces behind the game. Until correction completes,
        # this manager referees the physical board despite the session and the
        # app is shown none of the physical events (is_withholding_physical_board).
        self._resyncing_physical_board = False
        # Times correction guidance has started; see board_guidance_count.
        self._board_guidance_count = 0

        # Optional UI handler driven during setup mode. Injected via
        # set_setup_display_handler() so game logic stays decoupled from the
        # display layer. Signature: handler(active: bool, fen: Optional[str]).
        self._setup_display_handler = None

        # Database control
        self.save_to_database = save_to_database
        self._practice = practice

        # Callbacks
        self.event_callback = None
        self.move_callback = None
        self.key_callback = None
        self.takeback_callback = None
        self.on_time_control = None
        self.on_clock_started = None
        # on_game_id_changed(game_db_id): the stored game this manager plays has
        # changed -- created by the first move, or left (-1) by a new game in
        # place. Each value is reported once.
        self.on_game_id_changed = None
        self.on_remote_app_session = None
        # on_web_piece_event(piece_event, field): the lift/place events a physical
        # board would have reported for a move played on the web board.
        self.on_web_piece_event = None

        # Game metadata
        self.game_info = {"event": "", "site": "", "round": "", "white": "", "black": ""}
        self.source_file = LOCAL_GAME_SOURCE
        self.game_db_id = -1
        self.database_session = None
        self.database_engine = None  # Engine created in game thread

        # UI state
        self.is_showing_promotion = False
        self.is_in_menu = False

        # UI callbacks (set by DisplayManager)
        # on_promotion_needed(is_white: bool) -> str: Called when promotion piece selection needed
        # on_back_pressed() -> None: Called when BACK pressed during game (show resign/draw menu)
        # on_kings_in_center() -> None: Called when both kings detected in center squares
        # on_kings_in_center_cancel() -> None: Called when kings-in-center gesture is cancelled (pieces returned)
        # on_king_lift_resign(color: chess.Color) -> None: Called when king held off board for 3+ seconds
        # on_king_lift_resign_cancel() -> None: Called when king-lift resign menu should be dismissed
        # on_terminal_position(result: str, termination: str) -> None: Called when position is terminal
        #   (e.g., after correction mode exits for a checkmate/stalemate position)
        self.on_promotion_needed = None
        self.on_back_pressed = None
        self.on_kings_in_center = None
        self.on_kings_in_center_cancel = None
        self._kings_in_center_menu_active = False  # Track if the menu is showing
        self.on_king_lift_resign = None
        self.on_king_lift_resign_cancel = None
        self._king_lift_resign_menu_active = False  # Track if the king-lift resign menu is showing
        self.on_terminal_position = None
        # Called when an engine starts waiting after its reply was taken back by
        # hand, and when that wait ends (see engine_waits_after_takeback).
        self.on_engine_wait = None
        self.on_engine_wait_end = None
        self._engine_waits_after_takeback = False

        # Clock service for time management
        # Used to get/set clock times (for database storage and Lichess sync)
        self._clock_service = (
            clock_service if clock_service is not None else get_chess_clock_service()
        )
        # One live-clock write is enough in flight: the task reads the clock
        # when it runs, so a tick per second does not queue a write per second.
        self._live_clock_persist_pending = False

        # Player manager reference - manages both white and black players.
        # Must be set via set_player_manager() before game starts.
        # Provides: get_player(color), request_move(), on_move_made(), on_piece_event()
        self._player_manager = None

        # LED callbacks - must be set via set_led_callbacks() before game starts.
        # All LED operations should go through these callbacks for consistent
        # speed and intensity settings.
        self._led: LedCallbacks | None = None

        # Thread control
        self.should_stop = False
        self.game_thread = None
        self._stop_event = threading.Event()

        # Ready state and event queue for synchronization
        # Events received before ready are queued and replayed when ready
        self._is_ready = False

        # Pending hint move for position games
        # Stored as (from_square, to_square) tuple, applied after correction mode exits
        self._pending_hint_squares = None
        self._pending_field_events = []
        self._ready_lock = threading.Lock()

        # Async task queue for post-move operations
        # Ensures all I/O operations (board serial, database, callbacks) execute in order
        self._task_worker = (
            task_worker if task_worker is not None else GameTaskWorker(stop_event=self._stop_event)
        )
        self._task_worker.start()
        log.debug("[GameManager] Task worker started")
        self._prompt_worker = (
            prompt_worker
            if prompt_worker is not None
            else GameTaskWorker(stop_event=self._stop_event, name="GameManager-PromptWorker")
        )
        self._prompt_worker.start()

        # An evaluation arrives after the move row is already written, so the
        # row is backfilled from this callback rather than read at insert time.
        get_analysis_service().on_position_analysed(self._on_position_analysed)

    def _chess_board_to_state(self, chess_board: chess.Board = None) -> bytearray:
        """Convert chess board to piece presence state.

        Args:
            chess_board: Optional chess.Board. If None, uses current game state.

        Returns:
            bytearray: 64 bytes where 1 = piece present, 0 = empty.

        """
        if chess_board is None or chess_board is self.chess_board:
            return self._game_state.to_piece_presence_state()

        # For a different board (e.g., board_copy), compute directly
        state = bytearray(BOARD_SIZE)
        for square in range(BOARD_SIZE):
            piece = chess_board.piece_at(square)
            state[square] = 1 if piece is not None else 0
        return state

    def _uci_to_squares(self, uci_move: str):
        """Convert UCI move string to square indices."""
        if len(uci_move) < MIN_UCI_MOVE_LENGTH:
            return None, None
        from_square = ((ord(uci_move[1:2]) - ord("1")) * BOARD_WIDTH) + (
            ord(uci_move[0:1]) - ord("a")
        )
        to_square = ((ord(uci_move[3:4]) - ord("1")) * BOARD_WIDTH) + (
            ord(uci_move[2:3]) - ord("a")
        )
        return from_square, to_square

    def _switch_turn_with_event(self):
        """Trigger appropriate event callback and prompt current player.

        Called after a move is made or when resuming a game. Notifies
        the display layer of turn change and prompts the current player
        to make a move (important for engine/Lichess players).

        When a remote Bluetooth client is active (Millennium, Pegasus, etc.),
        the engine player is swapped with a HumanPlayer by ProtocolManager,
        so request_move() is still called (it's a no-op for human players).

        Ends an engine's wait after a takeback: whatever asks the side to move
        here, the engine is no longer waiting once it is asked.

        The side to move is not asked while the pieces are still being moved to
        show the move just played (``is_guiding_indicated_move``): its own
        move could not be made on the board yet. It is asked once they show it.
        """
        self._set_engine_wait(waiting=False)
        if self.event_callback is not None:
            if self.chess_board.turn == chess.WHITE:
                self.event_callback(EVENT_WHITE_TURN)
            else:
                self.event_callback(EVENT_BLACK_TURN)

        # Prompt the current player to move.
        # For human players, this is a no-op (they're always ready).
        # For engine/Lichess players, this triggers move computation.
        #
        # Skip when the game is over. A time forfeit (or resignation/draw
        # agreement) ends the game via an external result while the board stays
        # playable, so is_game_over -- not chess_board.is_game_over() -- is the
        # authoritative check. Without it, an engine opponent would be asked to
        # compute a reply for a finished game.
        if not self.is_guiding_indicated_move:
            self._request_move_from_side_to_move()

    def _request_move_from_side_to_move(self) -> None:
        if self._player_manager and not self._game_state.is_game_over:
            self._player_manager.request_move(self.chess_board)

    @property
    def is_guiding_indicated_move(self) -> bool:
        """Whether the pieces are being moved to show a move the game already played.

        An engine's, a remote opponent's or an app's move is played when it is
        indicated; correction then guides the pieces to it. Until they show it
        the side to move is not asked for its move.
        """
        return self.correction_mode.transcription is not None

    @property
    def engine_waits_after_takeback(self) -> bool:
        """Whether an engine is to move but was not asked, its reply having been taken back.

        A takeback asks no one to move, so the human can go on to take back
        their own move. The wait lasts until something asks the engine to move
        (``let_waiting_engine_move``, or any turn prompt), a further takeback
        leaves a human to move, or the board is reset to the opening.
        """
        return self._engine_waits_after_takeback

    def let_waiting_engine_move(self) -> bool:
        """Ask the waiting engine to move; False when no engine waits."""
        if not self._engine_waits_after_takeback:
            return False
        log.info("[GameManager] Letting the waiting engine move")
        self.led.off()
        self._switch_turn_with_event()
        return True

    def _set_engine_wait(self, *, waiting: bool) -> None:
        if waiting == self._engine_waits_after_takeback:
            return
        self._engine_waits_after_takeback = waiting
        callback = self.on_engine_wait if waiting else self.on_engine_wait_end
        if callback is not None:
            callback()

    def _note_engine_wait_after_takeback(self) -> None:
        """After a physical takeback, mark an engine's wait and light the human's next step.

        The engine waits when it is to move against a human. The human's own
        last move is lit backwards, from where the piece stands to where it
        came from, as the next takeback step, unless correction is guiding the
        pieces. Any other position after a takeback ends a wait.
        """
        waits = self._engine_to_move_against_a_human()
        self._set_engine_wait(waiting=waits)
        if waits and self.chess_board.move_stack and not self.correction_mode.is_active:
            last_move = self.chess_board.peek()
            self.led.from_to_hint(last_move.to_square, last_move.from_square, 0)

    def _engine_to_move_against_a_human(self) -> bool:
        if self._player_manager is None:
            return False
        to_move = self._player_manager.get_player(self.chess_board.turn)
        opponent = self._player_manager.get_player(not self.chess_board.turn)
        return to_move.player_type == PlayerType.ENGINE and opponent.player_type == PlayerType.HUMAN

    def _pgn_time_control(self) -> str:
        """The active control in PGN TimeControl format.

        Stored on the game record when the game is created so the exporter can
        emit [TimeControl] and can tell an untimed game (clock columns hold 0)
        from a game where both players flagged.
        """
        return pgn_time_control_tag(self._clock_service.time_control)

    def persist_live_clocks(self) -> None:
        """Save the clock's current remainders for the game in progress.

        The move row is written when a move completes. The side to move keeps
        counting after that, and those seconds used to exist only in the clock
        service, so a resume put that side back to the time their last move
        left them. A tick calls this. The write runs on the session's thread
        and reads the clock then, so it cannot store a remainder from before a
        move that has already been saved.
        """
        if self._live_clock_persist_pending:
            return
        if self.database_session is None or self.game_db_id < 0:
            return
        if not self._clock_service.timed_mode:
            return
        self._live_clock_persist_pending = True
        game_db_id = self.game_db_id

        def write() -> None:
            try:
                with database_write(self.database_session, "Saving the live clocks"):
                    white_seconds, black_seconds = self._clock_service.get_times()
                    update_live_clocks(
                        self.database_session, game_db_id, white_seconds, black_seconds
                    )
            finally:
                self._live_clock_persist_pending = False

        self._task_worker.submit(write)

    def _on_position_analysed(self, result) -> None:
        """Backfill the move row for a position whose analysis just finished.

        Registered with AnalysisService so the evaluation reaches the database
        keyed by the position it describes. Reading the current analysis score
        at insert time instead (the previous approach) recorded the *previous*
        ply's evaluation, because push_move only enqueues the search.

        Runs on the analysis worker thread, so the write is handed to the game
        task worker that owns the SQLAlchemy session -- a session must only be
        used on its owning thread.
        """
        if self.database_session is None or self.game_db_id < 0:
            return

        game_db_id = self.game_db_id

        def write():
            with database_write(self.database_session, "Saving a move's analysis"):
                update_move_analysis(self.database_session, game_db_id=game_db_id, result=result)

        self._task_worker.submit(write)

    def _update_game_result(self, result_string: str, termination: str, context: str = ""):
        """Update game result in database and trigger event callback."""
        # Only update database if game has been properly initialized
        # This prevents database operations with invalid game ID (game_db_id = -1) before start_new_game() is called
        if self.database_session is not None and self.game_db_id >= 0:
            with database_write(self.database_session, f"{context}: saving the game result"):
                updated = update_game_result(
                    self.database_session, self.game_db_id, result_string, termination
                )
                if updated:
                    log.info(
                        f"[GameManager.{context}] Updated game result in database: "
                        f"id={self.game_db_id}, result={result_string}, termination={termination}"
                    )
                else:
                    log.warning(
                        f"[GameManager.{context}] Game with id {self.game_db_id} not found in database. "
                        f"Result: {result_string}, termination: {termination}"
                    )
        elif self.database_session is not None:
            log.warning(
                f"[GameManager.{context}] Skipping database update: game not initialized (game_db_id={self.game_db_id}). Result: {result_string}, termination: {termination}"
            )
        # Notify game over observers via state (sets result and notifies)
        self._game_state.set_result(result_string, termination)

        # Cancel any in-flight engine computation so a move started before the
        # game ended (e.g. the engine was thinking when the opponent's flag fell)
        # is discarded rather than submitted onto a finished game.
        if self._player_manager is not None:
            self._player_manager.clear_pending_moves()

        if self.event_callback is not None:
            self.event_callback(termination)

    @property
    def game_db_id(self) -> int:
        """The current game's database id (-1 when no game is persisted yet)."""
        return self._game_db_id

    @game_db_id.setter
    def game_db_id(self, value: int) -> None:
        """Set the game id and mirror it into the broadcast side channel.

        Mirroring here (rather than at each assignment site) keeps the web live
        board's game id correct through every lifecycle transition -- creation on
        first move, reset, and abandonment -- from one place, so the live coach
        panel always addresses the game actually in view. A negative id (no active
        game) is broadcast as None. A changed id is also reported to
        ``on_game_id_changed``; every move re-assigns the same id, and those
        assignments are not reported.
        """
        changed = getattr(self, "_game_db_id", None) != value
        self._game_db_id = value
        set_current_game_id(value if value is not None and value >= 0 else None)
        if changed and self.on_game_id_changed is not None:
            self.on_game_id_changed(value)

    def _broadcast_game_state(self) -> None:
        """Broadcast current game state to web clients.

        Called after game end events (resignation, draw, flag) to ensure
        the web frontend is notified of the game over status.
        """
        from universalchess.services.chess_game import get_chess_game_service

        get_chess_game_service().broadcast_state()

    def _check_takeback(self) -> bool:
        """Check if a takeback is in progress by comparing board states.

        After each piece placement, checks if the current board state matches
        the position before the last move the pieces were meant to show. If it
        matches, executes the takeback. This handles all takeback scenarios
        regardless of piece placement order, whenever
        ``_physical_takeback_allowed`` permits one.

        A move indicated by an engine, a remote opponent or an app is in the
        game before the pieces show it (``_shown_board``). Until then the
        pieces stand where they stood before it, which is not a takeback of it;
        putting back the user's own move instead takes back both, as if the
        reply had never been played. That also reopens a game the reply ended.
        """
        if not self._physical_takeback_allowed():
            return False

        # Get current physical board state
        current_state = board.getChessState()
        if current_state is None or len(current_state) != BOARD_SIZE:
            log.warning(
                "[GameManager._check_takeback] Cannot check takeback: current board state is invalid"
            )
            return False

        # The shown board has a move to undo (checked above).
        before_last_shown = self._shown_board()
        unshown_plies = len(self.chess_board.move_stack) - len(before_last_shown.move_stack)
        before_last_shown.pop()
        previous_state = self._chess_board_to_state(before_last_shown)

        # Check if current board state matches previous state
        if ChessGameState.states_match(current_state, previous_state):
            log.info(
                "[GameManager._check_takeback] Takeback detected - board state matches previous state"
            )
            for _ in range(unshown_plies + 1):
                if not self._pop_one_takeback():
                    return False
            board.beep(board.SOUND_GENERAL, event_type="game_event")
            # Post-takeback validation uses low-priority queue to avoid blocking polling.
            # If the queue is busy, validation is skipped - the takeback was already
            # validated by comparing current state to previous state before executing it.
            self._guide_physical_board_after_takeback()
            self._note_engine_wait_after_takeback()
            return True

        return False

    def _physical_takeback_allowed(self) -> bool:
        """Whether putting the pieces back to the previous position may undo a move.

        Not when nothing listens for a takeback or there is no move to undo.
        Not when a player cannot take back: Lichess does not accept a takeback
        from an external board, so popping there left the board a ply behind
        the server. Not while the pieces are being set up for a game that was
        just loaded: setting up 1.e4 e5 2.Nf3 in order passes through the
        position after 1.e4 e5, which is a step of the setup, not an undo.
        Not when the only move is one the pieces are still being moved to show.
        """
        if self.takeback_callback is None or len(self._shown_board().move_stack) == 0:
            return False
        if self._player_manager is not None and not self._player_manager.supports_takeback:
            return False
        return not (self.correction_mode.is_active and self.correction_mode.is_setup)

    def _shown_board(self) -> chess.Board:
        """Return a copy of the game without the move the pieces are still being moved to show."""
        shown = self.chess_board.copy()
        if self.is_guiding_indicated_move:
            shown.pop()
        return shown

    def _pop_one_takeback(self) -> bool:
        """Undo the last move in game state, the database, and via takeback_callback.

        Shared by the physical one-move takeback and takeback_to_ply. Does not
        beep or enter correction -- those happen once after the last pop.
        Ends the guidance toward a move the pieces were still following: that
        move, or the one before it, is the one being undone.

        Returns:
            True if a move was popped, False if the stack was empty.

        """
        if len(self.chess_board.move_stack) == 0:
            return False

        self.led.off()
        self.move_state.reset()
        if self.is_guiding_indicated_move:
            self.correction_mode.exit()

        # Remove last move from database and clear any recorded game result.
        # Taking back the deciding move means the game is no longer over, so
        # a stale result/termination must not survive to make a resumed game
        # wrongly reappear as finished (see clear_game_result).
        if self.database_session is not None:
            with database_write(self.database_session, "Taking back the last move"):
                delete_last_move(self.database_session)
                clear_game_result(self.database_session, self.game_db_id)

        game_was_over = self._game_state.is_game_over
        self._game_state.pop_move()
        if game_was_over and not self._game_state.is_game_over:
            self._restart_clock_for_reopened_game()
        if self.takeback_callback is not None:
            self.takeback_callback()
        return True

    def _restart_clock_for_reopened_game(self) -> None:
        """Run a timed clock again once a takeback has undone the move that ended the game.

        The app stops the clock when the game ends and starts it only on a
        game's first turn, so without this a reopened timed game was played on
        with neither side's time running. A connected app keeps the clock
        during its session, so it is left to the app.
        """
        if not self._clock_service.timed_mode or self._clock_service.kept_by_app:
            return
        self._clock_service.start()
        if self.on_clock_started is not None:
            self.on_clock_started()

    def _guide_physical_board_after_takeback(self) -> None:
        """Correct the pieces toward the truncated game, or end a correction they satisfy.

        Reviewing a move list does not move the pieces, so taking back to an
        earlier ply always leaves the board showing the discarded tail unless
        the user already replaced them (the physical one-move takeback path).

        A physical takeback begins by lifting the piece that just moved, which
        the side to move cannot move, so that lift enters correction. Once the
        pieces match the truncated game that correction is over; left on, the
        next lift by the side to move was guided as a misplaced piece. It ends
        without resuming play: a takeback asks no one to move, so an engine
        whose reply was taken back waits while the human takes back their own.
        """
        current = board.getChessStateLowPriority()
        if current is None:
            return
        expected_state = self._chess_board_to_state(self.chess_board)
        if expected_state is None:
            return
        if not ChessGameState.states_match(current, expected_state):
            log.info("[GameManager] Board state incorrect after takeback, entering correction mode")
            self._enter_correction_mode()
            self._provide_correction_guidance(current, expected_state)
        elif self.correction_mode.is_active:
            log.info("[GameManager] Pieces match the game after takeback, exiting correction mode")
            self._exit_correction_mode(resume_play=False)

    def sync_move_count(self, remaining_plies: int) -> int:
        """Pop until the live game has ``remaining_plies`` half-moves.

        ``0`` is the opening. A remote takeback (Lichess) streams the shortened
        move list; this is the board matching that count. Returns the number of
        half-moves popped.
        """
        remaining_plies = max(0, int(remaining_plies))
        current_plies = len(self.chess_board.move_stack)
        if remaining_plies >= current_plies:
            return 0

        popped = 0
        while len(self.chess_board.move_stack) > remaining_plies:
            if not self._pop_one_takeback():
                break
            popped += 1

        if popped == 0:
            return 0

        board.beep(board.SOUND_GENERAL, event_type="game_event")
        self._guide_physical_board_after_takeback()
        return popped

    def apply_uci_history(self, ucis: Sequence[str]) -> int:
        """Push already-played UCIs and guide the pieces to that position.

        Joining a remote game in progress streams every ply at once. Those
        plies are not a single forced move from the opening: they must land
        on the logical board, then correction mode asks for the setup, the
        same way resume does for a saved game. Returns how many plies were
        applied. A later ply that is illegal against the position so far
        stops the replay rather than pushing a fabricated continuation.

        The clock counters are baselined after the pushes so the first turn
        event does not credit an increment for every replayed ply.
        """
        applied = 0
        for uci in ucis:
            try:
                self._game_state.push_uci(uci)
            except ValueError as e:
                log.warning(
                    f"[GameManager] Catch-up stopped at {uci!r} after {applied} half-move(s): {e}"
                )
                break
            applied += 1
        if applied == 0:
            return 0

        self._clock_service.sync_move_counters_to_position()
        current = board.getChessState()
        expected_state = self._chess_board_to_state(self.chess_board)
        if expected_state is None:
            return applied
        if current is None:
            log.warning(
                "[GameManager] Physical board unread; entering correction for "
                f"{self.chess_board.fen()}"
            )
            self._enter_correction_mode(is_setup=True)
            return applied
        if ChessGameState.states_match(current, expected_state):
            log.info("[GameManager] Physical board matches caught-up position")
            self._switch_turn_with_event()
            return applied
        log.info(
            "[GameManager] Physical board does not match caught-up position, "
            "entering correction mode"
        )
        board.beep(board.SOUND_GENERAL, event_type="game_event")
        self.guide_pieces_to_loaded_game(current, expected_state)
        return applied

    def guide_pieces_to_loaded_game(
        self, current_state: bytearray, expected_state: bytearray
    ) -> None:
        """Enter correction to set the pieces up for a game that was just loaded.

        Used by resume, remote catch-up, and Positions when the pieces do not
        already stand in the loaded position. The correction is marked as
        setup, so no placement is read as a takeback until the pieces first
        match the game (see ``_check_takeback``).
        """
        self._enter_correction_mode(is_setup=True)
        self._provide_correction_guidance(current_state, expected_state)

    def continue_loaded_game(self) -> None:
        """Ask the side to move in a game that was just loaded to play.

        Used by resume once the pieces stand in the loaded position; when they
        do not, ``guide_pieces_to_loaded_game`` sets them up and play continues
        when that correction ends.
        """
        self._switch_turn_with_event()

    def continue_loaded_game_on_web_board(self) -> None:
        """Continue a loaded game played on the website board, then ask the side to move.

        Arms web-move mode, since such a game never moved the pieces: the
        physical board is not checked against the position until one of its
        pieces is touched.
        """
        self._web_move_mode = True
        self._switch_turn_with_event()

    def takeback_to_ply(self, target_ply: int) -> int:
        """Undo every move after ``target_ply`` so that ply becomes the live tip.

        ``target_ply`` is 1-based, the same index the analysis widget uses for a
        highlighted move. The highlighted move stays; later half-moves are
        popped. Returns the number of half-moves undone. Returns 0 when there
        is nothing to undo (already at the tip, or the ply was never played).

        The physical board is not moved by review, so correction mode runs after
        a successful truncation unless the pieces already match.
        """
        current_plies = len(self.chess_board.move_stack)
        if target_ply < 1 or target_ply >= current_plies:
            return 0
        return self.sync_move_count(target_ply)

    def set_pending_hint(self, from_square: int, to_square: int):
        """Set a pending hint move to be shown after correction mode exits.

        Used by position loading to defer hint display until the board
        is correctly set up.

        Args:
            from_square: Source square index (0-63)
            to_square: Destination square index (0-63)

        """
        self._pending_hint_squares = (from_square, to_square)
        log.debug(
            f"[GameManager.set_pending_hint] Stored hint: {chess.square_name(from_square)} -> {chess.square_name(to_square)}"
        )

    def clear_pending_hint(self):
        """Clear any pending hint move."""
        if self._pending_hint_squares is not None:
            log.debug("[GameManager.clear_pending_hint] Cleared pending hint")
            self._pending_hint_squares = None

    def _enter_correction_mode(self, *, is_setup: bool = False):
        """Enter correction mode to guide user in fixing board state.

        Uses logical chess board state (self.chess_board) as the authority.
        The physical board must conform to the logical board state.

        Runs during a remote-app session too: the game holds only moves the
        app played or accepted, so pieces that disagree with it are a move the
        app never made. While correcting, this manager's LEDs are live and the
        emulators hold the app's lights (``is_guiding_physical_board``).

        ``is_setup`` marks guidance to a game that was just loaded (see
        ``guide_pieces_to_loaded_game``).
        """
        self.correction_mode.enter(is_setup=is_setup)
        self._board_guidance_count += 1
        log.warning(
            f"[GameManager._enter_correction_mode] Entered correction mode - physical board must match logical board (FEN: {self.chess_board.fen()})"
        )

    def _exit_correction_mode(self, *, resume_play: bool = True):
        """Exit correction mode and optionally resume normal game flow.

        If a pending hint move was set (from position loading), it is shown
        on the LEDs after correction mode exits. ``resume_play`` is False when
        the board is about to reset: firing a turn event here asked the engine
        to move in the leftover position.
        """
        # Turn off correction LEDs while still correcting: during a session the
        # LED callbacks go quiet the moment correction ends.
        self.led.off()
        self.correction_mode.exit()
        log.warning("[GameManager._exit_correction_mode] Exited correction mode")
        # The pieces match the game again: during a session the app regains the
        # board and the emulators repaint its lights (board_guidance_count), so
        # everything below writes no LEDs.
        self._resyncing_physical_board = False

        # Reset move state variables
        self.move_state.source_square = INVALID_SQUARE
        self.move_state.legal_destination_squares = []
        self.move_state.opponent_source_square = INVALID_SQUARE

        # Check if position is already terminal (checkmate, stalemate, insufficient material)
        # This can happen when loading a position that's already game-over
        outcome = self.chess_board.outcome(claim_draw=True)
        if outcome is not None:
            result_string = str(self.chess_board.result())
            termination = str(outcome.termination).replace("Termination.", "")
            log.info(
                f"[GameManager._exit_correction_mode] Position is terminal: {termination} ({result_string})"
            )
            # Clear any pending hints since game is over
            self._pending_hint_squares = None
            # Notify via callback
            if self.on_terminal_position:
                self.on_terminal_position(result_string, termination)
            return

        # Apply pending hint move if set (from position loading)
        if self._pending_hint_squares is not None:
            from_sq, to_sq = self._pending_hint_squares
            self.led.from_to_hint(from_sq, to_sq, repeat=0)
            log.info(
                f"[GameManager._exit_correction_mode] Showing hint LEDs: {chess.square_name(from_sq)} -> {chess.square_name(to_sq)}"
            )
            # Clear the hint after showing it once
            self._pending_hint_squares = None
        elif resume_play:
            # No pending hint - trigger turn event so engine can move
            # if it's the engine's turn. This handles resuming games where the engine
            # needs to make a move after the board is corrected.
            self._switch_turn_with_event()

        # Notify current player that correction mode exited so they can restore
        # their UI state (status messages, LED hints for piece selection, etc.)
        if self._player_manager:
            current_player = self._player_manager.get_current_player(self.chess_board)
            if current_player:
                current_player.on_correction_mode_exit()

        # Check/threat indicators are now handled automatically by ChessGameState
        # observers when push_move is called, so no explicit call needed here

    def _provide_correction_guidance(self, current_state, expected_state):
        """Provide LED guidance to correct misplaced pieces using Hungarian algorithm.

        While the pieces follow an indicated move, ``expected_state`` (the game
        with that move made) is not where they are going piece by piece: the
        move is guided step by step instead, after any piece off it.
        """
        if self.is_guiding_indicated_move:
            self._guide_transcription(current_state)
            return
        provide_correction_guidance(
            led=self.led,
            chess_board=self.chess_board,
            current_state=current_state,
            expected_state=expected_state,
            get_linear_sum_assignment_fn=_get_linear_sum_assignment,
            on_kings_in_center=self.on_kings_in_center,
            on_kings_in_center_detected=self._on_kings_in_center_detected,
        )

    def _guide_transcription(self, current_state) -> None:
        provide_transcription_guidance(
            led=self.led,
            chess_board=self.chess_board,
            transcription=self.correction_mode.transcription,
            current_state=current_state,
            get_linear_sum_assignment_fn=_get_linear_sum_assignment,
            on_kings_in_center=self.on_kings_in_center,
            on_kings_in_center_detected=self._on_kings_in_center_detected,
        )

    def _on_kings_in_center_detected(self) -> None:
        self._exit_correction_mode()
        self.led.off()
        self.move_state.reset()
        self._kings_in_center_menu_active = True
        self.on_kings_in_center()

    def _complete_transcription(self) -> None:
        """End correction once the pieces show the indicated move, then ask the side to move.

        One confirmation sound, and a flash where the move's last piece landed,
        as for a move made by hand. The move was already played, so nothing is
        played or announced here (``_exit_correction_mode`` would report a
        finished game a second time).
        """
        transcription = self.correction_mode.transcription
        log.info(f"[GameManager] The pieces show {transcription.move.uci()}")
        mark_move_made(board, self.move_made_led, transcription.last_landing)
        self.correction_mode.exit()
        self._resyncing_physical_board = False
        self.move_state.source_square = INVALID_SQUARE
        self.move_state.legal_destination_squares = []
        self._request_move_from_side_to_move()
        if self._player_manager:
            self._player_manager.get_current_player(self.chess_board).on_correction_mode_exit()

    def _handle_field_event_in_correction_mode(self, piece_event: int, field: int):
        """Handle field events during correction mode.

        Validates physical board against logical board (self.chess_board).
        The logical board is the authority - physical board must conform to it.
        While the pieces follow an indicated move, they are guided along it
        (``handle_field_event_in_transcription``).

        Note: When sliding pieces, sensors may briefly show incorrect states.
        A small delay allows sensors to settle before polling board state.
        """
        if self.is_guiding_indicated_move:
            handle_field_event_in_transcription(
                piece_event=piece_event,
                field=field,
                correction_mode=self.correction_mode,
                board_module=board,
                reset_game_fn=self.start_new_game,
                complete_fn=self._complete_transcription,
                guide_fn=self._guide_transcription,
                game_is_over=self._game_state.is_game_over,
            )
            return
        handle_field_event_in_correction_mode(
            piece_event=piece_event,
            board_module=board,
            board_size=BOARD_SIZE,
            chess_board=self.chess_board,
            chess_board_to_state_fn=self._chess_board_to_state,
            reset_game_fn=self.start_new_game,
            exit_correction_mode_fn=self._exit_correction_mode,
            provide_correction_guidance_fn=self._provide_correction_guidance,
            game_is_over=self._game_state.is_game_over,
            allow_matching_continue=self._matching_start_is_remote_catch_up(),
        )

    def _handle_king_lift_resign(self, field: int):
        """Handle king-lift resign detection.

        If a player's king is lifted, starts a 3-second timer. If the king is held
        off the board for 3 seconds, shows the resign menu for that color.

        This is a board-level UI feature, separate from move formation.

        Args:
            field: The square where a piece was lifted.

        """
        piece_at_field = self.chess_board.piece_at(field)
        if piece_at_field is not None and piece_at_field.piece_type == chess.KING:
            king_color = piece_at_field.color

            # Check if this player can be resigned via the board
            can_resign_this_king = True
            if self._player_manager:
                player = self._player_manager.get_player(king_color)
                can_resign_this_king = player.can_resign()

            if can_resign_this_king:
                # Cancel any existing timer and start a new one
                self.move_state.forget_king_lift()
                self.move_state.king_lifted_square = field
                self.move_state.king_lifted_color = king_color

                # Start 3-second timer for resign menu
                def _king_lift_timeout():
                    log.info(
                        f"[GameManager] King held off board for 3 seconds - showing resign menu for {'White' if king_color == chess.WHITE else 'Black'}"
                    )
                    self._king_lift_resign_menu_active = True
                    if self.on_king_lift_resign:
                        self.on_king_lift_resign(king_color)

                self.move_state.king_lift_timer = threading.Timer(3.0, _king_lift_timeout)
                self.move_state.king_lift_timer.daemon = True
                self.move_state.king_lift_timer.start()
                log.debug(
                    f"[GameManager._handle_king_lift_resign] King lifted from {chess.square_name(field)}, started 3-second resign timer"
                )

    def _enqueue_post_move_tasks(
        self,
        move_uci: str,
        fen_before_move: str,
        fen_after_move: str,
        is_first_move: bool,
        game_ended: bool,
        result_string: str,
        termination: str,
    ):
        """Queue post-move tasks for async execution in order.

        All tasks are executed sequentially in a background thread to ensure
        proper ordering while not blocking the main game loop.

        Note: Board feedback (beep + LED) is sent IMMEDIATELY in _execute_move
        before this method is called, ensuring minimum latency for user feedback.

        Task order:
        1. Database operations - persist the move
        2. FEN log write
        3. Move callback (display update, emulator forwarding)
        4. Physical board validation (low priority - yields to polling commands)
        5. Game end handling (if applicable)

        Physical board validation uses getChessStateLowPriority() which yields
        to polling commands. If the board is busy with piece detection, validation
        is skipped - which is acceptable since moves are validated logically.
        """
        # Read here, synchronously, rather than inside execute_tasks: the queued
        # task runs behind board validation and engine work, and a takeback or a
        # further move can land before it does, so reading there would attach a
        # different move's duration to this row.
        move_duration_ms = self._game_state.last_move_duration_ms
        # Captured now. The task runs later, after a physical piece event may
        # have cleared web-move mode, and resume must see how THIS move was played.
        web_play = self._web_move_mode
        # Captured now too: an indicated reply can be played before the task
        # runs, and a seat deciding from the board whose move this was (Lichess
        # posts only its user's moves) must see the board this move left.
        board_after_move = self.chess_board.copy()

        def execute_tasks():
            # 1. Database operations
            if self.database_session is not None:
                with database_write(self.database_session, "Saving the move"):
                    white_clock, black_clock = self._clock_service.get_times()
                    # Normally None: the search for this position is still
                    # running and will backfill the row when it finishes.
                    # Only already-completed analysis is written inline, for
                    # the case where the search won the race against this
                    # task.
                    analysis = get_analysis_service().get_position_analysis(fen_after_move)
                    new_game_db_id, _committed = persist_move_and_maybe_create_game(
                        session=self.database_session,
                        is_first_move=is_first_move,
                        current_game_db_id=self.game_db_id,
                        source_file=self.source_file,
                        game_info=self.game_info,
                        fen_before_move=fen_before_move,
                        move_uci=move_uci,
                        fen_after_move=fen_after_move,
                        white_clock=white_clock,
                        black_clock=black_clock,
                        move_duration_ms=move_duration_ms,
                        time_control=self._pgn_time_control(),
                        analysis=analysis,
                        chess960=self._game_state.chess960,
                        web_play=web_play,
                        practice=self._practice,
                    )
                    self.game_db_id = new_game_db_id

            # Note: _game_state.push_move() in _execute_move already notified observers

            # 3. Move callback (updates display, forwards to emulators)
            if self.move_callback is not None:
                try:
                    self.move_callback(move_uci, board_after_move)
                except Exception:
                    # Application code: the board check and game end below still run.
                    log.exception("[GameManager.async] Error in move callback")

            # Check/threat detection is now automatic via ChessGameState observers
            # when push_move is called - no explicit call needed here

            # 4. Physical board validation (low priority - yields to polling)
            # Uses low-priority queue so validation doesn't delay piece event detection.
            # If the queue is busy with polling, validation is skipped - which is fine
            # since the chess engine already validates moves logically.
            #
            # Skip while a castling rook-follow is pending: the king's two-square
            # move is applied but the rook has not yet been physically moved, so the
            # physical board legitimately lags the logical board. field_events handles
            # that follow-up; validating here would spuriously enter correction mode.
            #
            # Also skip in web-move mode: a move played from the web leaves the
            # physical pieces where they are on purpose, so validating the board
            # would always mismatch and enter correction mode. The next physical
            # piece event disarms web-move mode (see receive_field) and restores
            # normal validation.
            #
            # Skip while a remote chess app is connected: that app owns the
            # live game, and a lagged occupancy scan would enter correction
            # after every accepted move.
            #
            # Skip while the pieces follow an indicated move: they lag the game
            # on purpose, and correction is already guiding them along it.
            if (
                self.move_state.castling_rook_pending is None
                and not self._web_move_mode
                and not self._remote_app_session
                and not self.is_guiding_indicated_move
            ):
                validate_physical_board_after_move(
                    board_module=board,
                    move_uci=move_uci,
                    chess_board=self.chess_board,
                    chess_board_to_state_fn=self._chess_board_to_state,
                    enter_correction_mode_fn=self._enter_correction_mode,
                    provide_correction_guidance_fn=self._provide_correction_guidance,
                )

            # 5. Game end handling
            if game_ended:
                handle_game_end(
                    board_module=board,
                    result_string=result_string,
                    termination=termination,
                    update_game_result_fn=self._update_game_result,
                    context="_execute_move",
                )

        # Add task to queue - worker thread will execute in order
        self._task_worker.submit(execute_tasks)

    def receive_field(self, piece_event: int, field: int, time_in_seconds: float):
        """Handle field events (piece lift/place).

        If the game thread is not yet ready, events are queued and will be
        replayed when the thread becomes ready.

        A physical piece event ends web-move mode: touching a real piece hands
        control back to the board, so normal behavior (including correction mode
        when the physical board no longer matches the logical board after remote
        play) resumes for this and every subsequent event.

        With a chess app connected, the session would otherwise suppress that
        correction, so the pieces are compared with the game here and a
        mismatch starts the resync (see _begin_physical_resync).
        """
        if self._web_move_mode:
            log.info("[GameManager.receive_field] Physical piece activity - exiting web-move mode")
            self._web_move_mode = False
            if self._remote_app_session:
                self._begin_physical_resync()

        # Queue events if not ready
        with self._ready_lock:
            if not self._is_ready:
                log.info(
                    f"[GameManager.receive_field] Not ready, queuing event: piece_event={piece_event}, field={field}"
                )
                self._pending_field_events.append((piece_event, field, time_in_seconds))
                return

        self._process_field_event(piece_event, field, time_in_seconds)

    def _begin_physical_resync(self) -> None:
        """Enter correction for pieces left behind by web play during an app session.

        Correction runs as in local play, with its LEDs, until the pieces match
        the game; meanwhile the app is shown no physical events. A board the user
        mirrored by hand needs no correction. Unreadable occupancy starts nothing:
        without it there is no mismatch to guide.

        Home ranks mean the app started a new game: align the shadow to start
        instead of guiding back to the leftover midgame (see
        ``_align_physical_board_after_app_authority``).
        """
        self._align_physical_board_after_app_authority(reason="web-play resync")

    def _align_physical_board_after_app_authority(self, *, reason: str) -> None:
        """After the app stops owning the pieces, match UC to occupancy.

        Matching occupancy needs nothing. Home ranks mean a new opening (HIARCS
        new game, or pieces already rebuilt): reset the shadow instead of
        entering correction toward a leftover midgame -- that correction kept
        the Centaur off the opening the pieces already showed. Any other
        mismatch enters correction as before.
        """
        current_state = board.getChessState()
        expected_state = self._chess_board_to_state(self.chess_board)
        if current_state is None or expected_state is None:
            return
        if ChessGameState.states_match(current_state, expected_state):
            return
        if is_starting_position_state(
            current_state=current_state,
            board_size=BOARD_SIZE,
        ):
            log.info(
                f"[GameManager] Physical board at start after {reason} - "
                "resetting to the opening instead of midgame correction"
            )
            self._resyncing_physical_board = False
            self.start_new_game()
            return
        log.info(
            f"[GameManager] Pieces disagree with the game after {reason} - "
            "correcting before play continues"
        )
        if self._remote_app_session:
            self._resyncing_physical_board = True
        board.beep(board.SOUND_WRONG_MOVE, event_type="error")
        self._enter_correction_mode()
        self._provide_correction_guidance(current_state, expected_state)

    def _process_field_event(self, piece_event: int, field: int, time_in_seconds: float):
        with self._game_lock:
            process_field_event(self._field_event_context(), piece_event, field, time_in_seconds)

    def _field_event_context(self) -> FieldEventContext:
        return FieldEventContext(
            chess_board=self.chess_board,
            move_state=self.move_state,
            correction_mode=self.correction_mode,
            player_manager=self._player_manager,
            board_module=board,
            led=self.led,
            event_callback=self.event_callback,
            enter_correction_mode_fn=self._enter_correction_mode,
            provide_correction_guidance_fn=self._provide_correction_guidance,
            handle_field_event_in_correction_mode_fn=self._handle_field_event_in_correction_mode,
            handle_piece_event_without_player_fn=self._handle_piece_event_without_player,
            on_piece_event_fn=self._player_manager.on_piece_event
            if self._player_manager
            else (lambda *_: None),
            on_player_move_fn=self._on_player_move,
            handle_king_lift_resign_fn=self._handle_king_lift_resign,
            check_takeback_fn=self._check_takeback,
            get_kings_in_center_menu_active_fn=lambda: self._kings_in_center_menu_active,
            set_kings_in_center_menu_active_fn=lambda v: setattr(
                self, "_kings_in_center_menu_active", v
            ),
            on_kings_in_center_cancel_fn=self.on_kings_in_center_cancel,
            get_king_lift_resign_menu_active_fn=lambda: self._king_lift_resign_menu_active,
            set_king_lift_resign_menu_active_fn=lambda v: setattr(
                self, "_king_lift_resign_menu_active", v
            ),
            on_king_lift_resign_cancel_fn=self.on_king_lift_resign_cancel,
            chess_board_to_state_fn=self._chess_board_to_state,
            setup_mode_active_fn=lambda: self._setup_mode_active,
            physical_takeback_allowed_fn=self._physical_takeback_allowed,
            seat_app_against_users_opening_fn=self._seat_app_against_users_opening,
        )

    def _handle_piece_event_without_player(self, field: int) -> None:
        """Handle piece events when no player is active.

        Used during setup or when no game is in progress.
        Checks for starting position or board matching current game state.

        Args:
            field: The square where the piece was placed.

        """
        current_state = board.getChessState()
        expected_state = self._chess_board_to_state(self.chess_board)

        # Board catching up to a live start (Lichess connected before the pieces
        # were set) must not look like a new game.
        start_action = interpret_physical_start(
            current_state=current_state,
            board_size=BOARD_SIZE,
            expected_logical_state=expected_state,
            game_is_over=self._game_state.is_game_over,
            allow_matching_continue=self._matching_start_is_remote_catch_up(),
        )
        if start_action == "continue":
            log.info(
                "[GameManager._handle_piece_event_without_player] "
                "Starting setup matches the live game"
            )
            self.led.off()
            return
        if start_action == "new_game":
            log.info("[GameManager._handle_piece_event_without_player] Starting position detected")
            self.start_new_game()
            return

        if expected_state is not None and current_state is not None:
            if ChessGameState.states_match(current_state, expected_state):
                log.debug(
                    "[GameManager._handle_piece_event_without_player] Board matches game state"
                )
                self.led.off()
                return

        # Board doesn't match - enter correction mode
        log.debug(
            f"[GameManager._handle_piece_event_without_player] Board mismatch on {chess.square_name(field)}"
        )
        # Don't beep or enter correction for minor movements during setup

    def receive_key(self, key_pressed):
        """Handle key press events.

        GameManager handles game-related key logic:
        - BACK during game: Shows resign/draw menu, only passes through if user chooses to exit
        - BACK during a remote seek / connected splash (no moves yet): same
          in-game handler (cancel seek or abort menu)
        - BACK with no local game: Passes through to external callback (caller handles exit)
        - BACK after game over: Passes through to external callback (return to menu)
        - Other keys: Passed through to external callback

        Args:
            key_pressed: Key that was pressed (board.Key enum value)

        """
        # Handle BACK key - notify DisplayManager if game in progress
        if key_pressed == board.Key.BACK:
            if self._game_state.is_game_over:
                # Game is over - pass through to external callback for exit handling
                log.info(
                    "[GameManager] BACK pressed after game over - passing to external callback"
                )
            elif self._game_state.is_game_in_progress or self._back_owned_by_remote_session():
                log.info("[GameManager] BACK pressed during game - notifying display controller")
                if self.on_back_pressed:
                    self.on_back_pressed()
                    return
                # Handler not wired yet (LichessPlayer.start still authenticating).
                # Pass through so the caller can cancel; _start_game_mode must
                # tolerate protocol_manager becoming None.
            else:
                # No game in progress - pass through to external callback for exit handling
                log.info(
                    "[GameManager] BACK pressed - no game in progress, passing to external callback"
                )

        # Pass other keys (and BACK when no game) to external callback
        if self.key_callback is not None:
            self.key_callback(key_pressed)

    def _back_owned_by_remote_session(self) -> bool:
        """True when a remote player owns BACK before the first move.

        is_game_in_progress is ply > 0. A Lichess seek (and the connected
        splash) has no moves, but BACK must cancel the seek or open abort,
        not fall through as 'no game'.
        """
        pm = self._player_manager
        return pm is not None and pm.requires_rebuild_on_new_game

    def _matching_start_is_remote_catch_up(self) -> bool:
        """True when matching home ranks are board catch-up, not a new game.

        A Lichess (or other rebuild-on-new-game) session can be live at ply 0
        before the pieces are set. Completing start then must not abandon.
        Local games at start (takeback, or never moved) still reset.
        """
        return self._back_owned_by_remote_session()

    def set_player_manager(self, player_manager) -> None:
        """Set the player manager for this game.

        The PlayerManager handles both white and black players and provides
        the interface for querying player capabilities and requesting moves.

        Wires up the move callback so players submit moves to GameManager.

        Args:
            player_manager: The PlayerManager instance managing both players.

        """
        from universalchess.players import PlayerManager

        if not isinstance(player_manager, PlayerManager):
            raise TypeError("player_manager must be a PlayerManager instance")

        self._player_manager = player_manager

        # Wire move callback - all players submit moves through this
        player_manager.set_move_callback(self._on_player_move)

        # Wire error callback - players report errors like place-without-lift
        player_manager.set_error_callback(self._on_player_error)

        # An engine's, remote opponent's or app's move is played when indicated
        player_manager.set_indicated_move_callback(self.apply_indicated_move)

        # Set initial game_info with player names
        # This ensures games are recorded with proper player names (engine names, etc.)
        # Lichess games will update this later with actual player usernames
        white_name = player_manager.white_player.name
        black_name = player_manager.black_player.name
        self.game_info = {
            "event": "",
            "site": "",
            "round": "",
            "white": white_name,
            "black": black_name,
        }

        # Update PlayersState for UI
        from universalchess.state.players import get_players_state

        players_state = get_players_state()
        players_state.set_player_names(white_name, black_name)

        log.info(
            f"[GameManager] Player manager set: White={white_name} "
            f"({player_manager.white_player.player_type.name}), "
            f"Black={black_name} "
            f"({player_manager.black_player.player_type.name})"
        )

    @property
    def player_manager(self):
        """Get the player manager for this game."""
        return self._player_manager

    @property
    def is_game_over(self) -> bool:
        """Whether the game has ended, including by resignation, agreement, or flag.

        chess_board.is_game_over() sees only terminal positions; a result
        recorded without one leaves the board playable, so callers deciding
        whether to prompt a player must use this.
        """
        return self._game_state.is_game_over

    def set_led_callbacks(self, led_callbacks: LedCallbacks) -> None:
        """Set the LED callbacks for this game.

        All LED operations should go through these callbacks for consistent
        speed and intensity settings.

        Args:
            led_callbacks: LedCallbacks instance with LED control functions.

        """
        self._led = led_callbacks
        log.info("[GameManager] LED callbacks set")

    @property
    def led(self) -> LedCallbacks:
        """Get LED callbacks. Must be set before use.

        While a remote chess app is connected, GameManager must not write
        LEDs (including off, which would blank the app's lights). The
        emulator still drives board.led* from app packets. Correction is the
        exception: its guidance must reach the board. So is the flash marking
        a move made on the board (``move_made_led``).
        """
        if self._remote_app_session and not self.is_guiding_physical_board:
            return NOOP_LED_CALLBACKS
        return self.move_made_led

    @property
    def move_made_led(self) -> LedCallbacks:
        """LED callbacks for the flash marking a move made on the board, in every mode.

        During an app session the flash is written as outside one, so the
        user's move is marked as the app's is when its pieces are moved. It is
        written as the move is made, before the app hears of it, so it blanks
        none of the app's lights. The app's echo of the move is not painted
        over it (``indicate_app_move``).
        """
        if self._led is None:
            raise RuntimeError(
                "LED callbacks not set. Call set_led_callbacks() before starting game."
            )
        return self._led

    @property
    def is_guiding_physical_board(self) -> bool:
        """Whether correction guidance owns the board LEDs during an app session.

        True while correcting, or while the pieces are being put back after web
        play. Emulators hold the app's LED commands meanwhile and paint the
        latest once this turns False. Always False outside a session.
        """
        return self._remote_app_session and (
            self.correction_mode.is_active or self._resyncing_physical_board
        )

    @property
    def board_guidance_count(self) -> int:
        """How many times correction guidance has started on this manager.

        Guidance can begin after an app's lights were painted (its reply to a
        castle finds the rook still on h1) and covers them. Emulators compare
        this count with the one seen at their last paint and repaint the app's
        latest lights once guidance ends; apps send a steady indication once.
        """
        return self._board_guidance_count

    @property
    def is_withholding_physical_board(self) -> bool:
        """Whether physical piece events must be kept from the connected app.

        True while the pieces are being put back after web play, and, during a
        session, while they are moved to show a move the game already played
        (the app's own, ``is_guiding_indicated_move``). The app's board is the
        game's position, told to it when the move was played; moving the
        pieces after it is not a move.
        """
        return self._resyncing_physical_board or (
            self._remote_app_session and self.is_guiding_indicated_move
        )

    def reported_occupancy(self):
        """Occupancy (chess order, 0=a1) of the board that currently leads.

        While the web board leads, or the physical events are withheld
        (``is_withholding_physical_board``), that is the game position: the
        physical pieces lag it on purpose and reporting them would tell an app
        the moves it was told of were taken back. Otherwise it is the physical
        board.
        """
        if self._web_move_mode or self.is_withholding_physical_board:
            return self._chess_board_to_state(self.chess_board)
        return self._physical_occupancy()

    def _physical_occupancy(self) -> Sequence[int] | None:
        """Read the physical board's occupancy (chess order); None when it cannot be read.

        A board with no controller (and tests without one) has no bus and
        raises AttributeError; a failed poll returns None.
        """
        try:
            return board.getChessState()
        except AttributeError:
            return None

    def set_remote_app_color(self, color: chess.Color | None) -> None:
        """Record the colour the connected app plays, or None when unknown."""
        self._remote_app_color = color

    @property
    def is_remote_app_session(self) -> bool:
        """Whether a Pegasus/Millennium/Chessnut app currently owns the live game."""
        return self._remote_app_session

    def set_remote_app_session(self, active: bool) -> None:
        """Start or end a remote chess-app session.

        While active, the game follows the session: the user's legal moves,
        and on the app's seat only the move the app lit. The UC clock is
        paused and GameManager LED callbacks no-op outside correction; the
        connected app owns clock, rules display, and lights. Correction still
        runs for pieces that disagree with the game.

        On enter and exit, one ``ledsOff`` clears leftover UC or app lights.
        On exit, if the physical occupancy no longer matches the shadow
        board, correction mode starts so local take-over has an authority.

        This manager is the only owner of the clock across a session. On exit
        the clock's move counters are re-baselined to the shadow position
        before it resumes: the turn handler credits no increment while the app
        plays, so without the baseline the first local turn would credit one
        increment for every session move. Only a timed clock in an unfinished
        game resumes, because resume() on a stopped clock starts it.

        The clock is also marked as kept by the app for the session. No
        supported protocol carries the app's clock, so the e-paper and the web
        show that the clock is on the app instead of the paused board times.
        """
        active = bool(active)
        if active == self._remote_app_session:
            return

        self._remote_app_session = active
        # A resync belongs to one session: on connect any correction is dropped
        # below, and on disconnect a mismatch re-enters plain local correction.
        self._resyncing_physical_board = False
        self._app_promotion_asked = None
        try:
            board.ledsOff()
        except OSError as e:
            # The session flag is already switched; stopping here would leave
            # the clock as it was for the other side of the session.
            log.debug(f"[GameManager.set_remote_app_session] ledsOff failed: {e}")

        self._clock_service.set_kept_by_app(active)
        if active:
            if self.correction_mode.is_active:
                self.correction_mode.exit()
                self.move_state.reset()
            self._clock_service.pause()
        else:
            self._clock_service.sync_move_counters_to_position()
            if not self._game_state.is_game_over and self._clock_service.timed_mode:
                self._clock_service.resume()
            self._align_physical_board_after_app_authority(reason="app disconnect")

        if self.on_remote_app_session is not None:
            try:
                self.on_remote_app_session(active)
            except Exception:
                # Application code: the session has switched whatever it does.
                log.exception("[GameManager.set_remote_app_session] on_remote_app_session failed")

        log.info(f"[GameManager] remote_app_session = {active}")

    def _execute_complete_move(self, move: chess.Move, *, made_on_board: bool = True) -> None:
        """Execute a complete move submitted by a player (delegates to player_moves)."""
        with self._game_lock:
            self._while_playing_a_move(
                lambda: execute_complete_move(
                    self._build_player_move_context(), move, made_on_board=made_on_board
                )
            )

    def _on_player_move(self, move: chess.Move) -> bool:
        """Callback when a player submits a move (delegates to player_moves)."""
        with self._game_lock:
            return self._while_playing_a_move(
                lambda: on_player_move(self._build_player_move_context(), move)
            )

    def _while_playing_a_move[Result](self, play: Callable[[], Result]) -> Result:
        """Run ``play``, then the move indicated while it ran, if any; return what ``play`` returns.

        Playing a move asks the next side to move before the move's post-move
        work (its record, the seats' notices, the app's events) is queued. An
        engine answering inside that request would otherwise be played first,
        and every listener would hear the reply before the move it answers.
        """
        if self._playing_move:
            return play()
        self._playing_move = True
        try:
            result = play()
        finally:
            self._playing_move = False
        waiting, self._indicated_move_waiting = self._indicated_move_waiting, None
        if waiting is not None and self._indicated_move_refusal(waiting) is None:
            self._play_indicated_move(waiting)
        return result

    def apply_indicated_move(self, move: chess.Move, color: chess.Color | None = None) -> bool:
        """Play a move indicated by an engine, a remote opponent or an app, then guide the pieces to it.

        The move enters the game at once, so the e-paper, the web board, the
        record and the clock show it while the pieces are still moved; the
        pieces are guided to it as correction (``is_guiding_indicated_move``).
        While the web board leads, the move is played as on the web board.

        Args:
            move: The indicated move, with its promotion piece.
            color: The colour of the seat that indicated it; None when the
                caller already checked the side to move.

        Returns:
            True when the move was played (or will be, once the move being
            played finishes); False when the game is over, a move is still
            being shown, ``color`` is not to move, or the move is illegal.

        """
        with self._game_lock:
            refusal = self._indicated_move_refusal(move, color)
            if refusal is not None:
                log.warning(
                    f"[GameManager.apply_indicated_move] Not playing {move.uci()}: {refusal}"
                )
                return False
            if self._playing_move:
                self._indicated_move_waiting = move
                return True
            self._play_indicated_move(move)
            return True

    def _indicated_move_refusal(
        self, move: chess.Move, color: chess.Color | None = None
    ) -> str | None:
        """Why an indicated move cannot be played now, or None when it can."""
        if self._game_state.is_game_over:
            return "the game is over"
        if self.is_guiding_indicated_move or self._indicated_move_waiting is not None:
            return "the pieces are still being moved to show the previous indicated move"
        if color is not None and color != self.chess_board.turn:
            return f"{chess.COLOR_NAMES[color]} is not to move"
        if move not in self.chess_board.legal_moves:
            return "it is not legal in this position"
        return None

    def _play_indicated_move(self, move: chess.Move) -> None:
        """Play ``move``, then guide the pieces to it.

        During an app session the app is told of the move by the piece events
        a board would report for it, as for a move played on the web board: it
        is in the game before the pieces follow, and their moves are withheld
        (``is_withholding_physical_board``).
        """
        if self._web_move_mode:
            log.info(f"[GameManager] Web board leads - playing {move.uci()} on it")
            self._play_on_web_board(move, self._execute_complete_move)
            return
        log.info(f"[GameManager] Playing indicated {move.uci()}; guiding the pieces to it")
        mover = self.chess_board.turn
        events = piece_events_for_move(self.chess_board, move)
        self.correction_mode.begin_transcription(
            Transcription(self.chess_board, move, self._take_castling_rook_still_to_move())
        )
        self._execute_complete_move(move, made_on_board=False)
        self._begin_engine_move_grace(mover)
        if self._remote_app_session:
            self._report_web_piece_events(events)
        occupancy = self._physical_occupancy()
        if occupancy is None:
            return
        if self.correction_mode.transcription.is_complete(occupancy):
            self._complete_transcription()
            return
        self._guide_transcription(occupancy)

    def _take_castling_rook_still_to_move(self) -> tuple[PieceStep, ...]:
        """Take the user's castling rook, when a reply is played before it followed the king.

        The rook becomes the first step the pieces are guided through, as a
        move rather than as a piece out of place.
        """
        rook = self.move_state.castling_rook_pending
        if rook is None:
            return ()
        self.move_state.castling_rook_pending = None
        return (PieceStep(*rook),)

    def _begin_engine_move_grace(self, mover: chess.Color) -> None:
        """Pause both clocks for the configured grace after a local engine's move is played.

        The engine "pressed its clock" as its move was played; the user's clock
        starts once the grace ends. Only for timed games with a local engine
        as the mover: a remote opponent's and an app's timing is their own.
        """
        if not self._clock_service.timed_mode or self._player_manager is None:
            return
        if self._player_manager.get_player(mover).player_type != PlayerType.ENGINE:
            return
        self._clock_service.begin_engine_move_grace()

    def submit_web_move(self, uci: str) -> bool:
        """Apply a move played from the web Control page.

        The move is treated as if the piece had been moved on the physical board:
        it is validated as a legal move for the side to move and then executed
        through the same path an on-board move uses. It also arms web-move mode so
        the physical board is decoupled until the user next touches a real piece
        (see receive_field): correction mode is suppressed for this move and an
        indicated reply is not guided on the pieces (see _play_indicated_move).

        Unlike a physical move, an illegal or out-of-turn web move fails cleanly
        (no beep, no correction mode) because there is no physical board to
        reconcile -- the browser simply re-syncs from the authoritative game state.

        Args:
            uci: The move in UCI form, including any promotion piece (e.g.
                "e2e4" or "e7e8q").

        Returns:
            True if the move was legal and executed; False if there is no game in
            progress, the game is over, or the move is malformed/illegal.

        Every rejection re-broadcasts the authoritative game state. The web board
        shows the dropped piece optimistically at its destination and rolls it
        back only when a fresh authoritative snapshot arrives; a rejected move
        changes nothing (so, unlike a legal move, it emits no broadcast of its
        own), and without this re-sync the piece would be stranded on the illegal
        square until the user scrubbed the move history.

        """
        # Authoritative game-over check: a time forfeit / resignation / draw
        # agreement ends the game via an external result while the board stays
        # playable, so chess_board.is_game_over() alone would let a web move
        # through after the flag fell.
        if self._game_state.is_game_over:
            log.warning(f"[GameManager.submit_web_move] Rejected {uci!r}: game is over")
            self._broadcast_game_state()
            return False

        try:
            move = chess.Move.from_uci(uci)
        except (ValueError, TypeError):
            log.warning(f"[GameManager.submit_web_move] Rejected malformed uci {uci!r}")
            self._broadcast_game_state()
            return False

        if move not in self.chess_board.legal_moves:
            log.warning(f"[GameManager.submit_web_move] Rejected illegal move {uci!r}")
            self._broadcast_game_state()
            return False

        log.info(f"[GameManager.submit_web_move] Applying web move {move.uci()}")
        self._play_on_web_board(move, self._execute_complete_move)
        return True

    def _play_on_web_board(self, move: chess.Move, execute: Callable[[chess.Move], object]) -> None:
        """Play ``move`` as the web board, then report its piece events.

        Arms web-move mode, runs ``execute(move)``, and passes the lift/place
        sequence a physical board would have reported to on_web_piece_event. The
        events are computed from the position before the move and emitted after
        it, so a listener reading the game sees the position they lead to.
        """
        events = piece_events_for_move(self.chess_board, move)
        self._web_move_mode = True
        execute(move)
        self._report_web_piece_events(events)

    def _report_web_piece_events(self, events: Iterable[tuple[int, int]]) -> None:
        """Pass a played move's lift/place ``events`` to on_web_piece_event, if set."""
        if self.on_web_piece_event is None:
            return
        for piece_event, field in events:
            try:
                self.on_web_piece_event(piece_event, field)
            except Exception:
                # Application code: the rest of the move's events still go out.
                log.exception("[GameManager._report_web_piece_events] on_web_piece_event failed")

    def indicate_app_move(self, lit_squares: Iterable[int]) -> bool:
        """Act on the squares a connected app lit for its move.

        Only during a remote-app session. The lights are read back into legal
        moves; anything but a single from/to is ignored.

        The app lights only its own moves, and the seat it was given is the
        engine's colour in the setup, which need not be the colour the user
        gave the app. A from/to lit for the side that is not the recorded seat
        is reported to ``on_app_color_found``, which moves the seat there
        before the move is played. ChessLink echoes the squares of lifted
        pieces: lights that are exactly the pieces off the board are no move
        and move nothing, though two of them can read as one (the queen on d1
        and the king on e1, lifted for Kxd1, light e1d1 for White).

        A from/to lit while the app's recorded seat is to move is the app's
        move, played at once like an engine's (``apply_indicated_move``):
        with the physical board in charge, correction then guides the pieces
        to it; while the web board leads, it is played on the web board. The
        lights carry no promotion piece, so for a lit promotion the user is
        asked for the piece first (``_ask_app_promotion``). Lights only on the
        squares of the last move (the app repeating its own move, or the DGT
        app echoing the user's), or of the promotion being asked, play nothing
        and are not painted. While the pieces are still being moved to
        show the app's move, no other lights are a move. With no recorded
        seat, lights are not the app's move.

        While the web board leads, one from/to that is not the app's to play
        (no recorded seat), or a promotion, is posted as the web's pending
        arrow without a piece letter, so the user drags it and the web board's
        picker chooses the piece.

        Returns:
            True when the lights show a move the game shows itself: the app's
            move played now, any echo of the last move, or the app's promotion
            to be played once its piece is picked. The emulator then does not
            paint them; painted, they would cover the game's own mark of the move.

        """
        if not self._remote_app_session:
            return False
        lit_squares = set(lit_squares)
        if self._lights_show_a_move_the_game_shows(lit_squares):
            return True
        candidates = self._app_move_candidates(lit_squares)
        if not candidates:
            return False
        mover = self.chess_board.turn
        if (
            self._remote_app_color is not None
            and mover != self._remote_app_color
            and self.on_app_color_found is not None
        ):
            log.info(
                "[GameManager.indicate_app_move] The app lit %s for %s, so it plays %s",
                candidates[0].uci(),
                chess.COLOR_NAMES[mover],
                chess.COLOR_NAMES[mover],
            )
            self.on_app_color_found(mover)
        seat_to_move = self.chess_board.turn == self._remote_app_color
        offered_on_the_web = self._web_move_mode and not (seat_to_move and len(candidates) == 1)
        if offered_on_the_web:
            self._offer_on_the_web_board(candidates[0])
        if offered_on_the_web or not seat_to_move:
            return False
        if len(candidates) > 1:
            self._ask_app_promotion(candidates[0])
            return True
        log.info(f"[GameManager.indicate_app_move] Playing the app's {candidates[0].uci()}")
        return self.apply_indicated_move(candidates[0], self._remote_app_color)

    def _app_move_candidates(self, lit_squares: set[int]) -> list[chess.Move]:
        """Return the legal moves ``lit_squares`` name as one from/to, or none when they are no move.

        Several moves share a from/to only as the pieces of one promotion.
        Lights are no move while the game is over or the pieces are still
        being moved to show a move, and when they are exactly the lifted pieces.
        """
        if self._game_state.is_game_over or self.is_guiding_indicated_move:
            return []
        if lit_squares and lit_squares == self.lifted_squares():
            log.info(
                "[GameManager.indicate_app_move] Lights %s echo the lifted pieces; no move",
                sorted(chess.square_name(square) for square in lit_squares),
            )
            return []
        candidates = find_indicated_moves(lit_squares, self.chess_board.fen())
        if len({(move.from_square, move.to_square) for move in candidates}) != 1:
            return []
        return candidates

    def _offer_on_the_web_board(self, lit: chess.Move) -> None:
        """Post ``lit``'s from/to, without a promotion piece, as the web's pending arrow."""
        arrow = chess.Move(lit.from_square, lit.to_square).uci()
        log.info(f"[GameManager.indicate_app_move] Offering {arrow} on the web board")
        set_pending_move(arrow)
        self._game_state.notify_position_change()

    def _lights_show_a_move_the_game_shows(self, lit_squares: set[int]) -> bool:
        """Whether ``lit_squares`` echo the last move, or show the app's promotion being asked.

        The app repeats the lights of its own move, and the DGT app echoes the
        user's move as its source then its destination, so any lights only on
        squares the last move touched are its echo; UC marks that move itself.
        No legal move of the side to move lies within those squares. Lights
        that are exactly the lifted pieces are ChessLink's echo of them, not of
        the move, and stay the app's to paint.
        """
        asked = self._app_promotion_asked
        if (
            asked is not None
            and asked[0] == self.chess_board.fen()
            and lit_squares == {asked[1], asked[2]}
        ):
            return True
        if not lit_squares or not self.chess_board.move_stack:
            return False
        if lit_squares == self.lifted_squares():
            return False
        before = self.chess_board.copy()
        last = before.pop()
        return lit_squares <= squares_moved_by(before, last)

    def _ask_app_promotion(self, lit: chess.Move) -> None:
        """Ask the user which piece the app's lit promotion makes, then play it.

        The lights carry no piece and the app's move is played when lit, so
        the piece is asked for then, on the prompt worker. An answer given
        after the session started or ended again, or after the position
        changed, plays nothing: the game it was asked for is gone.
        """
        asked = (self.chess_board.fen(), lit.from_square, lit.to_square)
        if self._app_promotion_asked == asked:
            return
        self._app_promotion_asked = asked
        color = self._remote_app_color
        log.info(f"[GameManager._ask_app_promotion] Asking for the piece of the app's {lit.uci()}")

        def ask() -> None:
            piece_type = ask_promotion_piece(
                self._build_player_move_context(), is_white=color == chess.WHITE
            )
            move = chess.Move(lit.from_square, lit.to_square, promotion=piece_type)
            with self._game_lock:
                if self._app_promotion_asked != asked or self.chess_board.fen() != asked[0]:
                    log.info(
                        f"[GameManager._ask_app_promotion] {move.uci()} was asked for a game since left"
                    )
                    return
                self._app_promotion_asked = None
                self.apply_indicated_move(move, color)

        self._prompt_worker.submit(ask)

    def _seat_app_against_users_opening(self) -> bool:
        """Move the app's seat to the other colour when the user opens for the app's side.

        Called for a legal move made on the board while the app's seat is to
        move and has not lit its move. The app lights only its own moves, so an
        app on Black lights nothing before White moves and its lights cannot
        correct a seat left on White (from the setup or an earlier game). With
        no move played, an app on White would already have lit its opening, so
        the move is the user's. Later in the game a move made for the app's
        seat before it lights is still refused.
        """
        if (
            not self._remote_app_session
            or self.chess_board.move_stack
            or self._remote_app_color != self.chess_board.turn
            or self.on_app_color_found is None
        ):
            return False
        user_color = self.chess_board.turn
        log.info(
            "[GameManager._seat_app_against_users_opening] The user opened for %s; app plays %s",
            chess.COLOR_NAMES[user_color],
            chess.COLOR_NAMES[not user_color],
        )
        self.on_app_color_found(not user_color)
        return True

    def lifted_squares(self) -> set[int]:
        """Squares where the game has a piece and the leading board reads empty.

        Lights a connected app shows on exactly these squares echo the lifted
        pieces: they are no move, and the Millennium emulator lights them as
        squares.

        Empty while the web board leads, as ``reported_occupancy`` is then the
        game. An unreadable board yields no squares: an echo cannot be told
        apart then, so lights are read as a move.
        """
        occupancy = self.reported_occupancy()
        if occupancy is None:
            return set()
        return {square for square in self.chess_board.piece_map() if not occupancy[square]}

    def _complete_destination_only_move(self, destination: int) -> chess.Move | None:
        """Complete a destination-only move by finding the source square (delegates to player_moves)."""
        ctx = self._build_player_move_context()
        return complete_destination_only_move(ctx, destination)

    def _check_and_handle_promotion(self, move: chess.Move) -> chess.Move | None:
        """Check if a move is a pawn promotion and handle promotion selection (delegates to player_moves)."""
        ctx = self._build_player_move_context()
        return check_and_handle_promotion(ctx, move)

    def _build_player_move_context(self) -> PlayerMoveContext:
        """Build context object for player move submission pipeline helpers."""
        return PlayerMoveContext(
            chess_board=self.chess_board,
            game_state=self._game_state,
            move_state=self.move_state,
            board_module=board,
            led=self.led,
            move_made_led=self.move_made_led,
            get_game_db_id_fn=lambda: self.game_db_id,
            switch_turn_with_event_fn=self._switch_turn_with_event,
            enqueue_post_move_tasks_fn=self._enqueue_post_move_tasks,
            enter_correction_mode_fn=self._enter_correction_mode,
            chess_board_to_state_fn=self._chess_board_to_state,
            provide_correction_guidance_fn=self._provide_correction_guidance,
            set_is_showing_promotion_fn=lambda v: setattr(self, "is_showing_promotion", v),
            on_promotion_needed_fn=self.on_promotion_needed,
        )

    def _on_player_error(self, error_type: str) -> None:
        """Handle an error reported by a player.

        Called when a player detects an error condition:
        - place_without_lift: Check for starting position or takeback, else correction mode
        - piece_returned: Piece placed back on lift square - just clear LEDs, no action
        - move_mismatch: Piece events don't match expected move - correction mode

        Args:
            error_type: Type of error that occurred.

        """
        log.debug(f"[GameManager._on_player_error] Player reported: {error_type}")

        if error_type == "piece_returned":
            # Piece placed back on same square - not an error, just cancel the attempt
            self.led.off()
            return

        if error_type == "place_without_lift":
            current_state = board.getChessState()
            expected_state = self._chess_board_to_state(self.chess_board)
            start_action = interpret_physical_start(
                current_state=current_state,
                board_size=BOARD_SIZE,
                expected_logical_state=expected_state,
                game_is_over=self._game_state.is_game_over,
                allow_matching_continue=self._matching_start_is_remote_catch_up(),
            )
            if start_action == "continue":
                log.info("[GameManager._on_player_error] Starting setup matches the live game")
                self.led.off()
                return
            if start_action == "new_game":
                log.info(
                    "[GameManager._on_player_error] Starting position detected - resetting game"
                )
                self.start_new_game()
                return

            # Check for takeback (board matches previous position)
            if len(self.chess_board.move_stack) > 0:
                is_takeback = self._check_takeback()
                if is_takeback:
                    log.info("[GameManager._on_player_error] Takeback detected")
                    self.move_state.reset()
                    self.led.off()
                    return

            # Not starting position or takeback - extra piece, enter correction mode
            log.warning(
                "[GameManager._on_player_error] Extra piece on board - entering correction mode"
            )
            board.beep(board.SOUND_WRONG_MOVE, event_type="error")
            self._enter_correction_mode()
            # Provide correction guidance (current_state already fetched above)
            expected_state = self._chess_board_to_state(self.chess_board)
            if current_state is not None and expected_state is not None:
                self._provide_correction_guidance(current_state, expected_state)
            return

        # Other errors (move_mismatch, unknown) - correction mode
        log.warning(
            f"[GameManager._on_player_error] Error: {error_type} - entering correction mode"
        )
        board.beep(board.SOUND_WRONG_MOVE, event_type="error")
        self._enter_correction_mode()

        # Provide correction guidance to flash LEDs showing where pieces should be
        current_state = board.getChessState()
        expected_state = self._chess_board_to_state(self.chess_board)
        if current_state is not None and expected_state is not None:
            self._provide_correction_guidance(current_state, expected_state)

    def handle_resign(self, resigning_color: chess.Color = None) -> None:
        """Handle game resignation.

        The player of the specified color is resigning. The result is recorded
        as a loss for that color.

        Args:
            resigning_color: Color of the player resigning. If None, defaults to current turn.

        """
        log.info("[GameManager] Processing resignation")

        # Determine which color is resigning
        if resigning_color is None:
            resigning_color = self.chess_board.turn

        # Resigning player loses
        if resigning_color == chess.WHITE:
            result = "0-1"  # Black wins
            log.info("[GameManager] White resigned - Black wins")
        else:
            result = "1-0"  # White wins
            log.info("[GameManager] Black resigned - White wins")

        # Update database with result
        self._update_game_result(result, "Termination.RESIGN", "handle_resign")

        # Broadcast game over state to web clients
        self._broadcast_game_state()

        # Play sound and turn off LEDs
        board.beep(board.SOUND_GENERAL, event_type="game_event")
        self.led.off()

    def reset_kings_in_center_menu(self) -> None:
        """Reset the kings-in-center menu flag.

        Called when the resign/draw menu is closed (user selected an option or cancelled).
        """
        self._kings_in_center_menu_active = False

    def reset_king_lift_resign_menu(self) -> None:
        """Reset the king-lift resign menu flag.

        Called when the resign menu is closed (user selected an option or cancelled).
        """
        self._king_lift_resign_menu_active = False

    def handle_draw(self) -> None:
        """Handle draw claim/agreement by the human player.

        The human player (at the physical board) is claiming or agreeing to a draw.
        This records the game result as a draw.
        """
        log.info("[GameManager] Processing draw")

        result = "1/2-1/2"

        # Update database with result
        self._update_game_result(result, "Termination.DRAW", "handle_draw")

        # Broadcast game over state to web clients
        self._broadcast_game_state()

        # Play sound and turn off LEDs
        board.beep(board.SOUND_GENERAL, event_type="game_event")
        self.led.off()

    def handle_flag(self, flagged_color: chess.Color) -> None:
        """Handle time expiration (flag) for a player.

        When a player's clock runs out, they lose on time.
        Triggers the event callback with Termination.TIME_FORFEIT to show game over.

        Args:
            flagged_color: The color of the player whose time expired (they lose)

        """
        if flagged_color == chess.WHITE:
            result = "0-1"  # Black wins on time
            log.info("[GameManager] White flagged - Black wins on time")
        else:
            result = "1-0"  # White wins on time
            log.info("[GameManager] Black flagged - White wins on time")

        # Update database with result
        self._update_game_result(result, "Termination.TIME_FORFEIT", "handle_flag")

        # Broadcast game over state to web clients
        self._broadcast_game_state()

        # Play sound and turn off LEDs
        board.beep(board.SOUND_GENERAL, event_type="game_event")
        self.led.off()

        # Trigger event callback to show game over widget
        if self.event_callback:
            self.event_callback("Termination.TIME_FORFEIT")

    def abandon_current_game(self) -> bool:
        """Record the in-progress database game as abandoned (result = "*").

        Marks the current game row abandoned only when it exists in the database
        and has no result yet (i.e. it was genuinely in progress). The "*" PGN
        result code is the existing convention for an unfinished/abandoned game,
        so this reuses that path rather than introducing a new termination type.
        Resets ``game_db_id`` to -1 afterwards so the same game is never marked
        twice (e.g. by a subsequent cleanup).

        Used both by the on-board reset (starting-position detection) and by the
        web "set up position"/"abort game" commands, which must end any running
        game before replacing it.

        Returns:
            True if a game row was marked abandoned, False otherwise.

        """
        if self.database_session is None or self.game_db_id < 0:
            return False
        with database_write(self.database_session, "Marking the game abandoned"):
            models = _get_models()
            previous_game = (
                self.database_session.query(models.Game)
                .filter(models.Game.id == self.game_db_id)
                .first()
            )
            if previous_game is not None and previous_game.result is None:
                previous_game.result = "*"  # "*" indicates game abandoned/unfinished
                self.database_session.commit()
                log.info(
                    f"[GameManager.abandon_current_game] Marked game (id={self.game_db_id}) as abandoned"
                )
                self.game_db_id = -1
                return True
        return False

    def start_new_game(self) -> None:
        """Pause the current game and start a new one from the starting position.

        Runs when a player sets the pieces to the start, and when the player
        answers an app's connection with a new game. The game is replaced on
        this manager, so a connected app keeps its session: rebuilding the game
        instead gave the app emulators that never saw its handshake.

        The game being played is paused, not abandoned: its row keeps a NULL
        result so it stays resumable from Games, as every game replaced by
        another one does. All in-memory state from that game is cleaned up. A
        new game is created in the database only when the first move is made.
        """
        log.warning("[GameManager.start_new_game] Pausing the current game and starting a new one")

        # Step 1: Exit correction mode if active (clean up any correction state)
        if self.correction_mode.is_active:
            log.info("[GameManager.start_new_game] Exiting correction mode before reset")
            self._exit_correction_mode(resume_play=False)

        # Step 2: Clean up any pending database transactions from previous game
        if self.database_session is not None and (
            self.database_session.dirty
            or self.database_session.new
            or self.database_session.deleted
        ):
            with database_write(
                self.database_session, "Rolling back the previous game's pending changes"
            ):
                self.database_session.rollback()
                log.debug("[GameManager.start_new_game] Rolled back pending database transactions")

        # Step 3: Reset all game state
        self.move_state.reset()  # Clear move state (source square, legal moves, forced moves, etc.)
        self._set_engine_wait(waiting=False)
        # Home-rank confirm starts a new local opening, except Chess960
        # which must keep the generated array (occupancy cannot tell them
        # apart). reset() would restore a leftover correspondence start_fen.
        self._game_state.reset_after_physical_start()

        # Step 5: Reset UI state
        self.is_showing_promotion = False  # Clear promotion state
        self.is_in_menu = False  # Exit menu if open

        # Step 6: Clear all board LEDs and turn off any indicators
        # Note: Clock is managed by DisplayManager, reset via EVENT_NEW_GAME callback
        # Note: Alert clearing is handled automatically by ChessGameState.reset()
        #       which notifies observers (AlertWidget hides itself)
        self.led.off()

        # Step 8: Reset game_db_id to -1 to indicate no active game in database
        # New game will be created when first move is made
        self.game_db_id = -1
        log.info(
            "[GameManager.start_new_game] Reset game_db_id to -1 - new game will be created on first move"
        )

        # Note: _game_state.reset() already notified observers

        # Step 10: Notify callbacks of new game (but don't create DB entry yet)
        # Note: Do NOT fire turn event here - clock should only start on first actual move.
        # The turn event is fired when a move is made, not when game is reset.
        if self.event_callback is not None:
            self.event_callback(EVENT_NEW_GAME)

        # Step 11: Audio/visual feedback for the new game
        board.beep(board.SOUND_GENERAL, event_type="game_event")
        time.sleep(0.3)
        board.beep(board.SOUND_GENERAL, event_type="game_event")

        log.info(
            "[GameManager.start_new_game] Game paused and reset complete - ready for new game (will be created on first move)"
        )

    def _game_thread(self, event_callback, move_callback, key_callback, takeback_callback):
        """Main game thread that handles events."""
        self.event_callback = event_callback
        self.move_callback = move_callback
        self.key_callback = key_callback
        self.takeback_callback = takeback_callback

        # Create database engine and session in this thread to ensure all SQL operations
        # happen in the same thread (connection pool created in same thread).
        thread_id = threading.get_ident()
        db_ctx = create_game_db_context_if_enabled(self.save_to_database)
        if db_ctx is not None:
            self.database_engine = db_ctx.engine
            self.database_session = db_ctx.session
        else:
            log.info(
                f"[GameManager._game_thread] Database disabled for this game (position mode) in thread {thread_id}"
            )

        self.led.off()
        log.info("[GameManager._game_thread] Ready to receive events from app coordinator")

        # Notify observers of initial position
        self._game_state.notify_position_change()

        # Mark as ready and replay any queued events
        with self._ready_lock:
            self._is_ready = True
            pending_events = list(self._pending_field_events)
            self._pending_field_events.clear()

        if pending_events:
            log.info(
                f"[GameManager._game_thread] Replaying {len(pending_events)} queued field events"
            )
            for piece_event, field, time_in_seconds in pending_events:
                self._process_field_event(piece_event, field, time_in_seconds)

        try:
            while not self.should_stop:
                # Use interruptible sleep to allow quick thread termination
                if not self._stop_event.wait(timeout=0.1):
                    # Timeout occurred (normal case), clear the event for next iteration
                    self._stop_event.clear()
        finally:
            close_game_db_context(db_ctx)
            self.database_session = None
            self.database_engine = None

    def set_game_info(
        self,
        event: str,
        site: str,
        round_str: str,
        white: str,
        black: str,
        white_rating: str = "",
        black_rating: str = "",
    ):
        """Set game metadata for PGN files and PlayersState identity.

        ``white`` / ``black`` are usernames only. Optional Elo values are kept
        on PlayersState (and not packed into the name) so the e-paper clock can
        draw them on a separate line. Omitting a name keeps the current one;
        ratings always replace (empty clears a leftover Lichess Elo).
        """
        self.game_info = {
            "event": event,
            "site": site,
            "round": round_str,
            "white": white,
            "black": black,
        }

        # Update PlayersState with new names if provided
        # This allows Lichess games to update UI with actual player names
        if white or black or white_rating or black_rating:
            from universalchess.state.players import get_players_state

            players_state = get_players_state()
            new_white = white or players_state.white_name
            new_black = black or players_state.black_name
            players_state.set_player_names(
                new_white,
                new_black,
                white_rating=white_rating,
                black_rating=black_rating,
            )

    def set_clock(self, white_seconds: int, black_seconds: int, ticking_color: str | None = None):
        """Set remaining times from a remote clock and start ticking.

        Lichess ``wtime``/``btime`` are remaining at that instant, and White's
        clock is already running on the server at game start. Applying the
        snapshot without starting left the e-paper frozen while the browser
        counted down. ``ticking_color`` is the side Lichess started with those
        times (from the packet's move list). The board turn may still be the
        previous ply until that move is transcribed.

        Args:
            white_seconds: White player's remaining time in seconds
            black_seconds: Black player's remaining time in seconds
            ticking_color: 'white' or 'black' when the packet names the side
                that is counting; omitted leaves turn-derived ticking.

        """
        self._clock_service.set_times(white_seconds, black_seconds)
        if ticking_color is not None:
            self._clock_service.apply_remote_ticking(ticking_color)
        if self._clock_service.timed_mode and not self._game_state.is_game_over:
            self._clock_service.start()
            if self.on_clock_started is not None:
                self.on_clock_started()

    def set_time_control(self, time_control) -> None:
        """Replace the local Game-menu control with the remote game's control.

        Lichess ``gameFull`` carries the real Fischer pair (or untimed
        correspondence). Configuring here updates the clock service; the app
        wires ``on_time_control`` so the e-paper spec matches before widgets
        are built.
        """
        self._clock_service.configure(time_control)
        if self.on_time_control is not None:
            self.on_time_control(time_control)

    def restore_board_guidance(self) -> None:
        """Light the correction guidance again, after a suspended game is resumed.

        Suspending turns the LEDs off. While the pieces are being guided (to an
        indicated move, or misplaced pieces back) the guidance is lit again from
        where they stand; otherwise nothing is lit.
        """
        if not self.correction_mode.is_active:
            return
        current_state = self._physical_occupancy()
        expected_state = self._chess_board_to_state(self.chess_board)
        if current_state is not None and expected_state is not None:
            self._provide_correction_guidance(current_state, expected_state)

    def resign_game(self, side_resigning: int):
        """Handle game resignation."""
        result_string = "0-1" if side_resigning == 1 else "1-0"
        self._update_game_result(result_string, "Termination.RESIGN", "resign_game")

    def draw_game(self):
        """Handle game draw."""
        self._update_game_result("1/2-1/2", "Termination.DRAW", "draw_game")

    def get_board(self):
        """Get the current chess board state.

        Prefer using game_state.board directly when possible.
        """
        return self._game_state.board

    def get_fen(self) -> str:
        """Get current board position as FEN string.

        Prefer using game_state.fen directly when possible.
        """
        return self._game_state.fen

    def set_setup_mode_active(self, active: bool) -> None:
        """Enable or disable Chessnut setup mode.

        While active, physical lift/place events are not interpreted as chess
        moves (see FieldEventContext.setup_mode_active_fn); the Chessnut emulator
        tracks them as a board setup instead.
        """
        self._setup_mode_active = active
        log.info(f"[GameManager] setup_mode_active = {active}")

    def set_setup_display_handler(self, handler) -> None:
        """Inject the UI handler invoked while setup mode is active.

        Args:
            handler: Callable(active: bool, fen: Optional[str]). Called to show or
                hide the setup status display and to redraw the board as the setup
                position evolves. May be None to disable.

        """
        self._setup_display_handler = handler

    def update_setup_display(self, active: bool, fen: str | None = None) -> None:
        """Notify the injected UI handler of setup-mode display state.

        Args:
            active: True to show the setup status (and redraw with ``fen``), False
                to hide it and restore the normal turn indicator.
            fen: Placement (or full) FEN to draw on the board, when active.

        """
        if self._setup_display_handler is None:
            return
        try:
            self._setup_display_handler(active, fen)
        except Exception:
            # UI code: a display failure must not reach the emulator tracking the setup.
            log.exception("[GameManager] Error in setup display handler")

    def apply_setup_position(self, fen: str) -> None:
        """Adopt a position configured during setup mode as a fresh game.

        Called when the Chessnut app signals the puzzle is matched. Resets move
        tracking, sets the game state to the configured FEN, and fires a new-game
        event so play resumes from this position.

        Args:
            fen: Full FEN (placement plus side-to-move/castling/etc.).

        """
        self.move_state.reset()
        # Establish the adopted position as the game's START, not just the live
        # board. configure_start sets _start_fen so the authoritative
        # history_positions()/start_fen the web navigates and analyses by describe
        # THIS position. set_position updates only the board, which left the
        # analysis/best-move source pointing at the previous start (the opening) --
        # the board looked right while the best-move arrow analysed the opening.
        # The current chess960 flag is preserved (a setup position is standard
        # unless the game already is 960).
        self._game_state.configure_start(fen, chess960=self._game_state.chess960)
        self.game_db_id = -1
        self.led.off()
        if self.event_callback is not None:
            self.event_callback(EVENT_NEW_GAME)
        log.info(f"[GameManager] Setup position adopted as new game: {fen}")

    def subscribe_game(self, event_callback, move_callback, key_callback, takeback_callback=None):
        """Subscribe to the game manager.

        Args:
            event_callback: Called for game events (new game, turn changes, etc.)
            move_callback: Called when a move is made
            key_callback: Called for key presses (BACK passed only when no game in progress)
            takeback_callback: Called when takeback is requested

        """
        log.info(
            "[GameManager.subscribe_game] GameManager initialized, thread_id=%s",
            threading.get_ident(),
        )

        self.should_stop = False
        self.game_thread = threading.Thread(
            target=self._game_thread,
            args=(event_callback, move_callback, key_callback, takeback_callback),
        )
        self.game_thread.daemon = True
        self.game_thread.start()

    def unsubscribe_game(self):
        """Stop the game manager."""
        self.should_stop = True
        self._stop_event.set()  # Signal the event to wake up any sleeping thread
        self.led.off()
        # Note: Clock is managed by DisplayManager, cleaned up when display manager is destroyed

        # Reset ready state
        with self._ready_lock:
            self._is_ready = False
            self._pending_field_events.clear()

        # Wait for game thread to finish (it will clean up the database session)
        if self.game_thread is not None:
            self.game_thread.join(timeout=1.0)
            if self.game_thread.is_alive():
                log.warning(
                    "[GameManager.unsubscribe_game] Game thread did not finish within timeout"
                )
