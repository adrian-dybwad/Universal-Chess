# Lichess Player
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# A player that connects to Lichess for online games. Moves come from
# the Lichess server (either from a remote human opponent or Lichess AI).
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

import chess

from universalchess.board import centaur
from universalchess.board.logging import log
from universalchess.i18n import t

from ..base import Player, PlayerConfig, PlayerState, PlayerType
from .api_errors import LichessFailure, classify_lichess_failure, lichess_api_errors

if TYPE_CHECKING:
    from .http_session import LichessConnection

# Pause between attempts to post a move, so a brief network drop can recover.
MOVE_RETRY_DELAY_SECONDS = 0.5

AUTHENTICATION_FAILURE_MESSAGE_KEYS: dict[LichessFailure, str] = {
    LichessFailure.TOKEN_REJECTED: "lichess.error.token_invalid",
    LichessFailure.HOST_BLOCKED: "lichess.error.unreachable",
    LichessFailure.UNREACHABLE: "lichess.error.unreachable",
    LichessFailure.REFUSED: "lichess.error.start_failed",
}


class LichessGameMode(Enum):
    """Lichess game modes."""

    NEW = auto()  # Seek a new game with specified parameters
    ONGOING = auto()  # Resume an ongoing game by ID
    CHALLENGE = auto()  # Accept or wait for a challenge
    ATTACH = auto()  # Watch for an ongoing game; do not post a seek


@dataclass
class LichessPlayerConfig(PlayerConfig):
    """Configuration for Lichess player.

    Attributes:
        name: Display name.
        color: The color this player plays (set after game starts).
        mode: Game mode (NEW, ONGOING, CHALLENGE, or ATTACH).
        time_minutes: Time control in minutes (for NEW mode).
        increment_seconds: Increment in seconds (for NEW mode).
        rated: Whether game is rated (for NEW mode).
        color_preference: Preferred color when seeking ('white', 'black', 'random').
        rating_range: Rating range for matchmaking (for NEW mode).
        game_id: Game ID to resume (for ONGOING mode).
        challenge_id: Challenge ID to accept (for CHALLENGE mode).
        challenge_direction: 'in' for incoming, 'out' for outgoing.
        account_id: Lichess credential id this slot plays as (``org:alice``).
            Empty uses the default (first) credential for back-compat; the
            token, host, and rating range are resolved at start().
        days: Days per turn for a correspondence seek. Zero is a real-time seek.

    """

    mode: LichessGameMode = LichessGameMode.NEW
    time_minutes: int = 10
    increment_seconds: int = 5
    rated: bool = False
    color_preference: str = "random"
    rating_range: str = ""
    game_id: str = ""
    challenge_id: str = ""
    challenge_direction: str = "in"
    account_id: str = ""
    days: int = 0


def ongoing_game_id(game: dict) -> str:
    """Id of one ``GET /api/account/playing`` nowPlaying row.

    Lichess JSON uses ``gameId``. A snake_case converter or a truncated object
    may expose ``game_id`` or ``id`` instead. Empty means the row cannot be
    streamed.
    """
    if not game:
        return ""
    return str(game.get("gameId") or game.get("game_id") or game.get("id") or "")


def lichess_player_display_name(info: dict) -> str:
    """Visible name from a Board API player object (gameFull or nowPlaying).

    gameFull uses ``name`` (and ``id``); nowPlaying uses ``username``; an AI
    opponent may have only ``aiLevel``. ``name`` defaulting to Unknown made
    colour matching fail, so every unmatched game was treated as Black.
    """
    if not info:
        return ""
    for key in ("name", "username", "id"):
        value = info.get(key)
        if value:
            return str(value)
    level = info.get("aiLevel", info.get("ai_level", info.get("ai")))
    if level is not None and str(level) != "":
        return f"AI {level}"
    return ""


def _lichess_player_ids(info: dict) -> set:
    """Casefolded ids that can identify one side on gameFull."""
    ids = set()
    if not info:
        return ids
    for key in ("id", "name", "username"):
        value = info.get(key)
        if value:
            ids.add(str(value).casefold())
    return ids


def lichess_side_is_white(color) -> bool:
    """True when a nowPlaying / gameFull colour value means White.

    berserk may yield an enum (``.value``) or mixed case. Comparing to the
    string ``white`` labelled every other encoding as Black.
    """
    if color is None:
        return False
    text = getattr(color, "value", color)
    return str(text).strip().lower() == "white"


def server_move_list_delta(previous: str, current: str):
    """Compare two Lichess ``moves`` strings (space-separated UCI).

    Returns ``(removed_count, added_ucis)``. A takeback is a shorter prefix;
    a new ply appends; a different continuation removes then adds.
    """
    prev = previous.split() if previous else []
    curr = current.split() if current else []
    i = 0
    limit = min(len(prev), len(curr))
    while i < limit and prev[i].lower() == curr[i].lower():
        i += 1
    return len(prev) - i, curr[i:]


_TERMINAL_STATUS = frozenset(
    {
        "mate",
        "resign",
        "draw",
        "stalemate",
        "aborted",
        "nostart",
        "outoftime",
        "timeout",
        "unknownfinish",
        "cheat",
        "variantend",
    }
)
_UNFINISHED_STATUS = frozenset({"aborted", "nostart"})
_TERMINATION_BY_STATUS = {
    "mate": "CHECKMATE",
    "resign": "RESIGN",
    "draw": "DRAW",
    "stalemate": "STALEMATE",
    "aborted": "ABORTED",
    "nostart": "NOSTART",
    "outoftime": "TIMEOUT",
    "timeout": "TIMEOUT",
    "unknownfinish": "UNKNOWNFINISH",
    "cheat": "CHEAT",
    "variantend": "VARIANTEND",
}


def lichess_status_name(status) -> str:
    """Lowercase Lichess GameStatus name.

    Board API NDJSON sends a string. Converters may emit ``{name, id}`` or an
    object with ``name``. A dict stringified into a repr is not in the terminal
    set, which is how abort used to be ignored.
    """
    if status is None:
        return ""
    if isinstance(status, dict):
        return str(status.get("name") or status.get("id") or "").lower()
    name = getattr(status, "name", None)
    if name is not None and not isinstance(status, (str, bytes)):
        return str(name).lower()
    return str(status).lower()


def lichess_terminal_result(status, winner=None):
    """PGN result and termination for a Lichess status, or ``(None, None)``.

    Abort and noStart use ``*`` (unfinished). Returning None for those skipped
    the game-over callback, so the board stayed in a live game.
    """
    name = lichess_status_name(status)
    if name not in _TERMINAL_STATUS:
        return None, None
    termination = _TERMINATION_BY_STATUS.get(name, name.upper())
    if name in _UNFINISHED_STATUS:
        return "*", termination
    if name in ("draw", "stalemate"):
        return "1/2-1/2", termination
    side = str(winner).lower() if winner else ""
    if side == "white":
        return "1-0", termination
    if side == "black":
        return "0-1", termination
    if name == "unknownfinish":
        return "*", termination
    return "1/2-1/2", termination


def lichess_event_status_and_winner(event: dict):
    """Status and winner from a Board API ``gameFull`` or ``gameState``.

    ``gameFull`` nests both on ``state``; a later ``gameState`` has them at
    the top level. Winner on the outer gameFull object is not the game result.
    """
    inner = event.get("state") if isinstance(event, dict) else None
    payload = inner if isinstance(inner, dict) else event
    return payload.get("status", ""), payload.get("winner")


