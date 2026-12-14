# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the engine-move clock delay and the forced active-color override.

Why these tests exist
---------------------
An engine's move is played the moment the engine finds it; the human then moves
its piece on the board. The engine "presses its clock" as its move is played:
neither side counts for a short configurable grace delay, then the human's
clock runs.

- ``ChessClockService.begin_engine_move_grace`` opens that window on the ply
  just played. It ends when the delay elapses or the ply count changes (the
  human replies, or the engine's move is taken back), so it never pauses the
  engine's own next turn.
- ``ChessClockState.begin_forced_active_color(color, delay_seconds)`` is the
  override for a board that lags the game's turn (a Lichess clock snapshot
  naming the side that is ticking): ``None`` until ``delay_seconds`` elapse,
  then ``color``, until the board turn reaches ``color``.
- ``GameSettings`` persists ``engine_move_clock_delay_seconds`` (default 1).

Time is injected (``_now_fn``) so the grace window is exercised deterministically
without real sleeping.
"""

from types import SimpleNamespace

import pytest

from universalchess.players.settings import GameSettings
from universalchess.state.chess_clock import ChessClockState, reset_chess_clock
from universalchess.state.time_control import TimeControl
from universalchess.tests.fake_clock import FakeMonotonic


def _fake_game(turn="white", plies=0):
    """Stand-in for ChessGameState exposing turn_name and move_stack length."""
    return SimpleNamespace(turn_name=turn, move_stack=[None] * plies)


def _fake_time_in(state: ChessClockState) -> FakeMonotonic:
    """Give ``state`` a fake monotonic clock and return it, so a test moves time by hand."""
    clock = FakeMonotonic()
    state._now_fn = clock  # noqa: SLF001 - the clock state's injected time source
    return clock


def _state_with_clock(turn="black"):
    """ChessClockState wired to a fake game and a controllable time source.

    Default turn is 'black' to model an engine (black) whose move is pending
    while the human (white) is about to receive the clock.
    """
    state = ChessClockState()
    state.set_game_state(_fake_game(turn))
    state.set_timed_mode(True)
    state.set_times(300, 300)
    clock = _fake_time_in(state)
    return state, clock


# ---------------------------------------------------------------------------
# State: forced active color override (grace window + hand-off)
# ---------------------------------------------------------------------------


def test_grace_period_reports_no_active_side():
    """During the grace delay neither side is the active clock.

    Why: the engine "pressed its clock" but the human has not started theirs yet.
    How a regression manifests: if active_color still returned the board turn
    (black/engine) the engine's clock would keep counting during the delay.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    # Board turn is still black (engine's move not yet transcribed).
    assert state.active_color is None


def test_forced_side_active_after_delay():
    """After the grace delay the forced (human) side is active, not the board turn.

    Why: the human's clock must run during transcription once the delay elapses.
    How a regression manifests: returning the board turn (black) would count the
    engine's time; returning None forever would freeze both clocks.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    clock.now += 1  # grace elapsed
    assert state.active_color == "white"


def test_tick_during_grace_decrements_neither_side():
    """A tick inside the grace window leaves both clocks untouched.

    Why: the grace delay is a true pause for both players. How a regression
    manifests: the tick would decrement the board-turn side (engine) or the
    forced side prematurely.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    state.tick()
    assert state.white_time == 300
    assert state.black_time == 300


def test_tick_after_delay_decrements_forced_human_side_only():
    """After the delay a tick decrements the human (forced) side, not the engine.

    Why: this is the whole point -- transcription runs on the human's clock. How
    a regression manifests: black_time dropping would mean the engine is still
    being charged during transcription.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    clock.now += 1
    state.tick()
    assert state.white_time == 299
    assert state.black_time == 300


def test_clear_forced_active_color_restores_board_turn():
    """Clearing the override returns active_color to the natural board turn.

    Why: once the override is cleared normal turn-derived counting must resume.
    How a regression manifests: a lingering override would keep forcing the human
    side during the engine's next turn.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    clock.now += 1
    assert state.active_color == "white"
    state.clear_forced_active_color()
    assert state.active_color == "black"


