# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Game state broadcast service using Unix domain sockets.

Provides real-time game state updates from the main application to the web
application. Uses a Unix socket for secure, low-latency IPC.

Architecture:
    Main app (publisher) -> Unix socket -> Web app (subscriber) -> SSE -> Browsers

Message format (JSON):
    {
        "type": "game_state",
        "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "pgn": "1. e4 e5 2. Nf3 ...",
        "turn": "w",
        "move_number": 1,
        "last_move": "e2e4",
        "game_over": false,
        "result": null,
        "white": "Human",
        "black": "Stockfish",
        "timestamp": 1703577600.123
    }

Security:
    - Socket file permissions restrict access to the `pi` user
    - No network exposure (Unix socket only)
    - OS-level authentication via file ownership
"""

import contextlib
import json
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from universalchess.utils.holders import Cell, Lazy

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)


# Socket path - in /run for volatile runtime data
SOCKET_DIR = Path("/run/universalchess")
SOCKET_PATH = SOCKET_DIR / "game.sock"
SETTINGS_SOCKET_PATH = SOCKET_DIR / "settings.sock"

# Fallback for development (when /run isn't available)
DEV_SOCKET_DIR = Path("/tmp/universalchess")  # noqa: S108  # nosec - dev-only fallback socket dir used when /run is unavailable
DEV_SOCKET_PATH = DEV_SOCKET_DIR / "game.sock"
DEV_SETTINGS_SOCKET_PATH = DEV_SOCKET_DIR / "settings.sock"


def get_socket_path() -> Path:
    """Get the appropriate socket path based on environment."""
    if SOCKET_DIR.exists() or os.access(SOCKET_DIR.parent, os.W_OK):
        return SOCKET_PATH
    return DEV_SOCKET_PATH


def get_settings_socket_path() -> Path:
    """Get the appropriate settings socket path based on environment."""
    if SOCKET_DIR.exists() or os.access(SOCKET_DIR.parent, os.W_OK):
        return SETTINGS_SOCKET_PATH
    return DEV_SETTINGS_SOCKET_PATH


@dataclass
class GameState:
    """Current game state for broadcasting."""

    # NOTE: `fen` is the piece-placement field only (8 ranks with `/`).
    # chessboard.js expects placement-only; full FEN (turn/castling/etc) can crash it.
    fen: str
    # Full FEN (optional). When not provided and `fen` looks like a full FEN,
    # __post_init__ will normalize `fen` to placement-only and store the full value here.
    fen_full: str | None = None
    pgn: str = ""
    turn: str = "w"
    move_number: int = 1
    last_move: str | None = None
    game_over: bool = False
    result: str | None = None
    # How the game ended: 'checkmate', 'stalemate', 'resignation', 'time_forfeit', etc.
    termination: str | None = None
    white: str = "White"
    black: str = "Black"
    timestamp: float = 0.0
    # Pending move: a move in progress on the physical board (from-to in UCI format)
    # Set when a piece is lifted (from square known) and optionally to square
    pending_move: str | None = None
    # Database id of the current game, or None before the first move is persisted.
    # Lets the web live board resolve per-move AI coach statements for this game
    # (GET /api/coach/statement/<game_id>/<ply>); without it the live coach panel
    # cannot identify which game's moves it is viewing.
    game_id: int | None = None
    # Chess960 (Fischer Random) variant flag. Reported for both variants so the
    # web knows which castling rules a position uses. False for a standard game.
    chess960: bool = False
    # The game's starting FEN. For a 960 game this is the generated random start;
    # for a standard game it is the standard start. Lets the web anchor the board
    # even before any move.
    start_fen: str | None = None
    # Authoritative per-ply positions (python-chess computed): a list of
    # {"fen", "san", "uci"} with the start first. The web navigates and lists
    # history by these server-computed FENs/SANs for BOTH variants instead of
    # replaying the PGN in the browser (the web no longer uses chess.js). None
    # only before any game state has been broadcast.
    positions: list[dict] | None = None
    # Active board warning for the current (latest) position, mirroring the
    # e-paper AlertWidget so the web shows the same in-play warnings. One of
    # "check" (the side to move is in check) or "queen" (the mover's queen is
    # under attack); None when neither applies. Check takes priority over a queen
    # threat, matching ChessGameState._notify_check_and_threats. Suppressed once
    # the game is over so it never conflicts with the game-over panel (checkmate
    # leaves the board in check but is reported as game over, not as a warning).
    alert: str | None = None
    # Algebraic square (e.g. "e8") the alert refers to: the checked king for a
    # "check" alert, or the threatened queen for a "queen" alert. Lets the web
    # highlight the piece at risk. None when there is no alert.
    alert_square: str | None = None
    # True when the e-paper diagram draws Black at the bottom (see
    # epaper.orientation), so the web board and clock rows face the same way.
    board_from_black: bool = False

    def __post_init__(self):
        if self.timestamp == 0.0:
            self.timestamp = time.time()

        # Normalize FEN for web display: chessboard.js expects placement-only.
        # If a full FEN is provided in `fen`, split it and preserve the full value.
        if self.fen and " " in self.fen:
            if self.fen_full is None:
                self.fen_full = self.fen
            self.fen = self.fen.split(" ", 1)[0]

    def to_message(self) -> dict:
        """Return the ``game_state`` message for this state."""
        return {**asdict(self), "type": "game_state"}

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_message())

    @classmethod
    def from_message(cls, message: dict) -> "GameState":
        """Build a GameState from a ``game_state`` message without modifying it.

        Raises:
            TypeError: The message lacks ``fen`` or has a field GameState does
                not define.

        """
        return cls(**{key: value for key, value in message.items() if key != "type"})

    @classmethod
    def from_json(cls, json_str: str) -> "GameState":
        """Deserialize from JSON string."""
        return cls.from_message(json.loads(json_str))


class _DatagramPublisher:
    """Sends JSON messages as datagrams to a subscriber's Unix socket.

    A subscriber that is not running -- no socket file, or one left behind by a
    process that died -- is a normal state while the board and web services
    restart independently, so a send reports it as False. Only socket errors are
    treated that way: a payload JSON cannot encode is the caller's bug and
    raises, so it is not mistaken for the other process being down.
    """

    _tag = "Publisher"

    def __init__(self):
        self._socket: socket.socket | None = None
        self._connected = False
        self._lock = threading.Lock()

    def _socket_path(self) -> Path:
        """Return the subscriber's socket path; each channel names its own."""
        raise NotImplementedError

    def _ensure_socket_dir(self) -> None:
        """Ensure the socket directory exists with correct permissions."""
        socket_dir = self._socket_path().parent
        if not socket_dir.exists():
            socket_dir.mkdir(parents=True, mode=0o755)
            log.info(f"[{self._tag}] Created socket directory: {socket_dir}")

    def connect(self) -> bool:
        """Create the sending socket.

        Returns:
            True if the socket is ready, False if it could not be created.

        """
        with self._lock:
            if self._connected:
                return True

            try:
                self._ensure_socket_dir()
                self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            except OSError as e:
                log.debug(f"[{self._tag}] Failed to initialize: {e}")
                self._connected = False
                return False
            # For DGRAM there is no connection; each send names the path.
            self._connected = True
            log.info(f"[{self._tag}] Ready to publish to {self._socket_path()}")
            return True

    def _send(self, payload: dict, description: str) -> bool:
        """Send ``payload`` as one JSON datagram.

        Args:
            payload: Message to send; must be JSON-serialisable.
            description: What was sent, for the debug log.

        Returns:
            True if sent, False if no subscriber is listening or the socket failed.

        Raises:
            TypeError: ``payload`` holds a value JSON cannot encode.

        """
        message = json.dumps(payload).encode("utf-8")
        if not self._connected and not self.connect():
            return False

        try:
            self._socket.sendto(message, str(self._socket_path()))
        except (FileNotFoundError, ConnectionRefusedError):
            log.debug(f"[{self._tag}] No subscriber listening")
            return False
        except OSError as e:
            log.debug(f"[{self._tag}] Send failed: {e}")
            self._connected = False
            return False
        log.debug(f"[{self._tag}] Sent {description}")
        return True

    def close(self) -> None:
        """Close the socket."""
        with self._lock:
            if self._socket:
                with contextlib.suppress(OSError):
                    self._socket.close()
                self._socket = None
            self._connected = False


