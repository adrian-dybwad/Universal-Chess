# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Chess clock state.

Holds clock times and countdown state. The countdown thread is managed
by the clock service - this is just the observable state.

Active player (whose turn it is) comes from ChessGameState - this state
just tracks time remaining for the countdown.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from universalchess.state.time_control import DelayMode, TimeControl
from universalchess.utils.holders import Lazy
from universalchess.utils.observers import notify_observers

if TYPE_CHECKING:
    from universalchess.state.chess_game import ChessGameState


class ChessClockState:
    """Observable chess clock state.

    Holds:
    - Remaining time for each player (in seconds)
    - Whether clock is running/paused
    - Timed vs untimed mode

    Active player comes from ChessGameState (single source of truth for turn).
    This state just manages the countdown timer.

    Observers are notified on:
    - Tick (every second when running)
    - State changes (start, pause, resume)
    - Flag (time expired)

    Thread safety: Properties are simple reads, but the service that owns
    this state should use a lock when mutating multiple fields atomically.
    """

    def __init__(self):
        """Initialize clock state in stopped state."""
        # Time state (in seconds)
        self._white_time: int = 0
        self._black_time: int = 0

        # Reference to game state for active player lookup
        self._game_state = None

        # Running state
        self._is_running: bool = False
        self._is_paused: bool = False
        self._timed_mode: bool = False
        # A connected app keeps the game's clock; the board's times are not it.
        self._kept_by_app: bool = False

        # Time control (increment / delay / stages / asymmetric). Defaults to an
        # untimed control until configured, so queries are always well-defined.
        self._time_control: TimeControl = TimeControl.sudden_death_minutes(0)

        # Per-move tracking for the currently active side:
        # - _delay_remaining: seconds of a SIMPLE (US) delay still to elapse
        #   before the main clock resumes counting this move.
        # - _time_used_this_turn: whole seconds decremented from the main clock
        #   this move, used to compute the BRONSTEIN giveback.
        self._delay_remaining: int = 0
        self._time_used_this_turn: int = 0
        # Active color at the previous tick, so a turn switch can refresh the
        # per-move SIMPLE delay even if the move-completed hook is momentarily
        # behind the countdown thread.
        self._last_tick_color: str | None = None

        # Forced active-color override for a game turn that lags the side whose
        # clock is running (a Lichess snapshot naming the ticking side).
        # _forced_active_color holds the side that should be counting;
        # _forced_active_at is the monotonic instant, in _now_fn units, at which
        # that side becomes active (before it, neither side counts). Both None
        # means no override (normal turn-derived counting).
        self._forced_active_color: str | None = None
        self._forced_active_at: float | None = None
        # Grace window on one ply (an engine "pressing its clock" as its move is
        # played): neither side counts until _grace_until while the game still
        # has _grace_ply plies. Both None means no window. _now_fn is injectable
        # so both windows are unit-testable without real sleeping.
        self._grace_ply: int | None = None
        self._grace_until: float | None = None
        self._now_fn: Callable[[], float] = time.monotonic

        # Observer callbacks
        self._on_tick: list[Callable[[], None]] = []
        self._on_state_change: list[Callable[[], None]] = []
        self._on_flag: list[Callable[[str], None]] = []  # color that flagged

    def set_game_state(self, game_state) -> None:
        """Set the game state reference for active player lookup.

        Subscribes to position changes when the game object supports it so a
        turn switch notifies clock observers even when remaining is not
        mutated (Lichess remaining already includes increment, so the local
        increment credit that would have fired observers is skipped).
        Stands-in used by tests expose only ``turn_name`` / ``move_stack``.

        Args:
            game_state: ChessGameState instance, or a test stand-in.

        """
        if self._game_state is not None and hasattr(self._game_state, "remove_observer"):
            self._game_state.remove_observer(self._on_game_position_change)
        self._game_state = game_state
        if game_state is not None and hasattr(game_state, "on_position_change"):
            game_state.on_position_change(self._on_game_position_change)

    def _on_game_position_change(self) -> None:
        """Turn switches when the position does; observers must see the new side.

        ``active_color`` is derived from the game turn, not stored here. Without
        this, a ply that does not credit increment never mutates clock state, so
        the web keeps interpolating the previous side.
        """
        self.clear_forced_active_color_if_reached()
        if self._grace_ply is not None and self._ply_count() != self._grace_ply:
            self._grace_ply = None
            self._grace_until = None
        self._notify_state_change()

    def _ply_count(self) -> int:
        return len(self._game_state.move_stack) if self._game_state is not None else 0

    def _in_turn_grace(self) -> bool:
        return (
            self._grace_until is not None
            and self._ply_count() == self._grace_ply
            and self._now_fn() < self._grace_until
        )

    # -------------------------------------------------------------------------
    # Properties (read-only access to state)
    # -------------------------------------------------------------------------

    @property
    def white_time(self) -> int:
        """White's remaining time in seconds."""
        return self._white_time

    @property
    def black_time(self) -> int:
        """Black's remaining time in seconds."""
        return self._black_time

    @property
    def active_color(self) -> str | None:
        """Which player's clock is currently counting.

        Normally the side to move (from the game state). Two windows override it:
        - A turn grace (see begin_turn_grace) returns None while its ply is
          still the last one played and its delay has not elapsed.
        - A forced active color (see begin_forced_active_color) returns None
          before its delay elapses, then the forced side, while the game turn
          has not reached that side yet.

        Returns 'white', 'black', None (a grace window), or 'white' as default
        if the game state is not set.
        """
        if self._in_turn_grace():
            return None
        natural = self._game_state.turn_name if self._game_state is not None else "white"
        if self._forced_active_color is not None and natural != self._forced_active_color:
            # Board turn is still the opponent's (engine) un-transcribed move.
            if self._forced_active_at is not None and self._now_fn() < self._forced_active_at:
                return None  # grace window: neither side counts
            return self._forced_active_color
        return natural

    def begin_turn_grace(self, delay_seconds: int) -> None:
        """Count neither side for ``delay_seconds`` on the ply just played.

        Models an engine "pressing its clock" as its move is played. The window
        ends early when the ply count changes (the next move, or a takeback), so
        it never pauses the following turn.

        Args:
            delay_seconds: Grace seconds during which neither side counts.

        """
        self._grace_ply = self._ply_count()
        self._grace_until = self._now_fn() + max(0, delay_seconds)
        self._notify_state_change()

    def clear_turn_grace(self) -> None:
        """Drop any turn grace window, restoring turn-derived counting."""
        if self._grace_ply is None and self._grace_until is None:
            return
        self._grace_ply = None
        self._grace_until = None
        self._notify_state_change()

    def begin_forced_active_color(self, color: str, delay_seconds: int) -> None:
        """Force ``color`` to be the active clock after a grace ``delay_seconds``.

        For a game turn that lags the side whose clock is running: for
        ``delay_seconds`` neither side counts (active_color is None), then
        ``color`` counts even though the game turn is still the other side's.
        Cleared automatically once the game turn reaches ``color`` (see
        clear_forced_active_color_if_reached) or explicitly via
        clear_forced_active_color.

        Args:
            color: 'white' or 'black' -- the side whose clock should run.
            delay_seconds: Grace seconds during which neither side counts.

        """
        self._forced_active_color = color
        self._forced_active_at = self._now_fn() + max(0, delay_seconds)
        self._notify_state_change()

    def clear_forced_active_color(self) -> None:
        """Drop any active-color override, restoring normal turn-derived counting."""
        if self._forced_active_color is None and self._forced_active_at is None:
            return
        self._forced_active_color = None
        self._forced_active_at = None
        self._notify_state_change()

    def clear_forced_active_color_if_reached(self) -> None:
        """Clear the override once the board turn has reached the forced color.

        Called after a move completes: once the game turn flips to the forced
        side the override is redundant and must be dropped before that side's
        own move flips the turn back (otherwise the override would keep
        charging it during the opponent's next turn).
        """
        if self._forced_active_color is None:
            return
        natural = self._game_state.turn_name if self._game_state is not None else None
        if natural == self._forced_active_color:
            self.clear_forced_active_color()

    @property
    def game_state(self) -> "ChessGameState | None":
        """The game whose turn decides the active side, or None before one is bound."""
        return self._game_state

    @property
    def is_started(self) -> bool:
        """Whether the clock was started and not stopped; still true while paused."""
        return self._is_running

    @property
    def is_running(self) -> bool:
        """Whether the clock countdown is currently running."""
        return self._is_running and not self._is_paused

    @property
    def is_paused(self) -> bool:
        """Whether the clock is paused (active but not counting down)."""
        return self._is_paused

    @property
    def timed_mode(self) -> bool:
        """Whether clock is in timed mode (countdown) vs untimed (turn indicator only)."""
        return self._timed_mode

    @property
    def kept_by_app(self) -> bool:
        """Whether a connected app keeps the game's clock.

        True for a remote-app session. No supported board protocol carries the
        app's clock, so displays show where the clock is instead of the board's
        paused times.
        """
        return self._kept_by_app

    @property
    def time_control(self) -> TimeControl:
        """The active time control (increment / delay / stages / asymmetric)."""
        return self._time_control

    @property
    def delay_remaining(self) -> int:
        """Seconds of the active side's simple (US) delay still to elapse.

        Zero unless a SIMPLE delay is configured and the current move is still
        within its delay window. Exposed so displays can show the delay
        countdown and the web clock can freeze the main time accordingly.
        """
        return self._delay_remaining

    # -------------------------------------------------------------------------
    # Observer management
    # -------------------------------------------------------------------------

    def on_tick(self, callback: Callable[[], None]) -> None:
        """Register callback for tick events (every second when running).

        Args:
            callback: Function with no arguments, called each tick.

        """
        if callback not in self._on_tick:
            self._on_tick.append(callback)

    def on_state_change(self, callback: Callable[[], None]) -> None:
        """Register callback for state changes (start, pause, switch, etc.).

        Args:
            callback: Function with no arguments, called on state change.

        """
        if callback not in self._on_state_change:
            self._on_state_change.append(callback)

    def on_flag(self, callback: Callable[[str], None]) -> None:
        """Register callback for flag events (time expired).

        Args:
            callback: Function(color) called when a player's time expires.

        """
        if callback not in self._on_flag:
            self._on_flag.append(callback)

    def remove_observer(self, callback: Callable) -> None:
        """Remove a previously registered callback.

        Args:
            callback: The callback to remove (from any observer list).

        """
        if callback in self._on_tick:
            self._on_tick.remove(callback)
        if callback in self._on_state_change:
            self._on_state_change.remove(callback)
        if callback in self._on_flag:
            self._on_flag.remove(callback)

    def _notify_tick(self) -> None:
        """Notify all tick observers."""
        notify_observers(self._on_tick, context="clock_on_tick")

    def _notify_state_change(self) -> None:
        """Notify all state change observers."""
        notify_observers(self._on_state_change, context="clock_on_state_change")

    def _notify_flag(self, color: str) -> None:
        """Notify all flag observers."""
        notify_observers(self._on_flag, color, context="clock_on_flag")

    # -------------------------------------------------------------------------
    # State mutations (called by clock service)
    # -------------------------------------------------------------------------

    def set_times(self, white_seconds: int, black_seconds: int) -> None:
        """Set remaining times for both players.

        Args:
            white_seconds: White's remaining time in seconds.
            black_seconds: Black's remaining time in seconds.

        """
        self._white_time = white_seconds
        self._black_time = black_seconds
        self._notify_state_change()

    def set_running(self, running: bool) -> None:
        """Set running state.

        Args:
            running: True if clock should be running.

        """
        self._is_running = running
        self._notify_state_change()

    def set_paused(self, paused: bool) -> None:
        """Set paused state.

        Args:
            paused: True if clock should be paused.

        """
        self._is_paused = paused
        self._notify_state_change()

    def set_timed_mode(self, timed: bool) -> None:
        """Set timed mode.

        Args:
            timed: True for countdown mode, False for turn indicator only.

        """
        self._timed_mode = timed
        self._notify_state_change()

    def set_kept_by_app(self, kept: bool) -> None:
        """Record whether a connected app keeps the game's clock.

        Notifies only on a change, so repeated session hooks do not refresh
        the panel.

        Args:
            kept: True while a remote app is connected.

        """
        kept = bool(kept)
        if kept == self._kept_by_app:
            return
        self._kept_by_app = kept
        self._notify_state_change()

    def set_time_control(self, time_control: TimeControl) -> None:
        """Set the active time control and initialize per-move tracking.

        Resets the per-move delay/usage counters so the first mover starts a
        fresh delay window (SIMPLE mode) and no prior usage leaks into a
        Bronstein giveback.

        Args:
            time_control: The resolved time control for the game.

        """
        self._time_control = time_control
        self._reset_turn_tracking()
        self._notify_state_change()

    def _reset_turn_tracking(self) -> None:
        """Reset per-move counters for the side about to move.

        SIMPLE (US) delay freezes the main clock for ``delay_seconds`` at the
        start of each move, so the counter is primed to the full delay; BRONSTEIN
        lets the main clock run immediately (giveback happens on move completion),
        so no freeze is primed.
        """
        tc = self._time_control
        self._delay_remaining = tc.delay_seconds if tc.delay_mode is DelayMode.SIMPLE else 0
        self._time_used_this_turn = 0

    def apply_move_completed(self, mover_color: str, mover_move_number: int) -> None:
        """Apply time-control effects for a completed move by ``mover_color``.

        Grants the mover their Fischer increment, any Bronstein giveback (the
        lesser of the delay and the time actually used this move), and any stage
        base time earned by reaching the stage's move requirement. Then resets
        the per-move tracking for the side now on move.

        Args:
            mover_color: 'white' or 'black' -- the side that just moved.
            mover_move_number: 1-based count of that side's completed moves,
                used to look up the stage increment and stage boundary.

        """
        tc = self._time_control
        added = tc.increment_after_move(mover_color, mover_move_number)
        added += tc.base_added_after_move(mover_color, mover_move_number)
        if tc.delay_mode is DelayMode.BRONSTEIN:
            added += min(tc.delay_seconds, self._time_used_this_turn)

        if added:
            if mover_color == "white":
                self._white_time += added
            elif mover_color == "black":
                self._black_time += added

        # The opponent is now on move: start their delay/usage tracking fresh.
        self._reset_turn_tracking()
        self._notify_state_change()

    def tick(self) -> None:
        """Decrement the active player's time by one second.

        Called by the clock service's countdown thread. Uses the active_color
        property which reads from ChessGameState. Honors a SIMPLE (US) delay:
        while the active side still has delay seconds remaining, the delay is
        consumed and the main clock is left untouched. Otherwise the main clock
        is decremented and the per-move usage counter (for a Bronstein giveback)
        is advanced. Notifies tick observers and checks for a flag.
        """
        active = self.active_color

        # A turn switch may have occurred since the last tick before the
        # move-completed hook refreshed tracking; refresh the SIMPLE delay window
        # for the new side so it is never skipped. Never reset time-used here --
        # that value is consumed by the mover's Bronstein giveback.
        if active != self._last_tick_color:
            self._last_tick_color = active
            if self._time_control.delay_mode is DelayMode.SIMPLE:
                self._delay_remaining = self._time_control.delay_seconds

        if self._delay_remaining > 0:
            # Simple/US delay: freeze the main clock this second.
            self._delay_remaining -= 1
            self._notify_tick()
            return

        if active == "white":
            self._white_time = max(0, self._white_time - 1)
            self._time_used_this_turn += 1
            if self._white_time == 0:
                self._notify_flag("white")
        elif active == "black":
            self._black_time = max(0, self._black_time - 1)
            self._time_used_this_turn += 1
            if self._black_time == 0:
                self._notify_flag("black")

        self._notify_tick()

    def reset(self) -> None:
        """Reset clock to initial stopped state.

        Note: active_color comes from game state, not managed here.
        """
        self._white_time = 0
        self._black_time = 0
        self._is_running = False
        self._is_paused = False
        self._timed_mode = False
        self._kept_by_app = False
        self._time_control = TimeControl.sudden_death_minutes(0)
        self._delay_remaining = 0
        self._time_used_this_turn = 0
        self._last_tick_color = None
        self._forced_active_color = None
        self._forced_active_at = None
        self._grace_ply = None
        self._grace_until = None
        self._notify_state_change()


# -----------------------------------------------------------------------------
# Singleton instance
# -----------------------------------------------------------------------------


def _clock_following_the_game() -> ChessClockState:
    """Build a clock wired to the game state, which it asks for the side to move."""
    from universalchess.state.chess_game import get_chess_game

    clock = ChessClockState()
    clock.set_game_state(get_chess_game())
    return clock


_instance: Lazy[ChessClockState] = Lazy(_clock_following_the_game)


def get_chess_clock() -> ChessClockState:
    """Get the singleton ChessClockState instance.

    Automatically wires up the game state reference for active player lookup.

    Returns:
        The global ChessClockState instance.

    """
    return _instance.get()


def reset_chess_clock() -> ChessClockState:
    """Reset the singleton to a fresh instance.

    Primarily for testing.

    Returns:
        The new ChessClockState instance.

    """
    previous = _instance.current()
    if previous is not None:
        previous.set_game_state(None)
    return _instance.replace(_clock_following_the_game())
