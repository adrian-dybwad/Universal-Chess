# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Return from Original Centaur through its own shutdown, so it saves first.

The DGT software writes its settings, saved games and clock state, and deletes
``settings/running.info``, only when Play/Pause is held to power the board off.
Stopping the process with a signal skips all of that. This sequencer, driven by
the serial tap, makes a return look like that long press instead:

1. A return is requested -- by releasing a held BACK, or from the web.
2. One idle key-poll reply on its way to Centaur is replaced by a PLAY
   key-down, and one about three seconds later by the matching key-up.
3. The DGT software saves and deletes ``running.info``. The sequencer sees the
   file gone and drops the one sleep command that follows, so the board stays
   powered for Universal Chess instead of switching off.

Guillaume (@Yogilours) worked this return out and tested it on a physical V2
Centaur: what ``running.info`` signals, the serial frames of a physical long
press, and letting the DGT software save and exit by itself with only its sleep
command dropped (https://github.com/adrian-dybwad/Universal-Chess/issues/9).
The key frames reproduce that capture and are addressed with the address of the
reply they replace, since boards differ.

A real Play/Pause press always wins: it abandons the return and nothing is
dropped or stopped, because the owner is powering off or pausing. When a save
cannot be confirmed -- ``running.info`` absent at the request, still present at
the save deadline, or Centaur still running after the exit deadline -- the
sequencer falls back to ``stop_centaur_fn``, the stop that was the whole return
before this existed.

Pure apart from the injected marker check, stop and clock, and thread-safe: the
tap's two pump threads and the web request's thread all call in.
"""

import enum
import logging
import threading
import time
from collections.abc import Callable

from universalchess.services.centaur_serial.decoder import (
    KEY_SIGNATURE,
    KeyEvent,
    PieceEvent,
    checksum,
)

log = logging.getLogger(__name__)

# The hold between key-down and key-up in the capture of a physical long press.
PLAY_HOLD_SECONDS = 3.022279433
# From the request until ``running.info`` must be gone. Covers waiting for an
# idle poll, the hold, and the DGT software starting its save.
SAVE_START_TIMEOUT_SECONDS = 15.0
# From the save until Centaur must have exited.
EXIT_AFTER_SAVE_TIMEOUT_SECONDS = 30.0
# How long after a physical Play/Pause release a return is still refused.
PHYSICAL_PLAY_QUIET_SECONDS = 5.0

PLAY_BUTTON = "PLAY"
BACK_BUTTON = "BACK"

# Both directions: a frame starts on a byte with the high bit set, and a
# length-field frame opens with that type byte and two 7-bit length bytes.
_FRAME_START_MIN = 0x80
_LENGTH_HEADER_BYTES = 3

# Board -> Centaur replies. An idle read is made only of empty key and piece
# replies: header (type, two length bytes, two address bytes) plus checksum.
_KEY_REPLY_TYPE = 0xB1
_PIECE_REPLY_TYPE = 0x85
_EMPTY_REPLY_LENGTH = 6
_ADDRESS_SLICE = slice(3, 5)
# The captured key payloads; the bytes after the key code are kept as captured.
_PLAY_DOWN_PAYLOAD = KEY_SIGNATURE + bytes.fromhex("04 00 00 00 00 2a")
_PLAY_UP_PAYLOAD = KEY_SIGNATURE + bytes.fromhex("00 04 00 00 1e 7d 27")

# Centaur -> board command framing, from the same capture work. An opcode not
# listed here means the framing is lost.
_SINGLE_BYTE_COMMANDS = frozenset({0x4D, 0x4E})
_FOUR_BYTE_COMMANDS = frozenset({0x87, 0x96, 0x94, 0x83, 0x98, 0x85})
_LENGTH_FIELD_COMMANDS = frozenset({0xB0, 0xB1, 0xB2, 0xF0, 0xF4})
_FOUR_BYTE_COMMAND_LENGTH = 4
_SLEEP_TYPE = 0xB2
_SLEEP_LENGTH = 7
_SLEEP_PAYLOAD_BYTE = 0x0A
_SLEEP_PAYLOAD_INDEX = 5


class NativeExitState(enum.Enum):
    """Where a return stands."""

    IDLE = "idle"
    AWAITING_BACK_RELEASE = "awaiting_back_release"
    AWAITING_IDLE_FOR_PLAY_DOWN = "awaiting_idle_for_play_down"
    HOLDING_PLAY = "holding_play"
    AWAITING_SAVE = "awaiting_save"
    AWAITING_EXIT = "awaiting_exit"
    STOPPED = "stopped"


class ReturnRequest(enum.Enum):
    """What a return request did."""

    STARTED = "started"
    STOPPED_WITHOUT_SAVE = "stopped_without_save"
    ALREADY_IN_PROGRESS = "already_in_progress"
    DEFERRED_TO_PHYSICAL_PLAY = "deferred_to_physical_play"


# A return is underway: the command stream is framed so the sleep can be found.
_RETURNING_STATES = frozenset(
    {
        NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN,
        NativeExitState.HOLDING_PLAY,
        NativeExitState.AWAITING_SAVE,
        NativeExitState.AWAITING_EXIT,
    }
)
# A synthetic key frame is still owed to Centaur.
_INJECTING_STATES = frozenset(
    {NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN, NativeExitState.HOLDING_PLAY}
)
# The save has not been seen, so the save deadline applies.
_BEFORE_SAVE_STATES = frozenset({*_INJECTING_STATES, NativeExitState.AWAITING_SAVE})
# A physical Play/Pause press still cancels the return.
_ABANDONABLE_STATES = frozenset({NativeExitState.AWAITING_BACK_RELEASE, *_BEFORE_SAVE_STATES})


def _key_frame(address: bytes, payload: bytes) -> bytes:
    """Build a key reply to Centaur at ``address``, with its length and checksum."""
    total = 5 + len(payload) + 1
    body = bytes((_KEY_REPLY_TYPE, (total >> 7) & 0x7F, total & 0x7F)) + address + payload
    return body + bytes((checksum(body),))


def _frame_board_replies(buffer: bytes) -> tuple[list[tuple[int, int]], int, bool]:
    """Split board replies into ``(start, end)`` frames by their length field.

    Returns the frames, the offset where the unframed remainder starts, and
    whether the framing held. It fails on a byte that cannot start a frame or a
    length too short to hold a header and checksum.
    """
    frames = []
    pos = 0
    while pos < len(buffer):
        header = buffer[pos : pos + _LENGTH_HEADER_BYTES]
        if header[0] < _FRAME_START_MIN or any(b & _FRAME_START_MIN for b in header[1:]):
            return frames, pos, False
        if len(header) < _LENGTH_HEADER_BYTES:
            break
        length = (header[1] << 7) | header[2]
        if length < _EMPTY_REPLY_LENGTH:
            return frames, pos, False
        if pos + length > len(buffer):
            break
        frames.append((pos, pos + length))
        pos += length
    return frames, pos, True


def _is_empty_reply(frame: bytes) -> bool:
    """Whether ``frame`` is a key or piece reply reporting nothing."""
    return (
        len(frame) == _EMPTY_REPLY_LENGTH
        and frame[0] in (_KEY_REPLY_TYPE, _PIECE_REPLY_TYPE)
        and checksum(frame[:-1]) == frame[-1]
    )


def _frame_commands(buffer: bytes) -> tuple[list[tuple[int, int]], int, bool]:
    """Split Centaur's commands into ``(start, end)`` frames.

    Same return shape as :func:`_frame_board_replies`. Fails on an opcode
    outside the known table or an implausible length field.
    """
    frames = []
    pos = 0
    while pos < len(buffer):
        opcode = buffer[pos]
        if opcode in _SINGLE_BYTE_COMMANDS:
            length = 1
        elif opcode in _FOUR_BYTE_COMMANDS:
            length = _FOUR_BYTE_COMMAND_LENGTH
        elif opcode in _LENGTH_FIELD_COMMANDS:
            if pos + _LENGTH_HEADER_BYTES > len(buffer):
                break
            high, low = buffer[pos + 1], buffer[pos + 2]
            if high & _FRAME_START_MIN or low & _FRAME_START_MIN:
                return frames, pos, False
            length = (high << 7) | low
            # Shorter than its own opcode and length bytes cannot be real.
            if length < _LENGTH_HEADER_BYTES:
                return frames, pos, False
        else:
            return frames, pos, False
        if pos + length > len(buffer):
            break
        frames.append((pos, pos + length))
        pos += length
    return frames, pos, True


def _is_sleep(frame: bytes) -> bool:
    """Whether ``frame`` is the sleep command, at any board address."""
    return (
        len(frame) == _SLEEP_LENGTH
        and frame[0] == _SLEEP_TYPE
        and frame[_SLEEP_PAYLOAD_INDEX] == _SLEEP_PAYLOAD_BYTE
        and checksum(frame[:-1]) == frame[-1]
    )


class NativeExitSequencer:
    """Run one return from Original Centaur at a time, by its own long-PLAY shutdown.

    The tap calls :meth:`observe` with events decoded from the *physical*
    board stream -- never the rewritten one, or the synthetic PLAY would read
    as a person pressing Play/Pause and abandon its own return.

    Args:
        running_marker_exists: Whether ``settings/running.info`` is present.
            The DGT software deletes it when its save completes.
        stop_centaur_fn: The fallback stop, used when no save can be confirmed.
        clock_fn: Monotonic seconds.
        play_hold_seconds / save_start_timeout_seconds / exit_timeout_seconds /
            play_quiet_seconds: The timings above; injectable for tests.

    """

    def __init__(
        self,
        *,
        running_marker_exists: Callable[[], bool],
        stop_centaur_fn: Callable[[], None],
        clock_fn: Callable[[], float] = time.monotonic,
        play_hold_seconds: float = PLAY_HOLD_SECONDS,
        save_start_timeout_seconds: float = SAVE_START_TIMEOUT_SECONDS,
        exit_timeout_seconds: float = EXIT_AFTER_SAVE_TIMEOUT_SECONDS,
        play_quiet_seconds: float = PHYSICAL_PLAY_QUIET_SECONDS,
    ) -> None:
        """Start idle; see the class docstring for the arguments."""
        self._running_marker_exists = running_marker_exists
        self._stop_centaur_fn = stop_centaur_fn
        self._clock_fn = clock_fn
        self._play_hold_seconds = play_hold_seconds
        self._save_start_timeout_seconds = save_start_timeout_seconds
        self._exit_timeout_seconds = exit_timeout_seconds
        self._play_quiet_seconds = play_quiet_seconds

        self._lock = threading.Lock()
        self._state = NativeExitState.IDLE
        # Deadlines are stored as absolute times and compared with >=, so a
        # deadline is met at exactly the clock value it names.
        self._save_due_at = 0.0
        self._play_up_due_at = 0.0
        self._exit_due_at = 0.0
        self._physical_play_held = False
        self._physical_play_quiet_at = float("-inf")
        self._board_carry = b""
        self._command_carry = b""
        self._command_framing_lost = False
        self._sleep_dropped = False

    @property
    def state(self) -> NativeExitState:
        """Where the current return stands."""
        with self._lock:
            return self._state

    def back_hold_detected(self) -> None:
        """BACK has been held past the exit threshold; return once it is released."""
        with self._lock:
            if self._state is NativeExitState.IDLE:
                log.info("[CentaurReturn] BACK held; returning when it is released")
                self._state = NativeExitState.AWAITING_BACK_RELEASE

    def observe(self, event: PieceEvent | KeyEvent) -> None:
        """Track the physical Play/Pause and BACK keys."""
        if not isinstance(event, KeyEvent):
            return
        with self._lock:
            if event.button == PLAY_BUTTON:
                self._observe_physical_play_locked(event)
                return
            if (
                event.button != BACK_BUTTON
                or event.is_down
                or self._state is not NativeExitState.AWAITING_BACK_RELEASE
            ):
                return
            outcome = self._begin_locked()
        self._after_begin(outcome)

    def request(self) -> ReturnRequest:
        """Ask for a return, as the web does."""
        with self._lock:
            if self._state is not NativeExitState.IDLE:
                return ReturnRequest.ALREADY_IN_PROGRESS
            outcome = self._begin_locked()
        self._after_begin(outcome)
        return outcome

    def filter_board_to_centaur(self, data: bytes) -> bytes:
        """Return ``data`` with an owed PLAY frame in place of one idle key reply.

        Only a read made wholly of complete empty key and piece replies is
        rewritten, and only a reply that starts in this read: anything else may
        carry what a person did on the board, or would hand Centaur part of one
        frame and part of another.
        """
        with self._lock:
            if self._state not in _INJECTING_STATES:
                self._board_carry = b""
                return data
            buffer = self._board_carry + data
            carried = len(self._board_carry)
            frames, framed_to, framing_held = _frame_board_replies(buffer)
            self._board_carry = buffer[framed_to:] if framing_held else b""
            if not framing_held or framed_to != len(buffer):
                return data
            if not all(_is_empty_reply(buffer[start:end]) for start, end in frames):
                return data
            slot = next(
                (
                    (start, end)
                    for start, end in frames
                    if start >= carried and buffer[start] == _KEY_REPLY_TYPE
                ),
                None,
            )
            if slot is None:
                return data
            start, end = slot
            replacement = self._owed_key_frame_locked(buffer[start:end][_ADDRESS_SLICE])
            if replacement is None:
                return data
            return data[: start - carried] + replacement + data[end - carried :]

    def filter_centaur_to_board(self, data: bytes) -> bytes:
        """Return ``data`` without the sleep command that ends a confirmed native save.

        Drops one sleep, once, and only one that starts in this write. Once the
        command framing is lost nothing is ever dropped: a byte run that looks
        like a sleep could be part of another command, and passing it at worst
        lets the board sleep as the DGT software asked.
        """
        with self._lock:
            if self._state not in _RETURNING_STATES or self._command_framing_lost:
                return data
            buffer = self._command_carry + data
            carried = len(self._command_carry)
            frames, framed_to, framing_held = _frame_commands(buffer)
            if not framing_held:
                log.warning(
                    "[CentaurReturn] unknown Centaur command 0x%02x; the sleep after "
                    "the save will not be dropped",
                    buffer[framed_to],
                )
                self._command_framing_lost = True
                self._command_carry = b""
                return data
            self._command_carry = buffer[framed_to:]
            if self._sleep_dropped:
                return data
            for start, end in frames:
                if start < carried or not _is_sleep(buffer[start:end]):
                    continue
                if not self._save_confirmed_locked():
                    return data
                log.info("[CentaurReturn] dropped the sleep after the save")
                self._sleep_dropped = True
                return data[: start - carried] + data[end - carried :]
            return data

    def tick(self) -> None:
        """Confirm the save and apply the deadlines; called on every relay loop."""
        with self._lock:
            self._save_confirmed_locked()
            reason = self._missed_deadline_locked()
            if reason is None:
                return
            self._state = NativeExitState.STOPPED
        log.warning("[CentaurReturn] %s; stopping Original Centaur without its save", reason)
        self._stop_centaur_fn()

    def _observe_physical_play_locked(self, event: KeyEvent) -> None:
        if not event.is_down:
            self._physical_play_held = False
            self._physical_play_quiet_at = self._clock_fn() + self._play_quiet_seconds
            return
        self._physical_play_held = True
        if self._state in _ABANDONABLE_STATES:
            log.info("[CentaurReturn] Play/Pause pressed on the board; return abandoned")
            self._state = NativeExitState.IDLE

    def _begin_locked(self) -> ReturnRequest:
        if self._physical_play_in_use_locked():
            self._state = NativeExitState.IDLE
            return ReturnRequest.DEFERRED_TO_PHYSICAL_PLAY
        if not self._running_marker_exists():
            self._state = NativeExitState.STOPPED
            return ReturnRequest.STOPPED_WITHOUT_SAVE
        self._state = NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN
        self._save_due_at = self._clock_fn() + self._save_start_timeout_seconds
        self._board_carry = b""
        self._command_carry = b""
        return ReturnRequest.STARTED

    def _after_begin(self, outcome: ReturnRequest) -> None:
        """Log the outcome and, when no save is possible, stop outside the lock."""
        if outcome is ReturnRequest.STARTED:
            log.info("[CentaurReturn] return started; pressing Play/Pause for Centaur")
        elif outcome is ReturnRequest.DEFERRED_TO_PHYSICAL_PLAY:
            log.info("[CentaurReturn] Play/Pause in use on the board; return not started")
        elif outcome is ReturnRequest.STOPPED_WITHOUT_SAVE:
            log.warning("[CentaurReturn] no running.info, so no save to wait for; stopping")
            self._stop_centaur_fn()

    def _physical_play_in_use_locked(self) -> bool:
        return self._physical_play_held or self._clock_fn() < self._physical_play_quiet_at

    def _owed_key_frame_locked(self, address: bytes) -> bytes | None:
        """Return the PLAY frame due now, advancing the state, or None if none is due."""
        now = self._clock_fn()
        if self._state is NativeExitState.AWAITING_IDLE_FOR_PLAY_DOWN:
            self._state = NativeExitState.HOLDING_PLAY
            self._play_up_due_at = now + self._play_hold_seconds
            return _key_frame(address, _PLAY_DOWN_PAYLOAD)
        if now >= self._play_up_due_at:
            self._state = NativeExitState.AWAITING_SAVE
            return _key_frame(address, _PLAY_UP_PAYLOAD)
        return None

    def _save_confirmed_locked(self) -> bool:
        """Whether the save is done, moving to AWAITING_EXIT when first seen."""
        if self._state is NativeExitState.AWAITING_EXIT:
            return True
        if self._state is not NativeExitState.AWAITING_SAVE or self._running_marker_exists():
            return False
        log.info("[CentaurReturn] Original Centaur saved (running.info removed)")
        self._state = NativeExitState.AWAITING_EXIT
        self._exit_due_at = self._clock_fn() + self._exit_timeout_seconds
        return True

    def _missed_deadline_locked(self) -> str | None:
        now = self._clock_fn()
        if self._state in _BEFORE_SAVE_STATES and now >= self._save_due_at:
            return f"no save within {self._save_start_timeout_seconds:g} s of the request"
        if self._state is NativeExitState.AWAITING_EXIT and now >= self._exit_due_at:
            return f"Centaur still running {self._exit_timeout_seconds:g} s after its save"
        return None