class _DatagramSubscriber:
    """Receives JSON datagrams on a Unix socket in a background thread.

    The socket is the boundary with another process, so a datagram that is not
    a JSON object is skipped with a warning. Callbacks are isolated: one that
    raises is logged with its traceback as a defect and the rest still run, and
    the loop outlives any single message so one bug cannot silence the channel.
    """

    _tag = "Subscriber"

    def __init__(self):
        self._socket: socket.socket | None = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _socket_path(self) -> Path:
        """Return this channel's socket path."""
        raise NotImplementedError

    def _handle(self, message: dict) -> None:
        """Act on one decoded message."""
        raise NotImplementedError

    def _ensure_socket(self) -> None:
        """Create and bind the Unix socket."""
        socket_path = self._socket_path()
        socket_dir = socket_path.parent

        if not socket_dir.exists():
            socket_dir.mkdir(parents=True, mode=0o755)

        # Remove a socket file left by a previous run.
        if socket_path.exists():
            socket_path.unlink()

        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._socket.bind(str(socket_path))
        self._socket.settimeout(1.0)  # Allow periodic check for shutdown

        # Only the owner may send.
        os.chmod(socket_path, 0o600)

        log.info(f"[{self._tag}] Listening on {socket_path}")

    def start(self) -> None:
        """Start the subscriber thread."""
        if self._running:
            return

        self._running = True
        self._thread = threading.Thread(target=self._receive_loop, daemon=True)
        self._thread.start()
        log.info(f"[{self._tag}] Started")

    def stop(self) -> None:
        """Stop the subscriber thread and remove its socket file."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

        if self._socket:
            with contextlib.suppress(OSError):
                self._socket.close()
            self._socket = None

        with contextlib.suppress(OSError):
            self._socket_path().unlink(missing_ok=True)

        log.info(f"[{self._tag}] Stopped")

    def _receive_loop(self) -> None:
        """Main receive loop - runs in background thread."""
        try:
            self._ensure_socket()
        except OSError:
            log.exception(f"[{self._tag}] Failed to create socket")
            self._running = False
            return

        while self._running:
            try:
                data, _ = self._socket.recvfrom(65536)
            except TimeoutError:  # noqa: S112 - normal poll timeout; the loop simply continues
                continue
            except OSError:
                if self._running:
                    log.exception(f"[{self._tag}] Receive error")
                    time.sleep(0.1)
                continue

            message = self._decode(data)
            if message is None:
                continue
            try:
                self._handle(message)
            except Exception:
                log.exception(f"[{self._tag}] Failed to handle a {message.get('type')!r} message")

    def _decode(self, data: bytes) -> dict | None:
        """Parse one datagram, or return None (logged) when it is not a JSON object."""
        try:
            message = json.loads(data.decode("utf-8"))
        except ValueError as e:  # JSONDecodeError and UnicodeDecodeError
            log.warning(f"[{self._tag}] Ignoring a datagram that is not UTF-8 JSON: {e}")
            return None
        if not isinstance(message, dict):
            log.warning(f"[{self._tag}] Ignoring a JSON datagram that is not an object")
            return None
        return message

    def _notify(self, callbacks: list[Callable[..., None]], *args: object, label: str) -> None:
        """Call each of ``callbacks`` with ``args``, isolating one that raises."""
        with self._lock:
            snapshot = list(callbacks)
        for callback in snapshot:
            try:
                callback(*args)
            except Exception:
                log.exception(f"[{self._tag}] {label} callback failed")


class GameBroadcaster(_DatagramPublisher):
    """Publisher side - sends game state updates via Unix socket.

    Used by the main application to broadcast moves to the web app.
    """

    _tag = "GameBroadcaster"

    def _socket_path(self) -> Path:
        return get_socket_path()

    def broadcast(self, state: GameState) -> bool:
        """Broadcast game state to subscribers.

        Args:
            state: GameState to broadcast.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send(state.to_message(), f"game state {state.fen[:20]}...")

    def broadcast_event(self, event_type: str, data: dict | None = None) -> bool:
        """Broadcast a generic event to subscribers.

        Args:
            event_type: Type of event (e.g., 'settings_changed').
            data: Optional additional data payload.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": event_type, **(data or {})}, f"event {event_type}")


class GameSubscriber(_DatagramSubscriber):
    """Subscriber side - receives game state updates via Unix socket.

    Used by the web application to receive moves from the main app.
    Callbacks are invoked when new game state arrives.
    Also supports raw message callbacks for generic events.
    """

    _tag = "GameSubscriber"

    def __init__(self):
        super().__init__()
        self._callbacks: list[Callable[[GameState], None]] = []
        self._raw_callbacks: list[Callable[[dict], None]] = []
        self._last_state: GameState | None = None
        # Latest live Bluetooth status snapshot (type == 'bt_status'). Cached so
        # the web /status endpoint and a freshly-connected SSE client can render
        # immediately, mirroring _last_state for game state. The board owns the
        # authoritative engine; this is the web process's most-recent copy.
        self._last_bt_status: dict | None = None
        # Latest live battery snapshot (type == 'battery_status'). Battery is read
        # from the board controller in the main process; this is the web process's
        # most-recent copy so GET /api/system/battery and a fresh SSE client can
        # render the indicator without waiting for the next board poll to change.
        self._last_battery_status: dict | None = None
        # Latest live clock snapshot (type == 'clock_status'). The clock counts
        # down in the main process; this is the web process's most-recent copy so
        # GET /api/game/clock and a fresh SSE client can render (and start
        # interpolating) the live clock without waiting for the next tick.
        self._last_clock_status: dict | None = None

    def _socket_path(self) -> Path:
        return get_socket_path()

    def add_callback(self, callback: Callable[[GameState], None]) -> None:
        """Register a callback for game state updates.

        Args:
            callback: Function to call with GameState on each update.

        """
        with self._lock:
            self._callbacks.append(callback)

    def add_raw_callback(self, callback: Callable[[dict], None]) -> None:
        """Register a callback for raw message updates.

        Raw callbacks receive all messages as parsed JSON dicts,
        including both game state and generic events.

        Args:
            callback: Function to call with parsed message dict.

        """
        with self._lock:
            self._raw_callbacks.append(callback)

    def remove_callback(self, callback: Callable[[GameState], None]) -> None:
        """Unregister a callback.

        Args:
            callback: Previously registered callback function.

        """
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def get_last_state(self) -> GameState | None:
        """Get the most recent game state received.

        Returns:
            Last GameState or None if no state received yet.

        """
        return self._last_state

    def get_last_bt_status(self) -> dict | None:
        """Get the most recent Bluetooth status snapshot received.

        Returns:
            Last ``bt_status`` payload dict, or None if none received yet (e.g.
            after a web-service restart before the board re-broadcasts).

        """
        return self._last_bt_status

    def get_last_battery_status(self) -> dict | None:
        """Get the most recent battery status snapshot received.

        Returns:
            Last ``battery_status`` payload dict, or None if none received yet
            (e.g. after a web-service restart before the board re-broadcasts).

        """
        return self._last_battery_status

    def get_last_clock_status(self) -> dict | None:
        """Get the most recent clock status snapshot received.

        Returns:
            Last ``clock_status`` payload dict, or None if none received yet
            (e.g. after a web-service restart before the board re-broadcasts).

        """
        return self._last_clock_status

    def _handle(self, message: dict) -> None:
        """Cache status snapshots, then notify raw and game-state callbacks."""
        message_type = message.get("type")
        # Cache the latest status snapshots so the web can render them at once
        # (HTTP initial fetch, fresh SSE client) without waiting for the next
        # board change.
        if message_type == "bt_status":
            self._last_bt_status = message
        elif message_type == "battery_status":
            self._last_battery_status = message
        elif message_type == "clock_status":
            self._last_clock_status = message

        self._notify(self._raw_callbacks, message, label="Raw")

        if message_type != "game_state":
            return
        try:
            state = GameState.from_message(message)
        except TypeError as e:
            log.warning(f"[{self._tag}] Ignoring a game_state that does not fit GameState: {e}")
            return
        self._last_state = state
        self._notify(self._callbacks, state, label="Game state")


# -----------------------------------------------------------------------------
# Singleton instances
# -----------------------------------------------------------------------------

_broadcaster: Lazy[GameBroadcaster] = Lazy(GameBroadcaster)
_subscriber: Lazy[GameSubscriber] = Lazy(GameSubscriber)


def get_broadcaster() -> GameBroadcaster:
    """Get the singleton GameBroadcaster instance."""
    return _broadcaster.get()


def get_subscriber() -> GameSubscriber:
    """Get the singleton GameSubscriber instance."""
    return _subscriber.get()


# Global pending move state - shared between broadcast functions
_pending_move: Cell[str | None] = Cell(None)

# Current game's database id, shared into every broadcast so the web live board
# can address per-move coach statements. A side channel (like _pending_move)
# because the position-centric broadcast helper does not otherwise know it; the
# GameManager mirrors its game_db_id here as games start and reset.
_current_game_id: Cell[int | None] = Cell(None)


def set_current_game_id(game_id: int | None) -> None:
    """Set the current game's database id for subsequent broadcasts.

    Pass None when no game is active (before the first move is persisted or after
    a reset) so stale ids never leak into a new game's broadcasts.
    """
    _current_game_id.set(game_id)


def get_current_game_id() -> int | None:
    """Return the current game's database id, or None when no game is active."""
    return _current_game_id.get()


