# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the native-shutdown return from Original Centaur to Universal Chess.

Background / why these tests exist
----------------------------------
Holding BACK in translate mode used to SIGTERM the Centaur process. The DGT
software never ran its own save, so ``settings/running.info`` stayed behind and
the owner's settings, saved games, and clocks were lost on every return
(reported in issue #9 by the owner who also worked out the fix below).

The DGT software saves when Play/Pause is held to power the board off. The
sequencer reproduces that gesture inside the serial tap: after a held BACK is
released (or the web asks), it replaces one idle key-poll reply with a PLAY
key-down, replaces another with the matching key-up about three seconds later,
lets the DGT software save and delete ``running.info`` itself, and drops the one
sleep command that follows so the board stays on for Universal Chess.

The frames below are the reporter's captures from a physical Centaur (board
address ``06 50``). The sequencer must reproduce them exactly at that address
and re-address them for any other board, because UC's own driver discovers the
address per board instead of assuming one.

When the native save cannot be confirmed, the return falls back to the old stop
so the board can never be left stranded in Centaur.
"""

import logging

import pytest

from universalchess.services.centaur_serial.decoder import EventDecoder, KeyEvent, checksum
from universalchess.services.centaur_serial.native_exit import (
    EXIT_AFTER_SAVE_TIMEOUT_SECONDS,
    PHYSICAL_PLAY_QUIET_SECONDS,
    PLAY_HOLD_SECONDS,
    SAVE_START_TIMEOUT_SECONDS,
    NativeExitSequencer,
    NativeExitState,
    ReturnRequest,
)

# --- The reporter's captures (board address 06 50) --------------------------

# Board -> Centaur: the reply to a key poll when no key changed.
EMPTY_KEY_POLL = bytes.fromhex("b1 00 06 06 50 0d")
# Board -> Centaur: the reply to a piece poll when no piece moved.
EMPTY_PIECE_POLL = bytes.fromhex("85 00 06 06 50 61")
# Board -> Centaur: Play/Pause pressed, and released after a ~3 s hold. The
# bytes after the key code are kept exactly as captured.
PLAY_DOWN = bytes.fromhex("b1 00 10 06 50 00 14 0a 05 04 00 00 00 00 2a 68")
PLAY_UP = bytes.fromhex("b1 00 11 06 50 00 14 0a 05 00 04 00 00 1e 7d 27 01")
# Centaur -> board: the sleep command that powers the board off.
SLEEP_COMMAND = bytes.fromhex("b2 00 07 06 50 0a 19")

ADDRESS = (0x06, 0x50)
OTHER_ADDRESS = (0x3E, 0x5E)

PLAY_PRESSED = KeyEvent(button="PLAY", code=0x04, is_down=True)
PLAY_RELEASED = KeyEvent(button="PLAY", code=0x04, is_down=False)
BACK_RELEASED = KeyEvent(button="BACK", code=0x01, is_down=False)

# Far enough past any deadline that the boundary is not what is being tested.
WELL_PAST_SECONDS = 1000.0
JUST_BEFORE_SECONDS = 0.001


def _frame(frame_type: int, payload: bytes, address=ADDRESS) -> bytes:
    """A board protocol frame with a valid length and checksum."""
    total = 5 + len(payload) + 1
    body = bytes((frame_type, (total >> 7) & 0x7F, total & 0x7F, *address)) + payload
    return body + bytes((checksum(body),))


def _readdress(frame: bytes, address) -> bytes:
    """``frame`` with its address bytes replaced and its checksum recomputed."""
    body = frame[:3] + bytes(address) + frame[5:-1]
    return body + bytes((checksum(body),))


# Board -> Centaur: BACK released (a key frame that is not idle).
BACK_UP_FRAME = _frame(0xB1, bytes((0x00, 0x14, 0x0A, 0x05, 0x00, 0x01)))

# Centaur -> board traffic the sleep filter must frame and pass: an LED command
# (long frame), a board-state request (four-byte frame), and the one-byte wake.
LED_COMMAND = _frame(0xB0, bytes((0x05, 0x03, 0x00, 0x07, 0x38)))
BOARD_STATE_REQUEST = bytes((0x83, *ADDRESS, checksum(bytes((0x83, *ADDRESS)))))
WAKE = b"\x4d"
# An opcode the Centaur -> board framing does not know.
UNKNOWN_COMMAND = b"\x99\x01\x02"


class FakeClock:
    """A monotonic clock the test advances by hand."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Harness:
    """A sequencer with its marker, stop, and clock under the test's control."""

    def __init__(self, *, marker_exists: bool = True) -> None:
        self.marker_exists = marker_exists
        self.stops = 0
        self.clock = FakeClock()
        self.requested_at: float | None = None
        self.sequencer = NativeExitSequencer(
            running_marker_exists=lambda: self.marker_exists,
            stop_centaur_fn=self._stop,
            clock_fn=self.clock,
        )

    def _stop(self) -> None:
        self.stops += 1

    def to_centaur(self, data: bytes) -> bytes:
        return self.sequencer.filter_board_to_centaur(data)

    def to_board(self, data: bytes) -> bytes:
        return self.sequencer.filter_centaur_to_board(data)

    def request(self) -> ReturnRequest:
        """Ask for a return, remembering when, since the save deadline counts from it."""
        self.requested_at = self.clock.now
        return self.sequencer.request()

    def press_play_down(self) -> None:
        """Request a return and let the PLAY key-down go out."""
        assert self.request() is ReturnRequest.STARTED
        assert self.to_centaur(EMPTY_KEY_POLL) == PLAY_DOWN

    def hold_and_release_play(self) -> None:
        """Run the gesture to the point where the DGT software should save."""
        self.press_play_down()
        self.clock.advance(PLAY_HOLD_SECONDS)
        assert self.to_centaur(EMPTY_KEY_POLL) == PLAY_UP

    def save(self) -> None:
        """The DGT software deletes running.info, and the tap notices."""
        self.marker_exists = False
        self.sequencer.tick()