class LichessPlayer(Player):
    """A player that connects to Lichess for online games.

    This player represents the remote opponent. Moves come from the
    Lichess server via HTTP streaming.

    Move Flow (when it's this player's turn):
    1. Stream receives move from server, stores as pending_move
    2. Notifies via lichess_move_callback for LED display
    3. on_piece_event() forms move from lift/place
    4. If move matches pending_move - submits via move_callback
    5. If move doesn't match - board needs correction, no submission

    Joining a game that already has several plies is not that flow: the first
    snapshot catches up the logical board and asks for a physical setup.


    Thread Model:
    - start() authenticates and begins seek/stream
    - Event and poll threads attach a seek-take even if seek() never returns
    - Incoming challenges are offered on a worker so the event loop stays free
    - Stream thread receives remote moves and stores them
    - Piece events validate execution and submit
    """

    def __init__(
        self,
        config: LichessPlayerConfig | None = None,
        *,
        connect: Callable[[str, str], "LichessConnection"] | None = None,
    ):
        """Initialize the Lichess player.

        Args:
            config: Lichess configuration. If None, uses defaults.
            connect: Builds the connection ``start()`` uses from the account's
                token and host id. None uses ``create_lichess_connection``,
                imported at ``start()`` because berserk is optional.

        """
        super().__init__(config or LichessPlayerConfig())
        self._lichess_config: LichessPlayerConfig = self._config
        self._connect = connect

        # Lichess API client (berserk) and the connection that owns its session,
        # kept so stop() can abort streams berserk holds out of reach.
        self._client = None
        self._connection = None
        self._token = None
        # Rating range resolved from the bound account (used for matchmaking when
        # the config does not override it).
        self._account_range: str = ""
        self._host_id: str = ""

        # Game state
        self._game_id: str | None = None
        # The only game id that may be attached, when the start named one game
        # (an outgoing challenge waiting to be accepted). Empty lets a seek take
        # or a resume attach whatever game the account is playing.
        self._expected_game_id: str = ""
        # Games the account was already playing when a NEW seek started. Opening
        # the event stream emits gameStart for those (correspondence, a phone
        # game); the poller would attach the first of them too. Neither is the
        # seek that was just posted.
        self._preexisting_game_ids: set = set()
        # Board API ``speed`` from gameFull / gameStart / nowPlaying. Used to
        # leave correspondence without abort or resign.
        self._speed: str | None = None
        self._player_is_white: bool | None = None  # Is the LOCAL human white?
        self._current_turn_is_white: bool = True

        # Player info
        self._username: str = ""
        self._white_player: str = ""
        self._black_player: str = ""
        self._white_rating: str = ""
        self._black_rating: str = ""

        # Clock state (in seconds)
        self._white_time: int = 0
        self._black_time: int = 0
        self._time_control_callback = None

        # Move tracking for remote move detection
        self._remote_moves: str = ""
        self._last_processed_moves: str = ""
        # Distinguishes "no snapshot yet" from "opening snapshot, moves still
        # empty". A first snapshot with our own last ply must catch up; a live
        # first ply after an empty gameFull must stay on the pending path.
        self._move_snapshot_seen: bool = False
        # (ply count after the move, UCI) of the local move this board posted
        # and whose echo has not arrived. Only that ply is an echo: the same
        # account can move from lichess.org or the app, and colour alone
        # cannot tell those plies from this board's.
        self._sent_move: tuple[int, str] | None = None

        # Pending move from server (for validation)
        self._pending_move: chess.Move | None = None

        # Threading
        self._should_stop = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._seek_thread: threading.Thread | None = None
        self._event_thread: threading.Thread | None = None
        self._match_thread: threading.Thread | None = None
        self._state_lock = threading.Lock()

        # Callbacks for game events
        self._on_game_connected: Callable | None = None
        self._clock_callback: Callable[[int, int, str], None] | None = None
        self._game_info_callback: Callable[[str, str, str, str], None] | None = None
        self._game_over_callback: Callable[[str, str, str | None], None] | None = None
        self._takeback_offer_callback: Callable[[Callable, Callable], None] | None = None
        self._draw_offer_callback: Callable[[Callable, Callable], None] | None = None
        self._challenge_offer_callback = None
        self._challenge_prompt_lock = threading.Lock()
        self._challenge_prompt_open = False
        self._remote_takeback_callback = None
        self._history_catch_up_callback = None
        self._info_message_callback: Callable[[str], None] | None = None
        self._confirm_move_callback: Callable[[chess.Move, int], bool] | None = None

    @property
    def player_type(self) -> PlayerType:
        """Moves arrive from outside; the local human transcribes them."""
        return PlayerType.REMOTE

    @property
    def requires_rebuild_on_new_game(self) -> bool:
        """Still attached to the remote game after a local board-reset."""
        return True

    @property
    def pending_move(self) -> chess.Move | None:
        """The move from Lichess server waiting to be executed on the board."""
        return self._pending_move

    @property
    def game_id(self) -> str | None:
        """Current Lichess game ID."""
        return self._game_id

    @property
    def white_player(self) -> str:
        """White player's username."""
        return self._white_player

    @property
    def black_player(self) -> str:
        """Black player's username."""
        return self._black_player

    @property
    def white_rating(self) -> str:
        """White player's rating."""
        return self._white_rating

    @property
    def black_rating(self) -> str:
        """Black player's rating."""
        return self._black_rating

    def set_on_game_connected(self, callback: Callable) -> None:
        """Set callback for when game is connected and ready."""
        self._on_game_connected = callback

    def set_clock_callback(self, callback: Callable[[int, int, str], None]) -> None:
        """Set callback for remaining seconds (white, black) and the ticking side."""
        self._clock_callback = callback

    def set_game_info_callback(self, callback: Callable[[str, str, str, str], None]) -> None:
        """Set callback for game info (white_player, white_rating, black_player, black_rating)."""
        self._game_info_callback = callback

    def bind_remote_session(
        self,
        *,
        clock_callback: Callable[[int, int, str], None] | None = None,
        game_info_callback: Callable[[str, str, str, str], None] | None = None,
        time_control_callback=None,
    ) -> None:
        """Wire ProtocolManager time-control, remaining, and name updates."""
        if clock_callback is not None:
            self.set_clock_callback(clock_callback)
        if game_info_callback is not None:
            self.set_game_info_callback(game_info_callback)
        if time_control_callback is not None:
            self._time_control_callback = time_control_callback

    def set_game_over_callback(self, callback: Callable[[str, str, str | None], None]) -> None:
        """Set callback for game over (result, termination_type, winner).

        Args:
            callback: Called when game ends with (result, termination, winner).
                result: "1-0", "0-1", or "1/2-1/2"
                termination: "mate", "resign", "timeout", "draw", etc.
                winner: "white", "black", or None for draw

        """
        self._game_over_callback = callback

    def set_takeback_offer_callback(self, callback: Callable[[Callable, Callable], None]) -> None:
        """Set callback for takeback offer from opponent.

        Args:
            callback: Called with (accept_fn, decline_fn) when opponent offers takeback.
                Caller should show menu and call accept_fn() or decline_fn().

        """
        self._takeback_offer_callback = callback

    def set_draw_offer_callback(self, callback: Callable[[Callable, Callable], None]) -> None:
        """Set callback for draw offer from opponent.

        Args:
            callback: Called with (accept_fn, decline_fn) when opponent offers draw.
                Caller should show menu and call accept_fn() or decline_fn().

        """
        self._draw_offer_callback = callback

    def set_confirm_move_callback(self, callback: Callable[[chess.Move, int], bool]) -> None:
        """Set the correspondence confirm hook.

        Called with ``(move, remaining_plies)`` after a local ply is on the
        board and before ``make_move``. Return True to post; False after the
        hook has rewound to ``remaining_plies`` (the stack Lichess still has).
        Timed games never call this.
        """
        self._confirm_move_callback = callback

    def set_challenge_offer_callback(self, callback) -> None:
        """Set callback for an incoming challenge while seeking.

        A seek is the board's terms. A challenge is the opponent's. The
        callback is (offer, accept_fn, decline_fn); it must show those terms
        and call one of the functions. No callback leaves the challenge pending.
        """
        self._challenge_offer_callback = callback

    def set_remote_takeback_callback(self, callback) -> None:
        """Called with remaining half-move count when the server shortens the line.

        Lichess takeback (and a recapture line) streams a shorter ``moves``
        string. The game must pop to that count; this player cannot.
        """
        self._remote_takeback_callback = callback

    def set_history_catch_up_callback(self, callback) -> None:
        """Called with the new UCIs when the first snapshot, or a later gap,
        is more than a single live ply, and with one UCI for a local-colour
        ply this board did not post.

        Joining an ongoing game streams the moves already played. Those are
        not a single forced move from the opening, including the case where
        the only ply is ours (an echo would drop it and leave the opening).
        A ply made from lichess.org or the app by the same account is not on
        the logical board either. The game must replay them and ask for a
        physical setup.
        """
        self._history_catch_up_callback = callback

    def set_info_message_callback(self, callback: Callable[[str], None]) -> None:
        """Set callback for informational messages to display.

        Args:
            callback: Called with message string to show on display.

        """
        self._info_message_callback = callback

    def _resolve_account(self):
        """Resolve the bound account's token and rating range for this slot.

        Resolution order (each a deliberate fallback):
        1. the account bound to this slot (``config.account_id``);
        2. the default (first) account, used when the slot is unbound or its
           bound account was deleted -- keeps a saved setup playable rather than
           failing on a stale id;
        3. the legacy single ``[lichess]`` token (via ``centaur.get_lichess_api``)
           for a board that has a token but no migrated accounts yet.

        Returns:
            A ``(token, rating_range)`` tuple; ``rating_range`` is '' when the
            account has none (matchmaking then uses the config/global default).

        """
        from .accounts import (
            default_lichess_credential,
            get_lichess_credential,
            host_id_of,
            legacy_lichess_host_id,
        )

        if self._lichess_config.account_id:
            account = get_lichess_credential(self._lichess_config.account_id)
            if account is None:
                log.warning(
                    f"[LichessPlayer] Bound account '{self._lichess_config.account_id}' not found"
                )
                self._host_id = ""
                return "", ""
        else:
            account = default_lichess_credential()
        if account is not None:
            self._host_id = host_id_of(account)
            return account.get("api_token", ""), account.get("range", "")
        self._host_id = legacy_lichess_host_id()
        return centaur.get_lichess_api(), ""

    def start(self) -> bool:
        """Start the Lichess connection and game.

        Authenticates with Lichess API, then starts the appropriate
        game flow based on config.mode (NEW, ONGOING, CHALLENGE, or ATTACH).

        Returns:
            True if connection started successfully, False on error.

        """
        log.info("[LichessPlayer] Starting Lichess player")
        if self._should_stop.is_set():
            return False
        self._set_state(PlayerState.INITIALIZING)
        self._report_status(t("lichess.status.connecting"))

        # Resolve the API token (and rating range) from the bound account.
        self._token, self._account_range = self._resolve_account()
        if not self._token or self._token == "tokenhere":  # noqa: S105 # nosec B105 - placeholder sentinel, not a secret
            log.error("[LichessPlayer] No valid API token configured")
            self._set_state(PlayerState.ERROR, t("lichess.error.no_token_configured"))
            return False

        # Initialize berserk client
        try:
            connect = self._connect
            if connect is None:
                from .match import create_lichess_connection as connect

            # Published from a local: stop() runs on the key thread and clears
            # both attributes, so reading self._connection back here could find
            # the None it just wrote and fail the start as an API error rather
            # than the cancel it is.
            connection = connect(self._token, self._host_id)
        except ImportError:
            log.error("[LichessPlayer] berserk library not installed")  # noqa: TRY400 - an optional package is missing, not a defect
            self._set_state(PlayerState.ERROR, t("lichess.error.berserk_missing"))
            return False
        self._connection = connection
        self._client = client = connection.client

        # BACK can run on the key thread while this start() is still on the
        # main thread. If stop() already ran, do not authenticate or post a seek.
        if self._abandon_start():
            return False

        # Authenticate and get user info
        self._report_status("Authenticating...")
        try:
            user_info = client.account.get()
        except lichess_api_errors() as e:
            if self._should_stop.is_set():
                self._close_http_session()
                return False
            log.error(f"[LichessPlayer] Authentication failed: {e}")  # noqa: TRY400 - Lichess refused or was unreachable, not a defect
            failure = classify_lichess_failure(e)
            self._set_state(PlayerState.ERROR, t(AUTHENTICATION_FAILURE_MESSAGE_KEYS[failure]))
            return False
        self._username = user_info.get("username", "")
        # Update config name to use Lichess username
        self._config.name = self._username or "Lichess"
        log.info(f"[LichessPlayer] Authenticated as: {self._username}")

        if self._abandon_start():
            return False

        # Start appropriate game flow
        if self._lichess_config.mode == LichessGameMode.NEW:
            return self._start_new_game()
        if self._lichess_config.mode == LichessGameMode.ONGOING:
            return self._start_ongoing_game()
        if self._lichess_config.mode == LichessGameMode.CHALLENGE:
            return self._start_challenge()
        if self._lichess_config.mode == LichessGameMode.ATTACH:
            return self._attach_without_seek()

        return False

    def stop(self) -> None:
        """Stop the Lichess connection and cleanup.

        Aborts the in-flight Board API streams before joining their threads.
        Lichess keeps a lobby seek alive until the streamed ``board.seek`` POST
        connection closes, and those threads are blocked reading it, so joining
        first would simply time out and leave the seek listed.
        """
        log.info("[LichessPlayer] Stopping Lichess player")
        self._should_stop.set()
        self._close_http_session()

        # Wait for threads to finish
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_thread.join(timeout=2.0)
        if self._seek_thread and self._seek_thread.is_alive():
            self._seek_thread.join(timeout=2.0)
        if self._event_thread and self._event_thread.is_alive():
            self._event_thread.join(timeout=2.0)
        if self._match_thread and self._match_thread.is_alive():
            self._match_thread.join(timeout=2.0)

        self._set_state(PlayerState.STOPPED)
        log.info("[LichessPlayer] Lichess player stopped")

    def _close_http_session(self) -> None:
        """Abort in-flight Board API streams (seek, events, game), then close.

        Aborting is what cancels the seek. ``Session.close()`` alone only clears
        idle pooled connections, so the streamed ``POST /api/board/seek`` -- which
        is checked out and blocked in a read on the seek thread -- survived it and
        Lichess kept listing the seek after BACK.
        """
        connection = self._connection
        self._connection = None
        self._client = None
        if connection is None:
            return
        aborted = connection.close()
        if aborted:
            log.info(f"[LichessPlayer] Aborted {aborted} in-flight Lichess stream(s)")

    def _abandon_start(self) -> bool:
        """True when stop() ran during start(); drop any client created after.

        stop() on the key thread can beat client creation, so there is no
        session to close. Returning here is what prevents a seek after BACK.
        """
        if not self._should_stop.is_set():
            return False
        self._close_http_session()
        return True

    def _do_request_move(self, _board: chess.Board) -> None:
        """Request a move from this player.

        If a pending move exists (received from server), displays LEDs.
        Resets piece event tracking for the new turn.

        Args:
            _board: Current chess position.

        """
        self._lifted_squares = []

        if self._pending_move:
            log.info(f"[LichessPlayer] Displaying pending move: {self._pending_move.uci()}")
            if self._pending_move_callback:
                self._pending_move_callback(self._pending_move)
        else:
            log.debug("[LichessPlayer] request_move called - waiting for server move")

    def _on_move_formed(self, move: chess.Move) -> None:
        """Validate formed move matches server's move.

        Only submits if the move matches the pending move from server.
        If it doesn't match, the board state is wrong and needs correction.

        Handles destination-only moves (from_square == to_square) which indicate
        a missed lift event. If the destination matches the pending move's to_square,
        we trust the move was executed correctly.

        Args:
            move: The formed move from piece events.

        """
        log.debug(f"[LichessPlayer] Move formed: {move.uci()}")

        if self._pending_move is None:
            # No move from server yet - user moved pieces prematurely
            log.warning("[LichessPlayer] Move formed but no pending move from server")
            self._report_error("move_mismatch")
            return

        if self._submit_if_transcribes(move, self._pending_move):
            return

        # Doesn't match - board needs correction
        log.warning(
            f"[LichessPlayer] Move {move.uci()} does not match server {self._pending_move.uci()}"
        )
        self._report_error("move_mismatch")

    def on_pending_move_played_from_board(self) -> None:
        """Forget the server move the game is playing from the board; see the base hook."""
        self._pending_move = None
        super().on_pending_move_played_from_board()

    def on_move_made(self, move: chess.Move, board: chess.Board) -> None:
        """Notification that a move was made on the board.

        Clears pending state. For the local player's moves, sends to Lichess.

        Args:
            move: The move that was made.
            board: Board state after the move.

        """
        # Clear pending state
        self._pending_move = None
        self._lifted_squares = []

        # If this was the remote player's move (this player's move), don't send to server
        # The move came FROM the server, so we don't echo it back
        # on_move_made is called for ALL moves, so we need to check whose move it was
        # The board.turn is now the NEXT player's turn, so if it's our color, the last move was opponent's
        if board.turn == self._color:
            # Last move was the local human's — confirm correspondence, then post.
            log.info(f"[LichessPlayer] Sending local player's move to server: {move.uci()}")
            if self.is_correspondence and self._confirm_move_callback is not None:
                remaining_plies = max(0, len(board.move_stack) - 1)
                if not self._confirm_move_callback(move, remaining_plies):
                    log.info("[LichessPlayer] Correspondence move cancelled")
                    return
            # Recorded before posting: the stream thread can deliver the echo
            # before make_move returns.
            self._sent_move = (len(board.move_stack), move.uci())
            self._send_move_to_server(move)
        else:
            # Last move was ours (remote player's) - came from server, don't echo
            log.debug(f"[LichessPlayer] Our move executed: {move.uci()}")

    def on_takeback(self, _board: chess.Board) -> None:
        """Notification that a takeback occurred.

        Clear any pending move since the position has changed and the
        server's move is no longer valid.
        """
        if self._pending_move is not None:
            log.info(f"[LichessPlayer] Takeback - clearing pending move {self._pending_move.uci()}")
            self._pending_move = None
            self._lifted_squares = []
        else:
            log.debug("[LichessPlayer] Takeback - no pending move to clear")

    def _send_move_to_server(self, move: chess.Move) -> None:
        """Send a move to the Lichess server, retrying while Lichess cannot take it.

        Only a Lichess or network failure is retried; a defect raises at once.

        Args:
            move: The move to send.

        """
        client = self._client
        if self._state != PlayerState.READY or client is None:
            log.warning(f"[LichessPlayer] Cannot send move - state is {self._state}")
            return

        move_uci = move.uci()

        retries = 3
        for attempt in range(retries):
            try:
                client.board.make_move(self._game_id, move_uci)
            except lichess_api_errors() as e:
                log.warning(f"[LichessPlayer] Move attempt {attempt + 1} failed: {e}")
                if attempt < retries - 1:
                    time.sleep(MOVE_RETRY_DELAY_SECONDS)
            else:
                log.debug("[LichessPlayer] Move sent successfully")
                return

        log.error(f"[LichessPlayer] Failed to send move after {retries} attempts")

    def on_new_game(self) -> None:
        """Board reset: leave the remote game so a rebuild can seek a new one.

        Timed games abort if still allowed, otherwise resign. Correspondence
        disconnects only. ``stop()`` only ends the stream, which would leave a
        clock opponent waiting in the abandoned Lichess game.
        """
        log.info("[LichessPlayer] New game notification - leaving remote game")
        self._pending_move = None
        self._lifted_squares = []
        self.leave_remote_game()

    def leave_remote_game(self) -> None:
        """Detach from the Lichess game.

        Timed games abort, or resign when abort is no longer legal.
        Correspondence is untimed; abort or resign would end a game the
        Human expects to resume from Ongoing Games.
        """
        client = self._client
        game_id = self._game_id
        if not game_id or client is None:
            return
        if self.is_correspondence:
            log.info(
                f"[LichessPlayer] Leaving correspondence game {game_id} without abort or resign"
            )
            return
        try:
            client.board.abort_game(game_id)
        except lichess_api_errors() as abort_error:
            log.info(f"[LichessPlayer] Abort not available ({abort_error}); resigning")
        else:
            log.info("[LichessPlayer] Aborted remote game")
            return
        try:
            client.board.resign_game(game_id)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Could not leave remote game: {e}")
        else:
            log.info("[LichessPlayer] Resigned remote game")

    @property
    def is_correspondence(self) -> bool:
        """True after the Board API named this game correspondence."""
        return self._speed == "correspondence"

    def _request_game_action(self, action: str, request: Callable[[Any, str], object]) -> bool:
        """Send one Board API request about the current game; False when it was not sent.

        Lichess or the network failing is a warning: the request is the
        Human's, and the game goes on whether or not Lichess takes it. A defect
        raises. The client and game id are read once, because stop() on the
        key thread can clear them between a check and the call.

        Args:
            action: What is asked, for the log (e.g. "resign").
            request: Called with berserk's ``board`` API and the game id.

        """
        client = self._client
        game_id = self._game_id
        if not game_id or client is None:
            log.warning(f"[LichessPlayer] Cannot {action} - no active game")
            return False
        log.info(f"[LichessPlayer] Sending {action}")
        try:
            request(client.board, game_id)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Failed to {action}: {e}")
            return False
        return True

    def on_resign(self, _color: chess.Color) -> None:
        """Resign the current game."""
        if self._state != PlayerState.READY:
            log.info(f"[LichessPlayer] Cannot resign - state is {self._state}")
            return
        self._request_game_action("resign", lambda board, game_id: board.resign_game(game_id))

    def on_draw_offer(self) -> None:
        """Offer a draw to the opponent."""
        self._request_game_action("draw offer", lambda board, game_id: board.offer_draw(game_id))

    def accept_draw(self) -> None:
        """Accept a draw offer from opponent.

        In the Lichess API, offering a draw while the opponent has offered one accepts it.
        """
        self._request_game_action("draw accept", lambda board, game_id: board.offer_draw(game_id))

    def decline_draw(self) -> None:
        """Decline a draw offer from opponent."""
        self._request_game_action(
            "draw decline", lambda board, game_id: board.decline_draw(game_id)
        )

    def accept_takeback(self) -> None:
        """Accept a takeback offer from opponent."""
        self._request_game_action(
            "takeback accept",
            lambda board, game_id: board.handle_takeback_offer(game_id, accept=True),
        )

    def decline_takeback(self) -> None:
        """Decline a takeback offer from opponent, with a chat line saying why."""
        declined = self._request_game_action(
            "takeback decline",
            lambda board, game_id: board.handle_takeback_offer(game_id, accept=False),
        )
        if declined:
            self._request_game_action(
                "takeback apology",
                lambda board, game_id: board.post_message(
                    game_id,
                    "Sorry, this external board doesn't handle takebacks well",
                    spectator=False,
                ),
            )

    @property
    def player_is_white(self) -> bool | None:
        """Whether the local Lichess account sits White, once the stream has said.

        None until ``_extract_player_info`` runs. Used to remap Human/Lichess
        slots and flip the board without reading a private attribute.
        """
        return self._player_is_white

    def abort_game(self) -> None:
        """Abort the current game (only valid in first few moves).

        Does not require READY: the stream can accept while the started splash
        is still up, and READY is set only after ``on_game_connected`` returns.
        """
        self._request_game_action("abort", lambda board, game_id: board.abort_game(game_id))

    def abort_remote_game(self) -> None:
        """In-game abort menu: abort only, no resign fallback."""
        self.abort_game()

    def supports_takeback(self) -> bool:
        """Lichess doesn't support takeback from external boards."""
        return False

    def get_info(self) -> dict:
        """Get information about this player."""
        info = super().get_info()
        info.update(
            {
                "game_id": self._game_id,
                "username": self._username,
                "white_player": self._white_player,
                "black_player": self._black_player,
                "white_rating": self._white_rating,
                "black_rating": self._black_rating,
                "description": "Lichess online game",
            }
        )
        return info

    # =========================================================================
    # Game Flow Methods - Private
    # =========================================================================

    def _listen_for_match(self) -> None:
        """Start the Board API event stream and ongoing-game poller.

        Does not post a seek. NEW adds a seek thread on top of this; ATTACH
        uses only these listeners so a boot resume can reconnect without
        listing a new game in the Lichess lobby.
        """
        self._event_thread = threading.Thread(
            target=self._event_stream_thread,
            name="lichess-events",
            daemon=True,
        )
        self._match_thread = threading.Thread(
            target=self._match_poll_thread,
            name="lichess-match-poll",
            daemon=True,
        )
        self._event_thread.start()
        self._match_thread.start()

    def _start_new_game(self) -> bool:
        """Start seeking a new game.

        Three threads run until a game id is known:

        * the Board API event stream (``gameStart``; incoming challenges are
          offered, not accepted, so the Human can refuse the opponent's terms);
        * ``board.seek``, which holds an HTTP stream open for the lobby hook;
        * a poller on ``games.get_ongoing``, because seek() often does not
          return after someone takes the hook (Lichess keeps sending
          keep-alives) and ``gameStart`` is a one-shot that can be missed.
        """
        if self._should_stop.is_set():
            return False
        days = int(self._lichess_config.days or 0)
        if days:
            log.info(f"[LichessPlayer] Seeking: correspondence {days}d")
        else:
            log.info(
                f"[LichessPlayer] Seeking: "
                f"{self._lichess_config.time_minutes}+{self._lichess_config.increment_seconds}"
            )
        self._report_status("Finding opponent...")
        self._record_preexisting_games()
        self._listen_for_match()
        self._seek_thread = threading.Thread(
            target=self._seek_game_thread,
            name="lichess-seek",
            daemon=True,
        )
        self._seek_thread.start()
        return True

    def _attach_without_seek(self) -> bool:
        """Reconnect to an ongoing game. Does not post ``board.seek``."""
        log.info("[LichessPlayer] Watching for an ongoing game (no seek)")
        self._report_status("Connecting...")
        self._listen_for_match()
        return True

    def _record_preexisting_games(self) -> None:
        """Snapshot nowPlaying ids so a NEW seek does not attach them.

        The Board API event stream emits gameStart for games the account is
        already playing as soon as it opens. The match poller would attach the
        first of those as if the seek had been taken. Observed on dgt-32:
        seeking 5+0 pulled correspondence ``arD6VE0v`` (six plies, Aug 18)
        onto the board before the seek POST had even returned.
        """
        self._preexisting_game_ids = set()
        client = self._client
        if client is None:
            return
        try:
            ongoing = client.games.get_ongoing(30)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Could not snapshot ongoing games: {e}")
            return
        ids = {ongoing_game_id(game) for game in (ongoing or [])}
        self._preexisting_game_ids = {game_id for game_id in ids if game_id}
        if self._preexisting_game_ids:
            log.info(
                f"[LichessPlayer] Ignoring {len(self._preexisting_game_ids)} "
                "pre-existing game(s) while seeking"
            )

    def _begin_game(self, game_id: str) -> bool:
        """Attach ``game_id`` and start the game stream at most once.

        While waiting for one chosen challenge, any other game the account is
        already playing (correspondence, a game running on the phone) is not
        the game the Human picked, so it is left alone rather than pulled onto
        the board. A NEW seek uses the same rule for ids that were already
        nowPlaying when the seek started (see ``_record_preexisting_games``).
        """
        if not game_id:
            return False
        if game_id in self._preexisting_game_ids:
            return False
        if self._expected_game_id and game_id != self._expected_game_id:
            return False
        with self._state_lock:
            if self._game_id or self._should_stop.is_set():
                return False
            self._game_id = game_id
        log.info(f"[LichessPlayer] Found game: {game_id}")
        self._start_game_stream()
        return True

    def _try_attach_ongoing_game(self) -> bool:
        """Attach the first nowPlaying game, if any."""
        client = self._client
        if self._game_id or client is None:
            return bool(self._game_id)
        try:
            ongoing = client.games.get_ongoing(30)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Error checking ongoing games: {e}")
            return False
        for game in ongoing or []:
            game_id = ongoing_game_id(game)
            if game_id and self._begin_game(game_id):
                self._record_game_speed(game)
                return True
        return False

    def _match_poll_thread(self):
        """Poll ongoing games until attached. Does not wait for seek()."""
        try:
            while not self._should_stop.is_set() and not self._game_id:
                if self._try_attach_ongoing_game():
                    return
                time.sleep(0.5)
        except Exception:
            # Thread entry point: a defect would otherwise reach only stderr.
            log.exception("[LichessPlayer] Ongoing-game poll failed")

    def _event_stream_thread(self):
        """Board incoming-event stream: gameStart and challenges.

        Challenge prompts block on the e-paper menu. They run on a worker so
        this loop can still attach a seek-take (``gameStart``) while the dialog
        is up.
        """
        client = self._client
        if client is None:
            return
        try:
            for event in client.board.stream_incoming_events():
                if self._should_stop.is_set() or self._game_id:
                    break
                if (event or {}).get("type") == "challenge":
                    threading.Thread(
                        target=self._offer_challenge_event,
                        args=(event,),
                        name="lichess-challenge-offer",
                        daemon=True,
                    ).start()
                    continue
                self._handle_incoming_event(event)
        except lichess_api_errors() as e:
            if not self._should_stop.is_set() and not self._game_id:
                log.warning(f"[LichessPlayer] Event stream ended: {e}")
        except Exception:
            # Thread entry point: a defect would otherwise reach only stderr.
            log.exception("[LichessPlayer] Event stream failed")

    def _offer_challenge_event(self, event: dict) -> None:
        """Entry point of the worker that holds one challenge prompt open."""
        try:
            self._handle_incoming_event(event)
        except Exception:
            # Thread entry point: a defect would otherwise reach only stderr.
            log.exception("[LichessPlayer] Challenge prompt failed")

    def _handle_incoming_event(self, event: dict) -> None:
        """React to one Board API event. Safe to call from tests."""
        if not event or self._should_stop.is_set():
            return
        etype = event.get("type")
        if etype == "gameStart":
            game = event.get("game") or {}
            if self._begin_game(ongoing_game_id(game) or str(game.get("id") or "")):
                self._record_game_speed(game)
            return
        if etype != "challenge" or self._lichess_config.mode != LichessGameMode.NEW:
            return
        if self._game_id:
            return
        challenge = event.get("challenge") or {}
        self._offer_incoming_challenge(challenge)

    def _offer_incoming_challenge(self, challenge: dict) -> None:
        """Ask the UI to Accept/Decline. Does not POST accept itself."""
        if self._game_id or self._should_stop.is_set():
            return
        if not self._challenge_is_incoming(challenge):
            return
        from .match import lichess_challenge_offer

        offer = lichess_challenge_offer(challenge)
        if offer is None:
            return
        callback = self._challenge_offer_callback
        if callback is None:
            log.info(f"[LichessPlayer] Incoming challenge {offer.challenge_id} left pending")
            return
        with self._challenge_prompt_lock:
            if self._challenge_prompt_open:
                log.info(
                    f"[LichessPlayer] Incoming challenge {offer.challenge_id} "
                    "deferred; prompt already open"
                )
                return
            self._challenge_prompt_open = True
        try:
            callback(
                offer,
                lambda: self._accept_incoming_challenge(offer.challenge_id),
                lambda: self._decline_incoming_challenge(offer.challenge_id),
            )
        finally:
            with self._challenge_prompt_lock:
                self._challenge_prompt_open = False

    def _accept_incoming_challenge(self, challenge_id: str) -> None:
        """POST accept, or decline if a seek-take already attached a game."""
        client = self._client
        if not challenge_id or client is None:
            return
        if self._game_id or self._should_stop.is_set():
            self._decline_incoming_challenge(challenge_id)
            return
        log.info(f"[LichessPlayer] Accepting incoming challenge: {challenge_id}")
        try:
            client.challenges.accept(challenge_id)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Could not accept challenge: {e}")

    def _decline_incoming_challenge(self, challenge_id: str) -> None:
        """POST decline so the web opponent is not left waiting."""
        client = self._client
        if not challenge_id or client is None:
            return
        log.info(f"[LichessPlayer] Declining incoming challenge: {challenge_id}")
        try:
            client.challenges.decline(challenge_id)
        except lichess_api_errors() as e:
            log.warning(f"[LichessPlayer] Could not decline challenge: {e}")

    def _challenge_is_incoming(self, challenge: dict) -> bool:
        """True when this account is the challenge destination."""
        dest = challenge.get("destUser") or {}
        dest_id = str(dest.get("id") or dest.get("name") or "").lower()
        if dest_id:
            return dest_id == (self._username or "").lower()
        return str(challenge.get("direction") or "").lower() == "in"

    def _seek_game_thread(self):
        """Post the lobby seek and hold the HTTP stream open.

        When Lichess closes the stream, poll once more in case the event
        stream missed gameStart. The match poller is already looking while
        this call blocks.
        """
        connection = self._connection
        if self._should_stop.is_set() or connection is None:
            return
        try:
            self._post_seek(connection)
            if not self._should_stop.is_set() and not self._game_id:
                self._try_attach_ongoing_game()
        except lichess_api_errors() as e:
            if self._seek_still_wanted():
                log.error(f"[LichessPlayer] Seek failed: {e}")  # noqa: TRY400 - Lichess refused or was unreachable, not a defect
                self._set_state(PlayerState.ERROR, t("lichess.error.seek_failed"))
        except Exception:
            # Thread entry point: a defect would otherwise reach only stderr,
            # and the board would wait on "Finding opponent..." for nothing.
            log.exception("[LichessPlayer] Seek failed")
            if self._seek_still_wanted():
                self._set_state(PlayerState.ERROR, t("lichess.error.seek_failed"))

    def _seek_still_wanted(self) -> bool:
        """Report whether no game is attached and the player has not been stopped."""
        return not self._should_stop.is_set() and not self._game_id

    def _post_seek(self, connection: "LichessConnection") -> None:
        """Post the lobby seek; a real-time seek blocks until Lichess closes it.

        A correspondence seek is answered at once, so its status is checked
        here: berserk is not in that path to turn an error status into an
        exception, and a rejected seek otherwise looked like one still waiting.
        """
        rated = self._lichess_config.rated
        # 'random' is a colour Lichess accepts in its own right. Passing None
        # for it instead dropped the field from the form entirely (requests
        # omits None values), so the seek said nothing about colour and relied
        # on the server's default for an absent parameter.
        color = self._lichess_config.color_preference.lower() or "random"
        rating_range = self._lichess_config.rating_range or self._account_range
        days = int(self._lichess_config.days or 0)
        if not days:
            connection.client.board.seek(
                int(self._lichess_config.time_minutes),
                int(self._lichess_config.increment_seconds),
                rated,
                color=color,
                rating_range=rating_range,
            )
            return

        from .match import LichessSeek, board_seek_form, lichess_base_url

        response = connection.session.post(
            f"{lichess_base_url(self._host_id)}/api/board/seek",
            data=board_seek_form(
                LichessSeek(
                    time_minutes=0,
                    increment_seconds=0,
                    color=color,
                    rated=rated,
                    rating_range=rating_range or "",
                    account_id=self._lichess_config.account_id or "",
                    host_id=self._host_id or "",
                    days=days,
                )
            ),
        )
        response.raise_for_status()

    def _start_ongoing_game(self) -> bool:
        """Resume an ongoing game."""
        self._game_id = self._lichess_config.game_id
        if not self._game_id:
            log.error("[LichessPlayer] No game_id provided for ONGOING mode")
            return False

        log.info(f"[LichessPlayer] Resuming game: {self._game_id}")
        self._start_game_stream()
        return True

    def _start_challenge(self) -> bool:
        """Join a challenge picked in the lobby: accept an incoming one, wait for an outgoing one.

        A challenge the board sent is not a game until the opponent accepts it,
        so streaming its id got ``404 No such game``, the stream thread ended,
        and the board was left playing locally against nothing. Waiting is what
        joining one means: an accepted challenge keeps its id, so the event
        stream and the ongoing poll attach that id once the opponent accepts.
        """
        challenge_id = self._lichess_config.challenge_id
        if not challenge_id:
            log.error("[LichessPlayer] No challenge_id provided")
            return False

        if self._lichess_config.challenge_direction != "in":
            log.info(f"[LichessPlayer] Waiting for challenge to be accepted: {challenge_id}")
            self._report_status(t("lichess.status.waiting_opponent"))
            self._expected_game_id = challenge_id
            self._listen_for_match()
            return True

        client = self._client
        if client is None:
            return False
        log.info(f"[LichessPlayer] Accepting challenge: {challenge_id}")
        self._report_status(t("lichess.status.accepting_challenge"))
        try:
            client.challenges.accept(challenge_id)
        except lichess_api_errors() as e:
            log.error(f"[LichessPlayer] Challenge handling failed: {e}")  # noqa: TRY400 - Lichess refused or was unreachable, not a defect
            self._set_state(PlayerState.ERROR, t("lichess.error.challenge_failed"))
            return False
        return self._begin_game(challenge_id)

    def _start_game_stream(self):
        """Start the game state streaming thread."""
        log.info(f"[LichessPlayer] Starting game stream: {self._game_id}")

        self._stream_thread = threading.Thread(
            target=self._game_stream_thread, name="lichess-stream", daemon=True
        )
        self._stream_thread.start()

    def _game_stream_thread(self):
        """Background thread for streaming game state from Lichess.

        Each event is handled inside its own boundary: a defect handling one
        (in this player or in a callback it calls) is logged with its traceback
        and the next event is still handled, so it does not end the game.
        """
        log.info(f"[LichessPlayer] Stream thread started for {self._game_id}")
        client = self._client
        if client is None:
            return

        try:
            for state in client.board.stream_game_state(self._game_id):
                if self._should_stop.is_set():
                    break
                try:
                    self._process_game_state(state)
                except Exception:
                    log.exception("[LichessPlayer] Failed to handle a game-stream event")
        except lichess_api_errors() as e:
            if not self._should_stop.is_set():
                log.error(f"[LichessPlayer] Stream error: {e}")  # noqa: TRY400 - Lichess or the network ended the stream, not a defect
                self._set_state(PlayerState.ERROR, t("lichess.error.stream_disconnected"))
        except Exception:
            # Thread entry point: a defect would otherwise reach only stderr.
            log.exception("[LichessPlayer] Game stream failed")
            if not self._should_stop.is_set():
                self._set_state(PlayerState.ERROR, t("lichess.error.stream_disconnected"))

        log.info("[LichessPlayer] Stream thread ended")

    def _process_game_state(self, state: dict):
        """Process a game state update from Lichess stream."""
        log.debug(f"[LichessPlayer] State update: {state}")

        # Handle chat line messages (skip for game state purposes)
        if "chatLine" in str(state):
            return

        # Handle opponent gone notification
        if "opponentGone" in str(state):
            return

        # Handle text messages (takeback requests, draw offers)
        if "text" in state:
            self._handle_text_message(state.get("text", ""))
            return

        # Extract player info from initial state
        if "white" in state and "black" in state:
            self._record_game_speed(state)
            self._apply_lichess_time_control(state)
            self._extract_player_info(state)

        # Extract moves and status from the payload that actually carries them.
        # gameFull nests both on ``state``; a later gameState has them at the top.
        if "state" in state:
            inner_state = state["state"]
            moves = inner_state.get("moves", "")
            # Check for takeback/draw offers in nested state
            if "wtakeback" in inner_state or "btakeback" in inner_state:
                self._handle_takeback_state(inner_state)
            if "wdraw" in inner_state or "bdraw" in inner_state:
                self._handle_draw_state(inner_state)
        else:
            inner_state = state
            moves = state.get("moves", "")
            # Check for takeback/draw offers
            if "wtakeback" in state or "btakeback" in state:
                self._handle_takeback_state(state)
            if "wdraw" in state or "bdraw" in state:
                self._handle_draw_state(state)

        moves = str(moves) if moves else ""

        # An empty gameFull has the same move list as the initial '' so a
        # change-only guard never marked the opening snapshot seen. The echo of
        # our first ply was then treated as a first snapshot and caught up.
        if moves != self._remote_moves or not self._move_snapshot_seen:
            self._sync_server_moves(moves)

        # Remaining and ticking side from this packet, after catch-up so a
        # pushed ply's board turn already matches. Pending opponent plies still
        # have the previous board turn; ticking_color is the move list.
        self._process_time_update(inner_state)

        status, winner = lichess_event_status_and_winner(state)
        self._check_game_status(status, winner)

    def _handle_text_message(self, message: str):
        """Handle text messages from Lichess (takeback, draw offers).

        Args:
            message: The text message from Lichess.

        """
        log.info(f"[LichessPlayer] Text message: {message}")

        message_lower = message.lower()

        if "takeback" in message_lower:
            # Opponent is requesting a takeback
            if self._takeback_offer_callback:
                log.info("[LichessPlayer] Takeback offer received, calling callback")
                self._takeback_offer_callback(self.accept_takeback, self.decline_takeback)
            else:
                # No callback - auto decline
                log.info("[LichessPlayer] No takeback callback, declining")
                self.decline_takeback()

        elif "offers draw" in message_lower or "draw offer" in message_lower:
            # Opponent is offering a draw
            if self._draw_offer_callback:
                log.info("[LichessPlayer] Draw offer received, calling callback")
                self._draw_offer_callback(self.accept_draw, self.decline_draw)
            # No callback - show info message but don't auto-accept/decline
            elif self._info_message_callback:
                self._info_message_callback("Draw offered")

    def _handle_takeback_state(self, state: dict):
        """Handle takeback offer state from Lichess.

        Args:
            state: State dict containing wtakeback/btakeback.

        """
        # Check if opponent has offered takeback
        opponent_offered = False
        if self._player_is_white:
            # We are white, opponent is black
            opponent_offered = state.get("btakeback", False)
        else:
            # We are black, opponent is white
            opponent_offered = state.get("wtakeback", False)

        if opponent_offered:
            if self._takeback_offer_callback:
                log.info("[LichessPlayer] Opponent takeback offer in state, calling callback")
                self._takeback_offer_callback(self.accept_takeback, self.decline_takeback)

    def _handle_draw_state(self, state: dict):
        """Handle draw offer state from Lichess.

        Args:
            state: State dict containing wdraw/bdraw.

        """
        # Check if opponent has offered draw
        opponent_offered = False
        if self._player_is_white:
            # We are white, opponent is black
            opponent_offered = state.get("bdraw", False)
        else:
            # We are black, opponent is white
            opponent_offered = state.get("wdraw", False)

        if opponent_offered:
            if self._draw_offer_callback:
                log.info("[LichessPlayer] Opponent draw offer in state, calling callback")
                self._draw_offer_callback(self.accept_draw, self.decline_draw)

    def _extract_player_info(self, state: dict):
        """Extract player information from game state."""
        white_info = state.get("white", {}) or {}
        black_info = state.get("black", {}) or {}

        self._white_player = lichess_player_display_name(white_info)
        self._white_rating = (
            "" if white_info.get("rating") is None else str(white_info.get("rating"))
        )
        self._black_player = lichess_player_display_name(black_info)
        self._black_rating = (
            "" if black_info.get("rating") is None else str(black_info.get("rating"))
        )

        local_ids = {self._username.casefold()} if self._username else set()
        if local_ids & _lichess_player_ids(white_info):
            self._player_is_white = True
            # This player represents the remote opponent (Black)
            self._color = chess.BLACK
        elif local_ids & _lichess_player_ids(black_info):
            self._player_is_white = False
            # This player represents the remote opponent (White)
            self._color = chess.WHITE

        log.info(
            f"[LichessPlayer] Players: {self._white_player} ({self._white_rating}) vs "
            f"{self._black_player} ({self._black_rating})"
        )
        log.info(f"[LichessPlayer] Local user is: {'White' if self._player_is_white else 'Black'}")
        log.info(
            f"[LichessPlayer] This player instance represents: {'White' if self._color == chess.WHITE else 'Black'}"
        )

        # Notify game info callback
        if self._game_info_callback:
            self._game_info_callback(
                self._white_player, self._white_rating, self._black_player, self._black_rating
            )

        # Replace the waiting splash with the started splash before READY. READY
        # fires on_all_players_ready (first-move request, clock); that must not
        # run while the panel still holds a modal "Waiting for game" splash.
        if self._on_game_connected:
            try:
                self._on_game_connected()
            except Exception:
                # Application code: the game is connected whatever the splash does.
                log.exception("[LichessPlayer] Error in on_game_connected")

        self._set_state(PlayerState.READY)

    def _record_game_speed(self, event: dict) -> None:
        """Remember Board API ``speed`` so leave can skip abort on correspondence.

        ``gameFull``, ``gameStart.game``, and nowPlaying all carry ``speed``.
        ``daysPerTurn`` is correspondence even when speed is omitted.
        """
        speed = event.get("speed")
        if isinstance(speed, str) and speed:
            self._speed = speed
        elif event.get("daysPerTurn") is not None:
            self._speed = "correspondence"

    def _apply_lichess_time_control(self, event: dict) -> None:
        """Install the Lichess Fischer (or untimed) control from ``gameFull``."""
        from .clock import time_control_from_lichess_event

        spec = time_control_from_lichess_event(event)
        if spec is None or self._time_control_callback is None:
            return
        self._time_control_callback(spec)

    def _process_time_update(self, state: dict):
        """Apply Lichess remaining times (milliseconds or timedelta).

        Remaining and whose clock is running come from the same packet: the
        move list names the side Lichess started, even while that ply is
        still pending on the physical board.

        The callback always gets the ticking side. Retrying a TypeError without
        it, for a two-argument callback, also re-ran a callback whose own body
        raised TypeError, applying one clock update twice.
        """
        from .clock import remaining_from_lichess_state, ticking_color_from_lichess_moves

        remaining = remaining_from_lichess_state(state)
        if remaining is None:
            return
        self._white_time, self._black_time = remaining
        if self._clock_callback:
            ticking = ticking_color_from_lichess_moves(str(state.get("moves") or ""))
            self._clock_callback(self._white_time, self._black_time, ticking)

    def _sync_server_moves(self, moves: str) -> None:
        """Apply a Lichess ``moves`` string: rewind takebacks, then new plies.

        The stream used to treat any change as a new last move. A takeback is
        a shorter prefix; without popping, Lichess and the board diverge.
        """
        first_snapshot = not self._move_snapshot_seen and not self._last_processed_moves
        self._move_snapshot_seen = True
        removed, added = server_move_list_delta(self._last_processed_moves, moves)
        self._remote_moves = moves
        if removed:
            log.info(f"[LichessPlayer] Server took back {removed} half-move(s)")
            self._pending_move = None
            remaining = len(moves.split()) if moves else 0
            if self._remote_takeback_callback:
                self._remote_takeback_callback(remaining)
            kept = self._last_processed_moves.split() if self._last_processed_moves else []
            self._last_processed_moves = " ".join(kept[: len(kept) - removed])
        if not added:
            self._last_processed_moves = moves
            return
        if first_snapshot or len(added) > 1:
            # First snapshot, or several plies at once (joining mid-game / a
            # gap). A single own ply on rejoin used to be ignored as an echo,
            # which left the logical board at the opening so later opponent
            # moves were applied from the wrong position. Live one-ply
            # replication still uses the pending path below.
            log.info(f"[LichessPlayer] Catching up {len(added)} half-move(s)")
            self._pending_move = None
            if self._history_catch_up_callback:
                self._history_catch_up_callback(added)
            self._last_processed_moves = moves
            return
        self._check_for_remote_move()

    def _check_for_remote_move(self):
        """Check if there's a new remote move to process."""
        if not self._remote_moves:
            return

        moves_list = self._remote_moves.split()
        if not moves_list:
            return

        last_move = moves_list[-1].lower()

        if self._remote_moves == self._last_processed_moves:
            return

        # Determine who made the last move
        move_count = len(moves_list)
        last_move_was_white = move_count % 2 == 1

        # Echo classification needs the local player's colour. Until player info
        # has been parsed (_player_is_white set) the move cannot be classified as
        # the opponent's move vs an echo of our own. Defer WITHOUT consuming it
        # (leave _last_processed_moves unchanged) so it is re-evaluated once the
        # colour is known, rather than fabricating a possibly-self-echo pending move.
        if self._player_is_white is None:
            log.warning(
                f"[LichessPlayer] Deferring remote move {last_move}: local colour not yet known"
            )
            return

        self._last_processed_moves = self._remote_moves

        if self._player_is_white == last_move_was_white:
            # The local player's colour. An echo only when it is the ply this
            # board posted; any other was made on lichess.org or the app and is
            # not on the logical board. Dropping it as an echo left the board a
            # ply behind, so the opponent's reply was lit on the local player's
            # turn and could not be played.
            sent_move, self._sent_move = self._sent_move, None
            if sent_move == (move_count, last_move):
                log.debug(f"[LichessPlayer] Ignoring echo of local move: {last_move}")
                return
            log.info(f"[LichessPlayer] Local move made off the board: {last_move}")
            self._pending_move = None
            if self._history_catch_up_callback:
                self._history_catch_up_callback([last_move])
            return

        log.info(f"[LichessPlayer] Remote move from server: {last_move}")
        self._hold_remote_move(last_move)

    def _hold_remote_move(self, uci: str) -> None:
        """Hold the opponent's move until piece events confirm it, and light it.

        Only parsing is guarded: a defect in the LED callback was once reported
        as an invalid move from Lichess.
        """
        try:
            move = chess.Move.from_uci(uci)
        except ValueError as e:
            log.error(f"[LichessPlayer] Invalid move from Lichess: {uci}: {e}")  # noqa: TRY400 - malformed server data, not a defect
            return
        self._pending_move = move
        if self._pending_move_callback:
            self._pending_move_callback(move)

    def _check_game_status(self, status, winner=None):
        """Check game status and handle game end conditions.

        Fires game over callback with result, termination type, and winner.
        Abort and noStart use result ``*`` so the board ends; skipping the
        callback left clocks running and never offered Lobby / Seek.
        """
        result, termination = lichess_terminal_result(status, winner)
        if result is None:
            return
        if self._state == PlayerState.STOPPED:
            return

        log.info(f"[LichessPlayer] Game ended: {lichess_status_name(status)}")
        side = str(winner).lower() if winner else None
        log.info(
            f"[LichessPlayer] Game result: {result}, termination: {termination}, winner: {side}"
        )

        try:
            from universalchess.board import board

            board.beep(board.SOUND_WRONG_MOVE)
        except Exception:
            # The sound is cosmetic; a failure must not skip ending the game below.
            log.exception("[LichessPlayer] Game-over sound failed")

        if self._game_over_callback:
            try:
                self._game_over_callback(result, termination, side)
            except Exception:
                # Application code: the player stops whatever the callback does.
                log.exception("[LichessPlayer] Error in game_over_callback")

        self._set_state(PlayerState.STOPPED)