def set_pending_move(pending_move: str | None) -> None:
    """Set the pending move (piece lifted, awaiting destination).

    This updates the global pending move state which is included in
    all subsequent game state broadcasts.

    Args:
        pending_move: Move in progress in UCI format (e.g., 'e2' for from-only,
                      'e2e4' for from-to), or None to clear.

    """
    _pending_move.set(pending_move)


def get_pending_move() -> str | None:
    """Get the current pending move."""
    return _pending_move.get()


def broadcast_game_state(
    fen: str,
    pgn: str = "",
    turn: str = "w",
    move_number: int = 1,
    last_move: str | None = None,
    game_over: bool = False,
    result: str | None = None,
    termination: str | None = None,
    white: str = "White",
    black: str = "Black",
    pending_move: str | None = None,
    game_id: int | None = None,
    chess960: bool = False,
    start_fen: str | None = None,
    positions: list[dict] | None = None,
    alert: str | None = None,
    alert_square: str | None = None,
    board_from_black: bool = False,
) -> bool:
    """Convenience function to broadcast game state.

    Args:
        fen: Current position in FEN notation.
        pgn: Current game PGN string.
        turn: Whose turn ('w' or 'b').
        move_number: Current move number.
        last_move: Last move in UCI notation.
        game_over: Whether the game has ended.
        result: Game result if over ('1-0', '0-1', '1/2-1/2').
        termination: How the game ended ('checkmate', 'resignation', etc.).
        white: White player name.
        black: Black player name.
        pending_move: Move in progress (from-to in UCI format, e.g., 'e2e4').
        chess960: True for a Chess960 game (reports which castling rules apply).
        start_fen: The game's starting FEN (generated 960 start, or standard).
        positions: Authoritative per-ply positions for both variants; see GameState.
        alert: Active in-play warning ('check' or 'queen'), or None; see GameState.
        alert_square: Algebraic square the alert refers to, or None; see GameState.
        board_from_black: Black at the bottom of the e-paper diagram; see GameState.

    Returns:
        True if broadcast succeeded, False otherwise.

    """
    # Use provided pending_move or fall back to global state
    effective_pending_move = pending_move if pending_move is not None else _pending_move.get()
    # Same fallback for the game id: callers that don't pass it (most do not, since
    # the position-centric path doesn't know it) get the GameManager-mirrored value.
    effective_game_id = game_id if game_id is not None else _current_game_id.get()

    state = GameState(
        fen=fen,
        pgn=pgn,
        turn=turn,
        move_number=move_number,
        last_move=last_move,
        game_over=game_over,
        result=result,
        termination=termination,
        white=white,
        black=black,
        pending_move=effective_pending_move,
        game_id=effective_game_id,
        chess960=chess960,
        start_fen=start_fen,
        positions=positions,
        alert=alert,
        alert_square=alert_square,
        board_from_black=board_from_black,
    )
    return get_broadcaster().broadcast(state)