@pytest.fixture
def harness() -> Harness:
    return Harness()


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


def test_a_request_while_centaur_is_running_starts_the_native_shutdown(harness):
    """With ``running.info`` present, a request starts the gesture and stops nothing.

    Why: the marker is the DGT software's own statement that it has state to
    save, so that is when the native path must be taken instead of the stop.

    How a regression manifests: the request reports anything but STARTED, the
    stop runs, or the state does not move to waiting for an idle key poll.
    """
    assert harness.sequencer.request() is ReturnRequest.STARTED

    assert harness.sequencer.state is NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN
    assert harness.stops == 0


def test_a_request_without_running_info_stops_centaur_at_once():
    """No ``running.info`` means no save can be confirmed, so the old stop runs.

    Why: the native path waits for the DGT software to delete that file. If it
    is already absent, the wait could never end and the board would stay in
    Centaur; stopping at once is the behaviour before this feature.

    How a regression manifests: the stop does not run (the board is stranded),
    runs twice, or a PLAY key-down is still injected afterwards.
    """
    harness = Harness(marker_exists=False)

    assert harness.sequencer.request() is ReturnRequest.STOPPED_WITHOUT_SAVE

    assert harness.stops == 1
    assert harness.sequencer.state is NativeExitState.STOPPED
    assert harness.to_centaur(EMPTY_KEY_POLL) == EMPTY_KEY_POLL


def test_a_second_request_during_a_return_is_ignored(harness):
    """Only one gesture runs per return, whoever asks.

    Why: the web button and a held BACK can both ask while a return is already
    underway. A second gesture would press PLAY again mid-shutdown.

    How a regression manifests: the second request reports STARTED, or a second
    PLAY key-down appears among the idle polls that follow.
    """
    harness.press_play_down()

    assert harness.sequencer.request() is ReturnRequest.ALREADY_IN_PROGRESS
    harness.clock.advance(PLAY_HOLD_SECONDS)
    outputs = [harness.to_centaur(EMPTY_KEY_POLL) for _ in range(3)]

    assert outputs == [PLAY_UP, EMPTY_KEY_POLL, EMPTY_KEY_POLL]