def test_reset_clears_forced_active_color():
    """reset() drops any active override.

    Why: a new game must not inherit the previous game's transcription override.
    How a regression manifests: the first tick of the new game would count the
    wrong (previously forced) side.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    state.reset()
    # After reset the game state is untouched (turn black), so active follows it.
    assert state.active_color == "black"


def test_reset_ends_turn_grace():
    """reset() drops a grace window.

    Why: a new game must start counting at once. How a regression manifests:
    active_color is None for the first seconds of the new game.
    """
    state, _clock = _state_with_clock(turn="white")
    state.begin_turn_grace(delay_seconds=1)
    state.reset()
    assert state.active_color == "white"


def test_configure_clears_forced_active_color(clock_service):
    """configure() must drop a leftover engine-move hand-off override.

    Why: Lichess starts skip ``reset_clock`` so the Game-menu spec does not
    replace server remaining. An override left from a previous engine game
    would keep counting the human after their own ply (board turn is the
    opponent, forced color is still the human).

    How the regression manifests: after e2e4, ``active_color`` stays white.
    """
    service, state, game = clock_service
    game.turn_name = "black"
    state.begin_forced_active_color("white", delay_seconds=0)
    assert state.active_color == "white"

    service.configure(TimeControl.fischer_minutes(10, 0))

    assert state.active_color == "black"


def test_forced_and_board_turn_agree_after_transcription():
    """Once the board turn reaches the forced color the override is redundant.

    Why: after the human transcribes the engine's move the board turn flips to
    the human (the forced color); active_color must be that color either way.
    How a regression manifests: returning None here (mistaking agreement for a
    grace window) would stall the human's clock after transcription completes.
    """
    state, clock = _state_with_clock(turn="black")
    state.begin_forced_active_color("white", delay_seconds=1)
    clock.now += 1
    # Human transcribes: board turn flips to white (the forced color).
    state.set_game_state(_fake_game(turn="white", plies=1))
    assert state.active_color == "white"


# ---------------------------------------------------------------------------
# Service: configured delay + opponent-turn hand-off + auto-clear
# ---------------------------------------------------------------------------


@pytest.fixture
def clock_service():
    """A ChessClockService bound to a fresh singleton state and fake game."""
    state = reset_chess_clock()
    game = _fake_game(turn="black", plies=1)
    state.set_game_state(game)
    from universalchess.services.chess_clock import ChessClockService

    service = ChessClockService()
    return service, state, game


def test_service_default_engine_move_delay_is_one_second(clock_service):
    """The service defaults the engine-move clock delay to 1 second.

    Why: the agreed default grace is 1s. How a regression manifests: a 0 default
    would remove the pause; a large default would stall the human's clock.
    """
    service, _state, _game = clock_service
    assert service.engine_move_delay_seconds == 1


ENGINE_PLY_PLAYED = 2
"""Plies on the board once the engine (Black) has played its reply to 1. e4."""


def _engine_reply_played(game):
    """The engine's move is in the game at once: White, the human, is to move."""
    game.turn_name = "white"
    game.move_stack = [None] * ENGINE_PLY_PLAYED


def test_engine_move_grace_uses_configured_delay(clock_service):
    """After the engine's move is played neither clock counts for the configured delay.

    Why: the engine "presses its clock" as its move is played, and the human
    gets the configured grace to start moving its piece. How a regression
    manifests: the human's clock counting at once (active "white" inside the
    window) or the window ignoring the setting (still None after 2 seconds).
    """
    service, state, game = clock_service
    service.configure(TimeControl.fischer_minutes(5, 0))
    service.set_engine_move_delay_seconds(2)
    clock = _fake_time_in(state)
    _engine_reply_played(game)

    service.begin_engine_move_grace()

    assert state.active_color is None
    clock.now += 1
    assert state.active_color is None
    clock.now += 1
    assert state.active_color == "white"


@pytest.mark.parametrize(
    ("plies_after", "turn_after"),
    [
        pytest.param(ENGINE_PLY_PLAYED + 1, "black", id="the human moves at once"),
        pytest.param(ENGINE_PLY_PLAYED - 1, "black", id="the engine's move is taken back"),
    ],
)
def test_engine_move_grace_ends_when_the_ply_count_changes(clock_service, plies_after, turn_after):
    """The grace belongs to the engine's ply and ends with it.

    Why: a human who replies inside the window, or a takeback of the engine's
    move, puts the engine on move; its clock must count at once. How a
    regression manifests: active_color stays None for the rest of the window,
    so the engine thinks on nobody's time.
    """
    service, state, game = clock_service
    service.configure(TimeControl.fischer_minutes(5, 0))
    _fake_time_in(state)
    _engine_reply_played(game)
    service.begin_engine_move_grace()

    game.turn_name = turn_after
    game.move_stack = [None] * plies_after

    assert state.active_color == turn_after


def test_configure_ends_engine_move_grace(clock_service):
    """A new configuration drops a grace window left from the previous game.

    Why: a Lichess start skips reset_clock, so a window left from an engine
    game would otherwise pause the first seconds of the new game. How a
    regression manifests: active_color is None right after configure.
    """
    service, state, game = clock_service
    service.configure(TimeControl.fischer_minutes(5, 0))
    _fake_time_in(state)
    _engine_reply_played(game)
    service.begin_engine_move_grace()

    service.configure(TimeControl.fischer_minutes(10, 0))

    assert state.active_color == "white"


# ---------------------------------------------------------------------------
# Settings: engine_move_clock_delay_seconds persistence
# ---------------------------------------------------------------------------


def test_game_settings_default_engine_move_clock_delay_is_one():
    """GameSettings defaults engine_move_clock_delay_seconds to 1.

    Why: matches the agreed default grace. How a regression manifests: a missing
    field or wrong default would silently disable/alter the hand-off delay.
    """
    settings = GameSettings(section="test")
    assert settings.engine_move_clock_delay_seconds == 1


def test_game_settings_to_dict_exposes_engine_move_clock_delay():
    """to_dict surfaces engine_move_clock_delay_seconds for the menu/web binding.

    Why: the board menu and web settings read to_dict; an omitted key means the
    control cannot show or edit the value. How a regression manifests: KeyError
    or a stale default in the UI.
    """
    settings = GameSettings(section="test", engine_move_clock_delay_seconds=3)
    assert settings.to_dict()["engine_move_clock_delay_seconds"] == 3