def broadcast_settings_changed() -> bool:
    """Broadcast a settings_changed event to subscribers.

    Called when settings are saved from the main process (menu).
    The web app will forward this to SSE clients so React can refetch.

    Returns:
        True if broadcast succeeded, False otherwise.

    """
    return get_broadcaster().broadcast_event("settings_changed")


# -----------------------------------------------------------------------------
# Settings notification (web app → main process)
# -----------------------------------------------------------------------------


class SettingsPublisher(_DatagramPublisher):
    """Publisher side for settings changes (web app → main process).

    Used by the web application to notify the main process that settings changed.
    """

    _tag = "SettingsPublisher"

    def _socket_path(self) -> Path:
        return get_settings_socket_path()

    def notify_settings_changed(self) -> bool:
        """Notify the main process that settings have changed.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": "settings_changed"}, "settings_changed notification")

    def send_board_command(self, command: str, params: dict | None = None) -> bool:
        """Send a board-control command to the main process.

        Carries web-initiated actions that change the board's live game (e.g.
        setting up a predefined position or aborting the current game) over the
        same settings socket. The main process applies the command on its main
        thread; see SettingsSubscriber command callbacks.

        Args:
            command: Command name (e.g. 'setup_position', 'abort_game').
            params: Optional command parameters merged into the message.

        Returns:
            True if sent successfully, False otherwise.

        Raises:
            TypeError: ``params`` holds a value JSON cannot encode.

        """
        return self._send(
            {"type": "board_command", "command": command, **(params or {})},
            f"board_command {command}",
        )

    def request_game_state(self) -> bool:
        """Ask the main process to re-broadcast the current game state.

        Sent when a Live-board client connects but the web app has no cached
        state (e.g. after a web-service restart). The game->web broadcast is
        one-way with no replay, so this pull lets the Live board fill at once
        instead of waiting for the next physical move.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": "request_game_state"}, "request_game_state")

    def request_bt_status(self) -> bool:
        """Ask the main process to re-broadcast the current Bluetooth status.

        Sent when the web app needs the live Bluetooth status but has no cached
        snapshot (e.g. after a web-service restart, or when the Connectivity page
        mounts). The board -> web broadcast is one-way with no replay, so this
        pull triggers an immediate re-broadcast of the engine state instead of
        waiting for the next Bluetooth change.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": "request_bt_status"}, "request_bt_status")

    def request_battery_status(self) -> bool:
        """Ask the main process to re-broadcast the current battery status.

        Sent when the web app needs the live battery level but has no cached
        snapshot (e.g. after a web-service restart, or when the battery indicator
        first mounts). The board -> web broadcast is one-way with no replay, so
        this pull triggers an immediate re-broadcast of the current battery state
        instead of waiting for the next board battery poll to change the level.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": "request_battery_status"}, "request_battery_status")

    def request_clock_status(self) -> bool:
        """Ask the main process to re-broadcast the current clock status.

        Sent when the web LiveBoard needs the live clock but has no cached
        snapshot (e.g. after a web-service restart, or when the board first
        mounts). The board -> web broadcast is one-way with no replay, so this
        pull triggers an immediate re-broadcast of the current times instead of
        waiting for the next tick.

        Returns:
            True if sent successfully, False otherwise.

        """
        return self._send({"type": "request_clock_status"}, "request_clock_status")