@pytest.mark.parametrize(
    "released_seconds_ago",
    [None, PHYSICAL_PLAY_QUIET_SECONDS - JUST_BEFORE_SECONDS],
    ids=["play-still-held", "play-released-just-now"],
)
def test_a_request_while_physical_play_is_in_use_is_refused(harness, released_seconds_ago):
    """A physical Play/Pause in use wins over a return.

    Why: the owner may be powering the board off with the real button. A
    synthetic PLAY pressed into that gesture would turn it into something the
    DGT software never saw a person do.

    How a regression manifests: the request starts, or a PLAY key-down is
    injected while the physical button is held or was released moments ago.
    """
    harness.sequencer.observe(PLAY_PRESSED)
    if released_seconds_ago is not None:
        harness.sequencer.observe(PLAY_RELEASED)
        harness.clock.advance(released_seconds_ago)

    assert harness.sequencer.request() is ReturnRequest.DEFERRED_TO_PHYSICAL_PLAY

    assert harness.to_centaur(EMPTY_KEY_POLL) == EMPTY_KEY_POLL
    assert harness.stops == 0


def test_a_request_after_physical_play_has_been_quiet_starts(harness):
    """The physical-PLAY refusal lasts only while the button is in use.

    Why: a short press of Play/Pause during a game must not disable the return
    for the rest of the session.

    How a regression manifests: the request is still refused once the quiet
    period after the release has passed.
    """
    harness.sequencer.observe(PLAY_PRESSED)
    harness.sequencer.observe(PLAY_RELEASED)
    harness.clock.advance(PHYSICAL_PLAY_QUIET_SECONDS)

    assert harness.sequencer.request() is ReturnRequest.STARTED


# ---------------------------------------------------------------------------
# The BACK gesture
# ---------------------------------------------------------------------------


def test_a_held_back_returns_only_once_it_is_released(harness):
    """The gesture starts on the release of the held BACK, not during the hold.

    Why: a PLAY pressed while BACK is still held is a chord, not the long
    Play/Pause press the DGT software saves on, so the key-down must wait for
    the BACK release.

    How a regression manifests: a PLAY key-down appears while BACK is still
    held, or does not appear after the release.
    """
    harness.sequencer.back_hold_detected()
    assert harness.sequencer.state is NativeExitState.AWAITING_BACK_RELEASE
    assert harness.to_centaur(EMPTY_KEY_POLL) == EMPTY_KEY_POLL

    harness.sequencer.observe(BACK_RELEASED)

    assert harness.sequencer.state is NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN
    assert harness.to_centaur(EMPTY_KEY_POLL) == PLAY_DOWN


def test_a_back_release_without_a_detected_hold_does_nothing(harness):
    """An ordinary BACK press inside Centaur is Centaur's, not a return.

    Why: BACK is a menu key in the DGT software. Only a hold past the exit
    threshold may start a return.

    How a regression manifests: a short BACK press starts the gesture.
    """
    harness.sequencer.observe(BACK_RELEASED)

    assert harness.sequencer.state is NativeExitState.IDLE
    assert harness.to_centaur(EMPTY_KEY_POLL) == EMPTY_KEY_POLL


# ---------------------------------------------------------------------------
# Injection into the board -> Centaur stream
# ---------------------------------------------------------------------------


def test_nothing_is_injected_without_a_request(harness):
    """With no return requested, every byte reaches Centaur unchanged.

    Why: the tap is a transparent relay. Injection is the one exception and is
    allowed only inside a requested return.

    How a regression manifests: an idle poll is rewritten during normal play.
    """
    chunk = EMPTY_PIECE_POLL + EMPTY_KEY_POLL

    assert harness.to_centaur(chunk) == chunk


def test_play_down_replaces_the_first_empty_key_poll_of_an_idle_read(harness):
    """The key-down takes the place of one empty key reply; nothing else moves.

    Why: Centaur asked for a key poll and is owed exactly one reply. Replacing
    that reply (not adding to it) keeps the request/reply pairing intact. The
    read carries a piece poll first and a second empty key poll after, to show
    that only the first key reply is replaced.

    How a regression manifests: the bytes differ from the reporter's captured
    key-down, a frame is added or lost, or the piece poll is touched.
    """
    harness.sequencer.request()

    out = harness.to_centaur(EMPTY_PIECE_POLL + EMPTY_KEY_POLL + EMPTY_KEY_POLL)

    assert out == EMPTY_PIECE_POLL + PLAY_DOWN + EMPTY_KEY_POLL
    assert harness.sequencer.state is NativeExitState.HOLDING_PLAY