def create_lichess_player(
    mode: LichessGameMode = LichessGameMode.NEW,
    time_minutes: int = 10,
    increment_seconds: int = 5,
    rated: bool = False,
    color: str = "random",
    game_id: str = "",
    challenge_id: str = "",
) -> LichessPlayer:
    """Factory function to create a Lichess player.

    Args:
        mode: Game mode (NEW, ONGOING, CHALLENGE).
        time_minutes: Time control in minutes.
        increment_seconds: Increment in seconds.
        rated: Whether game is rated.
        color: Preferred color ('white', 'black', 'random').
        game_id: Game ID for ONGOING mode.
        challenge_id: Challenge ID for CHALLENGE mode.

    Returns:
        Configured LichessPlayer instance.

    """
    config = LichessPlayerConfig(
        name="Lichess",
        mode=mode,
        time_minutes=time_minutes,
        increment_seconds=increment_seconds,
        rated=rated,
        color_preference=color,
        game_id=game_id,
        challenge_id=challenge_id,
    )

    return LichessPlayer(config)


def lichess_player_from_seek(seek, *, color, join=None) -> LichessPlayer:
    """Build the Lichess player from seek params and optional lobby join.

    ``seek`` is :class:`~universalchess.players.lichess.match.LichessSeek`
    (clock, rated, color preference, account, rating range). ``join`` is the
    stash from PLAY / New Game / Ongoing / Challenge (``mode``, ``game_id``,
    ``challenge_id``, ``challenge_direction``). Omitting ``join`` attaches an
    ongoing game if one exists and does **not** post a seek (piece lift, boot
    resume). PLAY and New Game stash ``mode`` NEW.
    """
    join = join or {}
    mode = join.get("mode") or LichessGameMode.ATTACH
    return LichessPlayer(
        LichessPlayerConfig(
            name="Lichess",
            color=color,
            mode=mode,
            time_minutes=seek.time_minutes,
            increment_seconds=seek.increment_seconds,
            rated=seek.rated,
            color_preference=seek.color,
            rating_range=seek.rating_range,
            game_id=join.get("game_id", "") or "",
            challenge_id=join.get("challenge_id", "") or "",
            challenge_direction=join.get("challenge_direction", "in") or "in",
            account_id=seek.account_id,
            days=int(getattr(seek, "days", 0) or 0),
        )
    )
