# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Chess game service.

Manages game lifecycle, coordinates with ChessGameState, and broadcasts
game state to web clients via Unix socket.

PGN is maintained incrementally in memory to avoid rebuilding the entire
game tree on every move. Takebacks are handled by navigating back in the
game tree.
"""

from collections.abc import Callable
from dataclasses import dataclass

import chess
import chess.pgn

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)

from universalchess.paths import write_fen_log
from universalchess.services.chess_clock import ChessClockService, get_chess_clock_service
from universalchess.services.game_broadcast import (
    broadcast_game_state,
    get_pending_move,
    set_pending_move,
)
from universalchess.services.pgn_time import (
    annotate_node_times,
    pgn_time_control_headers,
    pgn_time_control_tag,
)
from universalchess.state import get_chess_game as get_game_state
from universalchess.state import get_players_state
from universalchess.state.chess_game import ChessGameState
from universalchess.state.diagram_orientation import (
    DiagramOrientationState,
    get_diagram_orientation,
)
from universalchess.state.players import PlayersState, format_player_label
from universalchess.utils.holders import Lazy


@dataclass(frozen=True)
class ChessGameCollaborators:
    """What ChessGameService reads and writes besides the game state.

    Each defaults to the process-wide one. The players state and clock service
    are providers called at each use, so the service reads whichever instance is
    current rather than one captured at construction.

    Attributes:
        players: Returns the players whose names and ratings are exported.
        clock_service: Returns the clock whose control and times annotate the PGN.
        diagram_orientation: Returns the side the e-paper diagram is drawn from,
            which the web board is drawn from too.
        broadcast: Sends the game state to web clients.
        write_fen: Writes the FEN log read by the Chromecast and others.
        read_pending_move: Reads the announced move awaiting play.
        write_pending_move: Replaces the announced move awaiting play.

    """

    players: Callable[[], PlayersState] = get_players_state
    clock_service: Callable[[], ChessClockService] = get_chess_clock_service
    diagram_orientation: Callable[[], DiagramOrientationState] = get_diagram_orientation
    broadcast: Callable[..., object] = broadcast_game_state
    write_fen: Callable[[str], object] = write_fen_log
    read_pending_move: Callable[[], str | None] = get_pending_move
    write_pending_move: Callable[[str | None], object] = set_pending_move


class ChessGameService:
    """Service managing chess game lifecycle and FEN log.

    Maintains a chess.pgn.Game in memory for efficient PGN generation.
    The game tree is updated incrementally on moves and takebacks rather
    than rebuilding on every position change.
    """

    def __init__(
        self,
        *,
        state: ChessGameState | None = None,
        collaborators: ChessGameCollaborators | None = None,
    ):
        """Initialize the chess game service.

        Args:
            state: Game state to follow; the process-wide game when None.
            collaborators: What the service reads and writes besides the game
                state; the process-wide ones when None.

        """
        self._state = get_game_state() if state is None else state
        self._collaborators = ChessGameCollaborators() if collaborators is None else collaborators

        # PGN game tree - updated incrementally
        self._pgn_game: chess.pgn.Game = chess.pgn.Game()
        self._pgn_node: chess.pgn.GameNode = self._pgn_game  # Current position in tree
        self._last_move_count: int = 0  # Track move count to detect takebacks

        # Register for position changes to write FEN log
        self._state.on_position_change(self._on_position_change)
        # Register for game-over so the web is re-broadcast when the game ends
        # without a position change. push_move() fires position_change BEFORE it
        # inspects the outcome, and a claim-only draw (threefold repetition,
        # fifty-move) or an externally set result (resignation, draw agreement,
        # time forfeit) is applied via set_result() -> notify_game_over() with no
        # accompanying position_change. Without this subscription the web keeps
        # the last position_change snapshot (game_over False) while the board's
        # game-over widget shows, so the game ends on the e-paper but not the web.
        self._state.on_game_over(self._on_game_over)
        # Re-broadcast when the diagram turns: a Lichess game learns its colour
        # after the display is built, and the first move may be minutes away.
        self._collaborators.diagram_orientation().on_change(self._on_diagram_orientation_change)
        # Re-broadcast when a search completes. push_move() only *enqueues*
        # analysis, so the broadcast accompanying a move cannot carry that ply's
        # evaluation -- without this the web's eval chart and best-move arrow
        # would stay a ply behind, updating only when the next move was played.
        from universalchess.services.analysis import get_analysis_service

        get_analysis_service().on_position_analysed(self._on_position_analysed)

    def _on_position_analysed(self, _result) -> None:
        """Push fresh state to the web now that a position has been evaluated."""
        self.broadcast_state()

    def _on_diagram_orientation_change(self) -> None:
        """Push fresh state to the web so its board turns with the diagram."""
        self.broadcast_state()

    # -------------------------------------------------------------------------
    # Properties (delegate to state for reads)
    # -------------------------------------------------------------------------

    @property
    def fen(self) -> str:
        """Current position in FEN notation."""
        return self._state.fen

    @property
    def turn(self):
        """Which player's turn."""
        return self._state.turn

    @property
    def is_game_over(self) -> bool:
        """Whether the game has ended."""
        return self._state.is_game_over

    @property
    def result(self) -> str | None:
        """Game result, or None if ongoing."""
        return self._state.result

    # -------------------------------------------------------------------------
    # Game lifecycle
    # -------------------------------------------------------------------------

    def new_game(self, fen: str | None = None) -> None:
        """Start a new game.

        Creates a fresh PGN game tree. If a custom FEN is provided, it's set
        as the starting position in the PGN headers.

        Args:
            fen: Starting position FEN, or None for standard starting position.

        """
        # Reset PGN game tree
        self._pgn_game = chess.pgn.Game()
        self._pgn_node = self._pgn_game
        self._last_move_count = 0

        if fen:
            self._state.set_position(fen)
            # Set FEN in PGN headers for non-standard starting positions
            self._pgn_game.headers["FEN"] = fen
            self._pgn_game.headers["SetUp"] = "1"
        else:
            self._state.reset()

        log.info(f"[ChessGameService] New game started: {self._state.fen}")

    def end_game(self, result: str, termination: str) -> None:
        """End the current game.

        Args:
            result: Game result ('1-0', '0-1', '1/2-1/2')
            termination: How game ended ('resignation', 'time_forfeit', etc.)

        """
        self._state.set_result(result, termination)
        log.info(f"[ChessGameService] Game ended: {result} ({termination})")

    # -------------------------------------------------------------------------
    # Move operations (delegate to state)
    # -------------------------------------------------------------------------

    def push_move(self, move) -> None:
        """Push a move onto the board.

        Args:
            move: chess.Move to execute.

        """
        self._state.push_move(move)

    def push_uci(self, uci: str):
        """Push a move by UCI string.

        Args:
            uci: Move in UCI format.

        Returns:
            The parsed chess.Move.

        """
        return self._state.push_uci(uci)

    def pop_move(self):
        """Pop the last move (takeback).

        Returns:
            The popped move, or None.

        """
        return self._state.pop_move()

    def set_position(self, fen: str) -> None:
        """Set the board to a specific position.

        Args:
            fen: FEN string of the position.

        """
        self._state.set_position(fen)

    # -------------------------------------------------------------------------
    # PGN generation
    # -------------------------------------------------------------------------

    def get_pgn(self) -> str:
        """Generate PGN string for the current game.

        The PGN is generated from the in-memory game tree which is updated
        incrementally on each move/takeback. This is O(n) where n is the
        number of moves, but the game tree itself is already built.

        Returns:
            PGN formatted string of the current game.

        """
        # Update headers before export (they may have changed)
        players = self._collaborators.players()
        self._pgn_game.headers["White"] = players.white_name
        self._pgn_game.headers["Black"] = players.black_name

        # Set result if game is over
        if self._state.is_game_over:
            result = self._state.result
            if result:
                self._pgn_game.headers["Result"] = result
        else:
            self._pgn_game.headers["Result"] = "*"

        # The per-move [%clk] values are meaningless without the control they
        # count down from. Read at export time because the control can be
        # configured after the game tree already exists.
        self._pgn_game.headers.update(
            pgn_time_control_headers(
                pgn_time_control_tag(self._collaborators.clock_service().time_control)
            )
        )

        # comments=True: the move times are embedded as PGN comments, so
        # excluding comments here would silently drop every annotation the
        # tree carries and make the live PGN disagree with the exported one.
        exporter = chess.pgn.StringExporter(headers=True, variations=False, comments=True)
        return self._pgn_game.accept(exporter)

    # -------------------------------------------------------------------------
    # Internal
    # -------------------------------------------------------------------------

    def _clock_seconds_for_latest_move(self) -> int | None:
        """Remaining clock of the side that just moved, or None if untimed.

        The clock service reports the present, so this is only meaningful for the
        move that was just played -- which is why it is not applied to moves
        replayed during a tree rebuild.
        """
        clock = self._collaborators.clock_service()
        if not clock.time_control.is_timed:
            return None
        white_seconds, black_seconds = clock.get_times()
        # The mover is the side that is no longer on turn.
        return black_seconds if self._state.turn == chess.WHITE else white_seconds

    def _annotate_move_time(self, node: chess.pgn.GameNode, move_index: int) -> None:
        """Attach [%emt] and, when available, [%clk] to a freshly added node.

        The duration comes from ChessGameState, which records it at the instant
        the move is confirmed. Reading it from there rather than measuring it
        here is what keeps the live PGN and the stored PGN reporting the same
        number for the same move.

        Args:
            node: The node just added for the move.
            move_index: Index of the move in the state's move stack.

        """
        durations = self._state.move_durations_ms
        duration_ms = durations[move_index] if move_index < len(durations) else None

        clock_seconds = None
        if move_index == len(self._state.move_stack) - 1:
            clock_seconds = self._clock_seconds_for_latest_move()

        annotate_node_times(node, clock_seconds=clock_seconds, duration_ms=duration_ms)

    def _sync_pgn_tree(self) -> None:
        """Synchronize PGN game tree with current board state.

        Detects whether a move was added or taken back by comparing move counts,
        then updates the PGN tree accordingly:
        - Move added: Add variation to current node
        - Takeback: Navigate to parent node
        - Reset to 0 moves: Create fresh PGN tree (new game)
        """
        move_stack = self._state.move_stack
        current_move_count = len(move_stack)

        # New game detection: went from having moves to having none
        if current_move_count == 0 and self._last_move_count > 0:
            log.debug("[ChessGameService] Move count went to 0, starting fresh PGN")
            self._pgn_game = chess.pgn.Game()
            self._pgn_node = self._pgn_game
            self._last_move_count = 0
            return

        if current_move_count > self._last_move_count:
            # Move(s) added - add to PGN tree
            # Handle case where multiple moves were added (shouldn't happen normally)
            for i in range(self._last_move_count, current_move_count):
                move = move_stack[i]
                self._pgn_node = self._pgn_node.add_variation(move)
                self._annotate_move_time(self._pgn_node, i)

        elif current_move_count < self._last_move_count:
            # Takeback - navigate back in tree AND remove the taken-back moves
            moves_to_pop = self._last_move_count - current_move_count
            for _ in range(moves_to_pop):
                parent = self._pgn_node.parent
                if parent is not None:
                    # Remove the current node from its parent's variations
                    # This ensures the PGN export reflects the takeback
                    parent.remove_variation(self._pgn_node)
                    self._pgn_node = parent
                else:
                    # Already at root, can't go further back
                    break

        # If move count is same but position changed, this is likely a set_position
        # which should be handled by new_game(). Log a warning.
        elif current_move_count == self._last_move_count and current_move_count > 0:
            # Position changed without move count change - could be set_position
            # without calling new_game(). Rebuild tree from scratch as fallback.
            log.debug(
                "[ChessGameService] Position changed without move count change, rebuilding PGN tree"
            )
            self._rebuild_pgn_tree()

        self._last_move_count = current_move_count

    def _rebuild_pgn_tree(self) -> None:
        """Rebuild PGN tree from scratch based on current move stack.

        Fallback for cases where incremental update isn't possible
        (e.g., set_position called mid-game without new_game).
        """
        self._pgn_game = chess.pgn.Game()
        self._pgn_node = self._pgn_game

        for index, move in enumerate(self._state.move_stack):
            self._pgn_node = self._pgn_node.add_variation(move)
            self._annotate_move_time(self._pgn_node, index)

        self._last_move_count = len(self._state.move_stack)

    def _on_position_change(self) -> None:
        """Called when position changes. Updates PGN tree and broadcasts to web."""
        # Sync PGN tree with board state
        self._sync_pgn_tree()

        fen = self._state.fen

        # Write FEN log for backwards compatibility (Chromecast, etc)
        try:
            self._collaborators.write_fen(fen)
        except OSError as e:
            log.warning("[ChessGameService] Could not write the FEN log: %s", e)

        # Broadcast to web clients
        self.broadcast_state()

    def _on_game_over(self, _result: str, _termination: str) -> None:
        """Called when the game ends; re-broadcast so the web reflects game over.

        The position does not change when a game ends by a claimed draw or an
        external result, so the position-change broadcast (which already fired
        for the final move) carried game_over False. Re-broadcasting here makes
        the web's game_over/result/termination match the board. broadcast_state()
        reads the now-updated state, so the args are unused (the state is the
        single source of truth).
        """
        self.broadcast_state()

    def broadcast_state(self) -> None:
        """Broadcast current game state to web clients.

        Called after position changes and also after game end events
        (resignation, draw, flag) that don't change the position but
        do change the game_over/result status. A subscriber that is not
        listening is not an error; a defect raises to the caller, and the
        observer and listener dispatchers that call this log it with its
        traceback.
        """
        players = self._collaborators.players()
        move_stack = self._state.move_stack
        last_move = move_stack[-1].uci() if move_stack else None

        # Reconcile the pending move against the actual position. The pending
        # move is a side channel: GameManager sets it when an engine/Lichess
        # move is announced (blue "play this" arrow) and clears it via
        # MoveState.reset() once the move is played. If that clear is ever
        # missed, a stale pending (the move already on the board) lingers -
        # the web then draws a lone blue arrow and suppresses the green
        # best-move arrow. A genuine pending move is always legal in the
        # current position; a played or otherwise invalidated one is not
        # (its from-square is empty). Drop anything not currently legal so
        # this single broadcast point stays authoritative for all clients.
        # A from/to with no piece letter is a promotion still to be chosen
        # (a connected app's reply; the web picker supplies the piece), and
        # is kept while some legal move uses those squares.
        pending = self._collaborators.read_pending_move()
        if pending is not None:
            try:
                if not self._is_current_pending(chess.Move.from_uci(pending)):
                    self._collaborators.write_pending_move(None)
                    pending = None
            except ValueError:
                self._collaborators.write_pending_move(None)
                pending = None

        # Always include the authoritative per-ply positions so the web
        # navigates and lists history by these server-computed FENs/SANs
        # instead of replaying the PGN in the browser. This is the single
        # source of truth for both variants: chess.js is no longer used on
        # the web, and it mis-computes Chess960 castling in any case.
        chess960 = bool(self._state.chess960)
        # Each entry also carries the board's evaluation and best move for
        # that ply. The web has no engine of its own by default, so this is
        # the only source for the eval chart and the best-move arrow.
        from universalchess.services.analysis import (
            annotate_positions_with_analysis,
            get_analysis_service,
        )

        positions = annotate_positions_with_analysis(
            self._state.history_positions(),
            get_analysis_service().get_position_analysis,
        )

        # In-play warning for the web, mirroring the e-paper AlertWidget:
        # check takes priority over a queen threat (see
        # ChessGameState._notify_check_and_threats). Suppressed once the game
        # is over so a checkmate (which leaves the board in check) is shown as
        # game over, not as a transient "Check!" warning that would conflict
        # with the game-over panel.
        alert, alert_square = self._compute_alert()

        self._collaborators.broadcast(
            fen=self._state.fen,
            pgn=self.get_pgn(),
            turn="w" if self._state.turn == chess.WHITE else "b",
            move_number=(len(move_stack) // 2) + 1,
            last_move=last_move,
            game_over=self._state.is_game_over,
            result=self._state.result,
            termination=self._state.termination,
            # Join only at this display edge; PlayersState keeps name and
            # rating apart for the e-paper clock.
            white=format_player_label(players.white_name, players.white_rating),
            black=format_player_label(players.black_name, players.black_rating),
            pending_move=pending,
            chess960=chess960,
            start_fen=self._state.start_fen,
            positions=positions,
            alert=alert,
            alert_square=alert_square,
            board_from_black=self._collaborators.diagram_orientation().board_from_black,
        )

    def _is_current_pending(self, pending: chess.Move) -> bool:
        """Whether a pending move still applies to the current position.

        A complete move must be legal. A pawn move to the last rank without a
        piece must match the squares of a legal promotion.
        """
        legal_moves = self._state.legal_moves
        if pending in legal_moves:
            return True
        if pending.promotion is not None:
            return False
        return any(
            move.promotion is not None
            and move.from_square == pending.from_square
            and move.to_square == pending.to_square
            for move in legal_moves
        )

    def _compute_alert(self) -> tuple[str | None, str | None]:
        """Derive the current in-play warning for the web broadcast.

        Returns a (alert, alert_square) pair where alert is "check", "queen", or
        None, and alert_square is the algebraic square (e.g. "e8") the warning
        refers to (the checked king or the threatened queen), or None.

        Resolved through ChessGameState.current_alert(), the same call the e-paper
        AlertWidget path uses, so the web shows exactly the warnings the board does
        -- including honoring a warning the player has switched off, which a local
        re-derivation from the board would miss. Nothing is reported once the game
        is over, because a checkmate leaves the board in check yet must read as game
        over rather than a transient check warning.
        """
        if self._state.is_game_over:
            return None, None

        alert = self._state.current_alert()
        if alert is None:
            return None, None
        return alert.kind, chess.square_name(alert.target_square)


# -----------------------------------------------------------------------------
# Singleton instance
# -----------------------------------------------------------------------------

_instance: Lazy[ChessGameService] = Lazy(ChessGameService)


def get_chess_game_service() -> ChessGameService:
    """Get the singleton ChessGameService instance.

    Returns:
        The global ChessGameService instance.

    """
    return _instance.get()