def test_play_up_follows_once_the_measured_hold_has_elapsed(harness):
    """The key-up goes out on the first idle poll after the ~3 s hold.

    Why: the DGT software powers off (and saves) only on a long press; the
    reporter measured the hold that works. Releasing early is a short press,
    which the DGT software reads as pause.

    How a regression manifests: the key-up goes out before the hold has
    elapsed, never goes out, or the state does not move to awaiting the save.
    """
    harness.press_play_down()

    harness.clock.advance(PLAY_HOLD_SECONDS - JUST_BEFORE_SECONDS)
    assert harness.to_centaur(EMPTY_KEY_POLL) == EMPTY_KEY_POLL
    harness.clock.advance(JUST_BEFORE_SECONDS)
    assert harness.to_centaur(EMPTY_KEY_POLL) == PLAY_UP

    assert harness.sequencer.state is NativeExitState.AWAITING_SAVE


@pytest.mark.parametrize("address", [ADDRESS, OTHER_ADDRESS], ids=["0650", "3e5e"])
def test_synthetic_play_frames_carry_the_live_board_address(harness, address):
    """The injected frames use the address of the reply they replace.

    Why: the reporter's patch hardcoded ``06 50``. UC's own driver discovers the
    address per board, so on a board with another address hardcoded frames
    would be rejected by the DGT software and the return would never save.

    How a regression manifests: the address bytes stay ``06 50`` on the other
    board, the checksum is wrong, or the frames no longer decode as PLAY.
    """
    empty_poll = _readdress(EMPTY_KEY_POLL, address)
    harness.sequencer.request()

    down = harness.to_centaur(empty_poll)
    harness.clock.advance(PLAY_HOLD_SECONDS)
    up = harness.to_centaur(empty_poll)

    assert down == _readdress(PLAY_DOWN, address)
    assert up == _readdress(PLAY_UP, address)
    assert EventDecoder().feed(down + up) == [PLAY_PRESSED, PLAY_RELEASED]


@pytest.mark.parametrize(
    "chunk",
    [
        pytest.param(BACK_UP_FRAME + EMPTY_KEY_POLL, id="carries-a-key-event"),
        pytest.param(EMPTY_KEY_POLL + b"\x11", id="carries-an-unknown-byte"),
        pytest.param(EMPTY_KEY_POLL + EMPTY_KEY_POLL[:3], id="ends-mid-frame"),
        pytest.param(EMPTY_PIECE_POLL, id="has-no-key-reply"),
        pytest.param(EMPTY_KEY_POLL[:-1] + b"\x00", id="bad-checksum"),
    ],
)
def test_a_read_that_is_not_wholly_idle_passes_unchanged(harness, chunk):
    """Injection happens only into a read made entirely of idle replies.

    Why: a read with a key event, unrecognised bytes, a frame cut off at the
    end, or a corrupt frame may carry something the person did on the board.
    Rewriting part of it could swallow that event or desynchronise Centaur.
    ``has-no-key-reply`` is idle but has no key reply to replace.

    How a regression manifests: the bytes are changed, or the state moves on as
    if the key-down had been sent.
    """
    harness.sequencer.request()

    assert harness.to_centaur(chunk) == chunk
    assert harness.sequencer.state is NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN


def test_an_empty_key_poll_split_across_reads_is_not_replaced(harness):
    """Only a reply that starts in the current read can be replaced.

    Why: the start of a split reply has already been forwarded to Centaur, so
    replacing its remainder would hand Centaur half of one frame and half of
    another. A whole idle reply after it in the same read is safe.

    How a regression manifests: the first read is changed, or the second read
    does not get the key-down in place of its whole empty reply.
    """
    harness.sequencer.request()
    head, tail = EMPTY_KEY_POLL[:3], EMPTY_KEY_POLL[3:]

    assert harness.to_centaur(head) == head
    assert harness.to_centaur(tail + EMPTY_KEY_POLL) == tail + PLAY_DOWN


# ---------------------------------------------------------------------------
# The physical Play/Pause button has priority
# ---------------------------------------------------------------------------