class SettingsSubscriber(_DatagramSubscriber):
    """Subscriber side for settings changes (main process listens).

    Used by the main application to receive notifications when settings change.
    """

    _tag = "SettingsSubscriber"

    def __init__(self):
        super().__init__()
        self._callbacks: list[Callable[[], None]] = []
        self._request_callbacks: list[Callable[[], None]] = []
        self._bt_status_request_callbacks: list[Callable[[], None]] = []
        self._battery_status_request_callbacks: list[Callable[[], None]] = []
        self._clock_status_request_callbacks: list[Callable[[], None]] = []
        self._command_callbacks: list[Callable[[dict], None]] = []

    def _socket_path(self) -> Path:
        return get_settings_socket_path()

    def add_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback for settings change notifications.

        Args:
            callback: Function to call when settings change (no arguments).

        """
        with self._lock:
            self._callbacks.append(callback)

    def add_request_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback for game-state request notifications.

        Invoked when the web app asks the main process to re-broadcast the
        current game state (a Live-board client connected with no cached state).

        Args:
            callback: Function to call on a state request (no arguments).

        """
        with self._lock:
            self._request_callbacks.append(callback)

    def add_bt_status_request_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback for Bluetooth-status re-broadcast requests.

        Invoked when the web app asks the main process to re-broadcast the
        current live Bluetooth status (the web mounted/restarted with no cached
        snapshot). The handler asks the status engine to broadcast now.

        Args:
            callback: Function to call on a bt-status request (no arguments).

        """
        with self._lock:
            self._bt_status_request_callbacks.append(callback)

    def add_battery_status_request_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback for battery-status re-broadcast requests.

        Invoked when the web app asks the main process to re-broadcast the current
        battery status (the web mounted/restarted with no cached snapshot). The
        handler asks the board to broadcast the current battery state now.

        Args:
            callback: Function to call on a battery-status request (no arguments).

        """
        with self._lock:
            self._battery_status_request_callbacks.append(callback)

    def add_clock_status_request_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback for clock-status re-broadcast requests.

        Invoked when the web app asks the main process to re-broadcast the current
        clock (the LiveBoard mounted/restarted with no cached snapshot). The
        handler asks the clock to broadcast its current times now.

        Args:
            callback: Function to call on a clock-status request (no arguments).

        """
        with self._lock:
            self._clock_status_request_callbacks.append(callback)

    def add_command_callback(self, callback: Callable[[dict], None]) -> None:
        """Register a callback for board-control commands.

        Invoked with the parsed message dict for each ``board_command`` message
        (carrying a ``command`` name and any parameters). Handlers must defer any
        display/game-lifecycle work to the main thread, as this runs on the
        subscriber thread.

        Args:
            callback: Function to call with the parsed command dict.

        """
        with self._lock:
            self._command_callbacks.append(callback)

    def _handle(self, message: dict) -> None:
        """Dispatch one message to the callbacks registered for its type."""
        message_type = message.get("type")
        if message_type == "board_command":
            log.info(f"[{self._tag}] Received board_command: {message.get('command')}")
            self._notify(self._command_callbacks, message, label="Command")
            return

        no_argument_callbacks = {
            "settings_changed": self._callbacks,
            "request_game_state": self._request_callbacks,
            "request_bt_status": self._bt_status_request_callbacks,
            "request_battery_status": self._battery_status_request_callbacks,
            "request_clock_status": self._clock_status_request_callbacks,
        }
        callbacks = no_argument_callbacks.get(message_type)
        if callbacks is None:
            return
        if message_type == "settings_changed":
            log.info(f"[{self._tag}] Received settings_changed, notifying callbacks")
        else:
            log.debug(f"[{self._tag}] Received {message_type}, notifying callbacks")
        self._notify(callbacks, label=message_type)


# Singleton instances for settings notification
_settings_publisher: Lazy[SettingsPublisher] = Lazy(SettingsPublisher)
_settings_subscriber: Lazy[SettingsSubscriber] = Lazy(SettingsSubscriber)


def get_settings_publisher() -> SettingsPublisher:
    """Get the singleton SettingsPublisher instance."""
    return _settings_publisher.get()


def get_settings_subscriber() -> SettingsSubscriber:
    """Get the singleton SettingsSubscriber instance."""
    return _settings_subscriber.get()


def notify_main_process_settings_changed() -> bool:
    """Notify the main process that settings have changed.

    Called from the web app when settings are saved.

    Returns:
        True if notification was sent, False otherwise.

    """
    return get_settings_publisher().notify_settings_changed()


def send_board_command(command: str, params: dict | None = None) -> bool:
    """Send a board-control command to the main process.

    Called from the web app to set up a position or abort the running game on
    the board. The main process applies it on its main thread.

    Args:
        command: Command name (e.g. 'setup_position', 'abort_game').
        params: Optional command parameters.

    Returns:
        True if the command was sent, False otherwise.

    """
    return get_settings_publisher().send_board_command(command, params)


def request_game_state_broadcast() -> bool:
    """Ask the main process to re-broadcast the current game state.

    Called from the web app when a Live-board client connects without a cached
    state, so the board fills immediately rather than waiting for the next move.

    Returns:
        True if the request was sent, False otherwise.

    """
    return get_settings_publisher().request_game_state()


def request_bt_status_broadcast() -> bool:
    """Ask the main process to re-broadcast the current Bluetooth status.

    Called from the web app when the Connectivity page needs the live status but
    has no cached snapshot, so the board re-broadcasts immediately rather than
    the web waiting for the next Bluetooth change.

    Returns:
        True if the request was sent, False otherwise.

    """
    return get_settings_publisher().request_bt_status()


def request_battery_status_broadcast() -> bool:
    """Ask the main process to re-broadcast the current battery status.

    Called from the web app when the battery indicator needs the live level but
    has no cached snapshot, so the board re-broadcasts immediately rather than
    the web waiting for the next board battery poll to change the level.

    Returns:
        True if the request was sent, False otherwise.

    """
    return get_settings_publisher().request_battery_status()


def request_clock_status_broadcast() -> bool:
    """Ask the main process to re-broadcast the current clock status.

    Called from the web app when the LiveBoard needs the live clock but has no
    cached snapshot, so the board re-broadcasts immediately rather than the web
    waiting for the next tick.

    Returns:
        True if the request was sent, False otherwise.

    """
    return get_settings_publisher().request_clock_status()


def broadcast_battery_status(
    battery_level: int | None,
    battery_percent: int | None,
    charger_connected: bool,
) -> bool:
    """Broadcast the current battery status to the web (board -> web).

    Called from the main process whenever the battery level or charger state
    changes (and on demand for a re-broadcast request). The web app caches the
    snapshot and forwards it to SSE clients so the navbar indicator updates live.

    Args:
        battery_level: Battery level on the 0-20 scale, or None if unknown.
        battery_percent: Battery level as a percentage (0-100), or None if unknown.
        charger_connected: Whether the charger is connected.

    Returns:
        True if the broadcast was sent, False otherwise.

    """
    return get_broadcaster().broadcast_event(
        "battery_status",
        {
            "battery_level": battery_level,
            "battery_percent": battery_percent,
            "charger_connected": charger_connected,
        },
    )


def broadcast_epaper_changed(mtime: float) -> bool:
    """Broadcast that the e-paper snapshot changed (board -> web).

    Emitted from the main process after it rewrites ``web/static/epaper.jpg`` on
    a panel refresh. The web forwards it to SSE clients so the board-control page
    reloads the single ``/screen.jpg`` snapshot instead of holding open an MJPEG
    stream -- MJPEG inside an ``<img>`` does not render on iPad Safari.

    Args:
        mtime: The snapshot file's modification time. The browser uses it as the
            ``?t=`` cache-busting token so it fetches each new image exactly once.

    Returns:
        True if the broadcast was sent, False otherwise (e.g. no subscriber).

    """
    return get_broadcaster().broadcast_event("epaper_changed", {"mtime": mtime})


def broadcast_position_analysed(
    game_id: int,
    fen: str,
    eval_score: int | None,
    best_move: str | None,
) -> bool:
    """Broadcast one gap-fill analysis result (board -> web).

    Emitted while the board works through a stored game's unanalysed plies at
    the review page's request. The reviewed game is usually not the live game,
    so it is not covered by ``game_state``; this lets the eval chart fill in
    ply by ply instead of the page having to re-fetch the whole game on a timer.

    Args:
        game_id: Game whose move row was updated. The browser ignores results
            for any game other than the one on screen.
        fen: Position the evaluation describes, matching a row's stored FEN.
        eval_score: Centipawns from White's perspective, or the +/-10000 mate
            sentinel. None only if the engine reported no score.
        best_move: The engine's recommendation in UCI, or None if it reported
            no principal variation.

    Returns:
        True if the broadcast was sent, False otherwise (e.g. no subscriber).

    """
    return get_broadcaster().broadcast_event(
        "position_analysed",
        {
            "game_id": game_id,
            "fen": fen,
            "eval": eval_score,
            "best_move": best_move,
        },
    )


def broadcast_clock_status(
    white_time: int,
    black_time: int,
    active_color: str | None,
    is_running: bool,
    is_paused: bool,
    timed_mode: bool,
    kept_by_app: bool,
) -> bool:
    """Broadcast the current live clock to the web (board -> web).

    Called from the main process on every clock tick and state change (start /
    pause / resume / switch) and on demand for a re-broadcast request. The web
    caches the snapshot, forwards it to SSE clients, and interpolates the active
    side's countdown locally between events -- so a per-second event is enough
    without streaming full game state each tick.

    A ``synced_at`` wall-clock timestamp is stamped here so the browser can age
    the snapshot (subtract elapsed real time from the active side) instead of
    assuming the event arrived instantly.

    Args:
        white_time: White's remaining whole seconds.
        black_time: Black's remaining whole seconds.
        active_color: 'white'/'black' whose clock is counting, or None if unknown.
        is_running: Whether the countdown is actively running (not paused).
        is_paused: Whether the clock is paused.
        timed_mode: Whether the game has a running clock (False = untimed).
        kept_by_app: Whether a connected app keeps the game's clock, in which
            case the web shows that instead of the board's times.

    Returns:
        True if the broadcast was sent, False otherwise.

    """
    return get_broadcaster().broadcast_event(
        "clock_status",
        {
            "white_time": white_time,
            "black_time": black_time,
            "active_color": active_color,
            "is_running": is_running,
            "is_paused": is_paused,
            "timed_mode": timed_mode,
            "kept_by_app": kept_by_app,
            "synced_at": time.time(),
        },
    )