def _no_return_requested(_h: Harness) -> None:
    pass


def _requested(h: Harness) -> None:
    h.request()


def _holding(h: Harness) -> None:
    h.press_play_down()


def _awaiting_save(h: Harness) -> None:
    h.hold_and_release_play()


@pytest.mark.parametrize(
    "reach_stage",
    [_requested, _holding, _awaiting_save],
    ids=["before-key-down", "while-holding", "awaiting-save"],
)
def test_a_physical_play_during_a_return_abandons_it(harness, reach_stage):
    """A real PLAY press ends the return: no more injection, no sleep dropped, no stop.

    Why: the owner pressing the real button is powering the board off or
    pausing, and the board must do what they asked. Dropping the sleep would
    keep a board on that its owner turned off; the fallback stop would kill a
    DGT save the owner started.

    How a regression manifests: a key-up is still injected, the sleep command
    is dropped, or the fallback stop runs after the deadlines pass.
    """
    reach_stage(harness)

    harness.sequencer.observe(PLAY_PRESSED)
    harness.clock.advance(PLAY_HOLD_SECONDS)
    after_veto = harness.to_centaur(EMPTY_KEY_POLL)
    harness.marker_exists = False
    sleep_out = harness.to_board(SLEEP_COMMAND)
    harness.clock.advance(WELL_PAST_SECONDS)
    harness.sequencer.tick()

    assert harness.sequencer.state is NativeExitState.IDLE
    assert after_veto == EMPTY_KEY_POLL
    assert sleep_out == SLEEP_COMMAND
    assert harness.stops == 0


# ---------------------------------------------------------------------------
# The sleep command after the save
# ---------------------------------------------------------------------------


def test_the_sleep_after_a_native_save_is_dropped_exactly_once(harness):
    """The one sleep that follows the save is dropped; its neighbours and later ones pass.

    Why: the DGT software ends its shutdown by telling the board to sleep. Left
    alone, that powers the board off instead of handing it to Universal Chess.
    Only that one command is dropped, so a later power-off still works.

    How a regression manifests: the sleep reaches the board, a neighbouring
    command is lost, or a second sleep is also dropped.
    """
    harness.hold_and_release_play()
    harness.save()

    first = harness.to_board(LED_COMMAND + SLEEP_COMMAND + BOARD_STATE_REQUEST + WAKE)
    second = harness.to_board(SLEEP_COMMAND)

    assert first == LED_COMMAND + BOARD_STATE_REQUEST + WAKE
    assert second == SLEEP_COMMAND
    assert harness.sequencer.state is NativeExitState.AWAITING_EXIT


def test_the_sleep_is_dropped_when_it_arrives_before_the_next_tick(harness):
    """The save is confirmed when the sleep arrives, not only on the periodic tick.

    Why: the DGT software deletes ``running.info`` and sends the sleep within
    moments. If only the tick checked the marker, a sleep arriving between the
    deletion and the next tick would power the board off.

    How a regression manifests: the sleep reaches the board.
    """
    harness.hold_and_release_play()
    harness.marker_exists = False

    assert harness.to_board(SLEEP_COMMAND) == b""


@pytest.mark.parametrize(
    "reach_stage",
    [_no_return_requested, _requested, _awaiting_save],
    ids=["no-return-requested", "before-key-down", "marker-still-present"],
)
def test_the_sleep_passes_when_no_native_save_is_confirmed(harness, reach_stage):
    """Without a confirmed native save, a sleep command is the owner's power-off.

    Why: a physical Play/Pause power-off and a low-battery shutdown both end in
    this command, and the board must sleep for them. Only a save the sequencer
    itself started and saw complete may drop it.

    How a regression manifests: the sleep is dropped.
    """
    reach_stage(harness)

    assert harness.to_board(SLEEP_COMMAND) == SLEEP_COMMAND


def test_a_sleep_split_across_writes_passes(harness):
    """A sleep whose first bytes were already forwarded cannot be withdrawn.

    Why: dropping only the remainder would leave the board with a partial frame
    and desynchronise every command after it.

    How a regression manifests: either half is removed.
    """
    harness.hold_and_release_play()
    harness.save()
    head, tail = SLEEP_COMMAND[:4], SLEEP_COMMAND[4:]

    assert harness.to_board(head) == head
    assert harness.to_board(tail) == tail


def test_unrecognised_command_traffic_stops_sleep_dropping_for_the_session(harness):
    """After bytes the framing does not know, no command is ever dropped.

    Why: once the Centaur -> board framing is lost, a byte run that looks like
    a sleep command could be part of another command. Passing everything is the
    safe failure: at worst the board sleeps as the DGT software asked.

    How a regression manifests: a sleep is dropped after the unknown bytes.
    """
    harness.hold_and_release_play()
    harness.save()

    assert harness.to_board(UNKNOWN_COMMAND) == UNKNOWN_COMMAND
    assert harness.to_board(SLEEP_COMMAND) == SLEEP_COMMAND


# ---------------------------------------------------------------------------
# Fallback to the stop
# ---------------------------------------------------------------------------


def _fallback_warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.parametrize(
    "reach_stage",
    [_requested, _holding, _awaiting_save],
    ids=["no-idle-poll-arrived", "still-holding", "save-never-started"],
)
def test_the_stop_runs_when_the_save_has_not_started_in_time(caplog, harness, reach_stage):
    """``running.info`` still present at the save deadline means stop, as before.

    Why: if the gesture never got out, or the DGT software ignored it, nothing
    will ever delete the marker. Without a deadline the board would stay in
    Centaur until someone powered it off. The deadline is counted from the
    request, so each stuck stage is covered. The stop loses nothing more than
    the stop always did.

    How a regression manifests: the stop runs before the deadline, does not run
    at it, or runs without a warning naming the fallback.
    """
    reach_stage(harness)
    caplog.set_level(logging.WARNING)
    remaining = harness.requested_at + SAVE_START_TIMEOUT_SECONDS - harness.clock.now

    harness.clock.advance(remaining - JUST_BEFORE_SECONDS)
    harness.sequencer.tick()
    assert harness.stops == 0
    harness.clock.advance(JUST_BEFORE_SECONDS)
    harness.sequencer.tick()

    assert harness.stops == 1
    assert harness.sequencer.state is NativeExitState.STOPPED
    assert len(_fallback_warnings(caplog)) == 1


def test_the_stop_runs_when_centaur_saved_but_did_not_exit(caplog, harness):
    """A finished save followed by no exit is stopped after the exit deadline.

    Why: the data is on disk once ``running.info`` is gone, so stopping then is
    safe, and a DGT process that lingers would otherwise hold the board.

    How a regression manifests: the stop runs before the deadline, never runs,
    or runs without a warning.
    """
    harness.hold_and_release_play()
    harness.save()
    caplog.set_level(logging.WARNING)

    harness.clock.advance(EXIT_AFTER_SAVE_TIMEOUT_SECONDS - JUST_BEFORE_SECONDS)
    harness.sequencer.tick()
    assert harness.stops == 0
    harness.clock.advance(JUST_BEFORE_SECONDS)
    harness.sequencer.tick()

    assert harness.stops == 1
    assert len(_fallback_warnings(caplog)) == 1


def test_a_save_that_started_in_time_is_not_stopped_at_the_save_deadline(harness):
    """Once the save is seen, only the exit deadline applies.

    Why: the save deadline is about a save that never began. Applying it after
    the marker is gone would kill a DGT process that is finishing normally.

    How a regression manifests: the stop runs at the save deadline although the
    save was confirmed.
    """
    harness.hold_and_release_play()
    harness.save()

    harness.clock.advance(SAVE_START_TIMEOUT_SECONDS)
    harness.sequencer.tick()

    assert harness.stops == 0
    assert harness.sequencer.state is NativeExitState.AWAITING_EXIT


def test_the_fallback_stop_runs_once(harness):
    """Later ticks after a fallback stop do not stop Centaur again.

    Why: each stop goes through the privileged helper; repeating it on every
    relay tick until the process is gone would flood the log and the helper.

    How a regression manifests: the stop count rises past one.
    """
    harness.sequencer.request()
    harness.clock.advance(SAVE_START_TIMEOUT_SECONDS)
    harness.sequencer.tick()
    harness.clock.advance(WELL_PAST_SECONDS)
    harness.sequencer.tick()

    assert harness.stops == 1
