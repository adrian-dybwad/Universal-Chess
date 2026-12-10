# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Centaur serial tap relay (transport + port lifecycle).

These pin the two behaviours that make the tap safe to run against the live
board: (1) the port swap and its guaranteed restore -- a botched restore strands
the real device behind a symlink and breaks both Centaur and UC -- and (2) the
verbatim forward path, which must never gate the board bytes on decoding while
still surfacing events and the hold-to-exit trigger. The privileged/OS ops are
injected, and the threaded case uses a real PTY so forwarding is exercised
end-to-end without hardware or root.
"""

import logging
import os
import subprocess
import threading
import time

import pytest

from universalchess.services.centaur_serial.decoder import (
    EventDecoder,
    HoldToExitDetector,
    KeyEvent,
    checksum,
)
from universalchess.services.centaur_serial.native_exit import NativeExitSequencer
from universalchess.services.centaur_serial.relay import (
    TAP_DEVICE,
    SerialTap,
    ThreadedSerialTap,
    heal_swapped_serial_node,
    pump_commands,
    pump_events,
)
from universalchess.tests.serial_admin_helper import load_serial_admin_helper

# The six setup steps in test_setup_performs_full_swap_sequence plus restore's
# rm and mv.
SETUP_AND_RESTORE_STEPS = 8


def build_frame(frame_type: int, payload: bytes) -> bytes:
    """Build a valid board -> app frame (see decoder tests for the layout)."""
    total = 1 + 2 + 2 + len(payload) + 1
    header = bytes((frame_type, (total >> 7) & 0x7F, total & 0x7F, 0x00, 0x00))
    body = header + payload
    return body + bytes((checksum(body),))


BACK_DOWN_FRAME = build_frame(0xB1, bytes((0x00, 0x14, 0x0A, 0x05, 0x01)))


class FakeSerial:
    """In-memory stand-in for pyserial.Serial with a thread-safe read queue."""

    def __init__(self) -> None:
        self._reads: list[bytes] = []
        self.written = bytearray()
        self.closed = False
        self._lock = threading.Lock()

    def queue(self, data: bytes) -> None:
        with self._lock:
            self._reads.append(data)

    def read(self, _size: int) -> bytes:
        with self._lock:
            return self._reads.pop(0) if self._reads else b""

    def write(self, data: bytes) -> int:
        with self._lock:
            self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def make_tap(*, real_exists: bool = False, is_link: bool = True, run_log: list | None = None):
    """Build a SerialTap with fully injected fakes (no /dev, no root, no pyserial)."""
    log = run_log if run_log is not None else []
    serial = FakeSerial()

    tap = SerialTap(
        run_cmd=lambda cmd: log.append(cmd),
        openpty_fn=lambda: (9001, 9002),  # high ints: os.close raises EBADF (caught)
        ttyname_fn=lambda _fd: "/dev/pts/7",
        configure_pty_fn=lambda _m, _s: None,
        serial_open_fn=lambda _dev, _baud: serial,
        exists_fn=lambda _path: real_exists,
        islink_fn=lambda _path: is_link,
    )
    return tap, log, serial


# ---------------------------------------------------------------------------
# Port lifecycle
# ---------------------------------------------------------------------------


def test_setup_performs_full_swap_sequence():
    """setup() runs the privileged swap in order and opens the real device.

    Why this test exists: the swap is the load-bearing step; a wrong order (e.g.
    moving the node after symlinking, or skipping the baud set) leaves Centaur
    talking to the wrong endpoint. Asserts the exact command sequence, the PTY
    wiring, and that the real device (``.real``) is what gets opened. Regression
    manifests as a missing/reordered command or the master fd not being captured.

    No step changes a mode: the service user opens the UART as it does outside
    translate mode, and Centaur runs as that user and so can open the PTY the
    tap created. A ``chmod 666`` here left the board UART world-writable, and
    ``mv`` carried that mode back to ``/dev/ttyS0`` until reboot.
    """
    tap, run_log, serial = make_tap(real_exists=False)
    tap.setup()

    assert run_log == [
        ["systemctl", "stop", "serial-getty@ttyS0.service"],
        ["fuser", "-k", "/dev/ttyS0"],
        ["fuser", "-k", "/dev/ttyS0.real"],
        ["mv", "/dev/ttyS0", "/dev/ttyS0.real"],
        ["stty", "-F", "/dev/ttyS0.real", "1000000"],
        ["ln", "-sf", "/dev/pts/7", "/dev/ttyS0"],
    ]
    assert tap.master_fd == 9001
    assert tap.serial is serial


def test_setup_self_heals_stale_real_node():
    """When ``.real`` already exists (crashed prior run), the move-aside is skipped.

    Why this test exists: repeating ``mv /dev/ttyS0 /dev/ttyS0.real`` after a
    crash would move the fresh symlink over the preserved real device and destroy
    the only handle to the hardware. Regression manifests as the mv command being
    present when ``.real`` already exists.
    """
    tap, run_log, _ = make_tap(real_exists=True)
    tap.setup()

    assert ["mv", "/dev/ttyS0", "/dev/ttyS0.real"] not in run_log


def test_restore_removes_symlink_and_moves_real_back():
    """restore() closes the handle, drops the symlink, and moves ``.real`` back.

    Why this test exists: this is the guarantee that the board is usable again
    after the tap stops. Asserts the serial is closed and the two node commands
    run in order. Regression manifests as the real device left behind a symlink.
    """
    tap, run_log, serial = make_tap(real_exists=True, is_link=True)
    tap.setup()
    run_log.clear()

    tap.restore()

    assert serial.closed is True
    assert run_log == [
        ["rm", "-f", "/dev/ttyS0"],
        ["mv", "/dev/ttyS0.real", "/dev/ttyS0"],
    ]


def test_restore_is_noop_when_not_swapped():
    """restore() touches no device node when ``.real`` is absent.

    Why this test exists: guards the switch-back regression that stranded the
    board. ``/dev/ttyS0`` is normally a udev symlink to the real UART, so the old
    restore -- which removed it whenever it was *any* symlink -- would delete the
    restored node on a second (idempotent) restore call, leaving UC with no port
    to open and retrying forever. With ``.real`` absent (already restored / never
    swapped) restore must issue no rm and no mv. Regression manifests as an
    ``rm``/``mv`` appearing here, i.e. the real device being deleted.
    """
    tap, run_log, _ = make_tap(real_exists=False, is_link=True)
    run_log.clear()

    tap.restore()

    assert run_log == []


def test_restore_heals_when_device_missing_but_real_present():
    """restore() moves ``.real`` back even when our symlink is already gone.

    Why this test exists: a teardown interrupted after the symlink was removed
    (device missing) but before the move-back leaves the real device parked at
    ``.real``. Re-running restore must complete the move-back and must NOT try to
    rm the (nonexistent) device. Regression manifests as a spurious ``rm`` or the
    ``mv`` being skipped, leaving the board unusable until reboot.
    """
    tap, run_log, _ = make_tap(real_exists=True, is_link=False)
    run_log.clear()

    tap.restore()

    assert run_log == [["mv", "/dev/ttyS0.real", "/dev/ttyS0"]]


def test_restore_moves_real_back_even_if_symlink_removal_raises():
    """A failure removing the symlink must not prevent moving ``.real`` back.

    Why this test exists: the move-back is the step that actually restores the
    hardware; it must be attempted even if the prior step throws. A raising
    run_cmd on the ``rm`` is simulated. Regression manifests as the mv being
    skipped, stranding the device behind a symlink until reboot.
    """
    calls: list[list[str]] = []

    def flaky_run(cmd: list[str]) -> None:
        calls.append(cmd)
        if cmd[:2] == ["rm", "-f"]:
            raise subprocess.CalledProcessError(1, cmd)

    tap = SerialTap(
        run_cmd=flaky_run,
        openpty_fn=lambda: (9001, 9002),
        ttyname_fn=lambda _fd: "/dev/pts/7",
        configure_pty_fn=lambda _m, _s: None,
        serial_open_fn=lambda _dev, _baud: FakeSerial(),
        exists_fn=lambda _path: True,
        islink_fn=lambda _path: True,
    )
    tap.setup()
    calls.clear()

    tap.restore()  # must not raise

    assert ["mv", "/dev/ttyS0.real", "/dev/ttyS0"] in calls


class _RelayDefectError(Exception):
    """A failure the relay does not expect, standing in for a defect."""


def _swapped_tap(serial: "FakeSerial", run_cmd) -> SerialTap:
    """A tap in the swapped state (``.real`` present, ``/dev/ttyS0`` a symlink)."""
    tap = SerialTap(
        run_cmd=run_cmd,
        openpty_fn=lambda: (9001, 9002),
        ttyname_fn=lambda _fd: "/dev/pts/7",
        configure_pty_fn=lambda _m, _s: None,
        serial_open_fn=lambda _dev, _baud: serial,
        exists_fn=lambda _path: True,
        islink_fn=lambda _path: True,
    )
    tap.setup()
    return tap


def _error_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_refused_restore_step_is_logged_with_its_cause(caplog):
    """A helper that refuses a restore step is an error carrying the failure.

    Why: the failure was one ``log.error`` line; a stranded port is the state
    the operator most needs to diagnose.

    How a regression manifests: no error record, or one without ``exc_info``.
    """
    refusal = subprocess.CalledProcessError(1, ["mv"])

    def refuse_mv(cmd: list[str]) -> None:
        if cmd[0] == "mv" and cmd[1].endswith(".real"):
            raise refusal

    tap = _swapped_tap(FakeSerial(), refuse_mv)

    tap.restore()

    errors = _error_records(caplog)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is refusal


def test_a_defect_in_a_restore_step_raises():
    """A restore step failing for a reason the runner never gives is a defect.

    Why: every exception from the runner was caught and logged as a refused
    step, hiding a defect in the restore itself.

    How a regression manifests: ``restore`` returns normally.
    """

    def defective(cmd: list[str]) -> None:
        if cmd[0] == "rm":
            raise _RelayDefectError

    tap = _swapped_tap(FakeSerial(), defective)

    with pytest.raises(_RelayDefectError):
        tap.restore()


class _ClosingSerial(FakeSerial):
    """A serial handle whose ``close`` raises ``error``."""

    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self._close_error = error

    def close(self) -> None:
        raise self._close_error


@pytest.mark.parametrize(
    ("close_error", "expected_error_records"),
    [
        pytest.param(OSError("already closed"), 0, id="os-error"),
        pytest.param(_RelayDefectError("defect"), 1, id="defect"),
    ],
)
def test_a_failed_serial_close_still_moves_the_real_node_back(
    caplog, close_error, expected_error_records
):
    """The node move-back runs whatever closing the serial handle raised.

    Why: the close was ``except Exception: pass``, so a defect in it left no
    record; an ``OSError`` there is a handle already closed by teardown.

    How a regression manifests: the ``mv`` back is missing, an ``OSError``
    produces an error record, or a defect produces none (or one without its
    traceback).
    """
    calls: list[list[str]] = []
    tap = _swapped_tap(_ClosingSerial(close_error), calls.append)
    calls.clear()

    tap.restore()

    assert ["mv", "/dev/ttyS0.real", "/dev/ttyS0"] in calls
    errors = _error_records(caplog)
    assert len(errors) == expected_error_records
    assert all(r.exc_info[1] is close_error for r in errors)


# ---------------------------------------------------------------------------
# Tap device (must be the node Centaur opens, and the one the helper permits)
# ---------------------------------------------------------------------------


def test_tap_targets_the_node_centaur_opens():
    """The tap swaps /dev/ttyS0, the node the Centaur binary opens.

    Why this test exists: the Centaur binary opens /dev/ttyS0 directly on the
    Zero/Zero2W (confirmed by strace, and matching tools/dev-tools/proxies/
    centaur.py). A prior default of /dev/serial0 -- a node Centaur never opens --
    made the tap swap the wrong node: Centaur grabbed the real UART directly while
    the tap also held it, starving Centaur of board replies so it hung before
    drawing. Regression manifests as a tap node other than /dev/ttyS0.
    """
    assert TAP_DEVICE == "/dev/ttyS0"


def test_every_tap_command_is_one_the_root_helper_accepts(monkeypatch):
    """Each privileged step of setup and restore passes the helper's whitelist.

    Why this test exists: the tap's device-node steps run only through
    uc-centaur-serial-admin, which accepts a fixed node and baud. A tap that
    asks for anything else -- as the retired UC_CENTAUR_SERIAL_DEVICE override
    did -- has every step refused, and translate mode runs with no exit
    gesture and no logged cause beyond a refused sudo call.

    How a regression manifests: a changed node, ``.real`` name, getty unit,
    baud, or command shape on either side lists the refused argv here.
    """
    helper = load_serial_admin_helper()
    monkeypatch.setattr(
        helper, "valid_caller_pty", lambda path: helper.PTY_RE.fullmatch(path) is not None
    )
    setup_tap, setup_log, _ = make_tap(real_exists=False)
    setup_tap.setup()
    restore_tap, restore_log, _ = make_tap(real_exists=True, is_link=True)
    restore_tap.restore()

    issued = setup_log + restore_log
    refused = [argv for argv in issued if not helper.is_whitelisted(tuple(argv))]

    assert len(issued) == SETUP_AND_RESTORE_STEPS
    assert refused == []


# ---------------------------------------------------------------------------
# Swapped-node self-heal (called by UC's board controller before opening)
# ---------------------------------------------------------------------------


def _exists_map(present):
    """Return an exists_fn that reports True only for paths in ``present``."""
    return lambda path: path in present


def test_heal_moves_real_back_when_device_missing():
    """When the device is gone but ``.real`` remains, the real node is moved back.

    Why this test exists: this is the switch-back recovery. If a tap teardown was
    interrupted (UC killed mid-restore), /dev/serial0 is missing while
    /dev/serial0.real holds the hardware; UC must move it back before opening or
    it retries the open forever. Asserts the exact mv and a True (healed) result.
    Regression manifests as no mv issued (board never reconnects) or a wrong path.
    """
    calls = []
    healed = heal_swapped_serial_node(
        "/dev/serial0",
        exists_fn=_exists_map({"/dev/serial0.real"}),
        run_cmd=calls.append,
    )
    assert healed is True
    assert calls == [["mv", "/dev/serial0.real", "/dev/serial0"]]


def test_heal_is_noop_when_device_present():
    """A present device is left untouched (the normal, non-swapped case).

    Why this test exists: the heal must never disturb a healthy node. With the
    device present, no command may run and the result is False. Regression
    manifests as a spurious mv that would clobber the live port.
    """
    calls = []
    healed = heal_swapped_serial_node(
        "/dev/serial0",
        exists_fn=_exists_map({"/dev/serial0", "/dev/serial0.real"}),
        run_cmd=calls.append,
    )
    assert healed is False
    assert calls == []


def test_heal_is_noop_when_nothing_to_restore():
    """No device and no ``.real`` -> nothing to do (not a swapped state).

    Why this test exists: absent both nodes, there is no parked real device to
    restore, so heal must not fabricate a move. Regression manifests as an mv of
    a nonexistent ``.real`` that would fail or create a broken node.
    """
    calls = []
    healed = heal_swapped_serial_node(
        "/dev/serial0",
        exists_fn=_exists_map(set()),
        run_cmd=calls.append,
    )
    assert healed is False
    assert calls == []


# ---------------------------------------------------------------------------
# Pure pumps
# ---------------------------------------------------------------------------


def _draining_reader(chunks: list[bytes]):
    """Return (read_fn, should_stop): yields chunks then stops once drained."""
    state = {"i": 0}

    def read_fn() -> bytes:
        if state["i"] < len(chunks):
            chunk = chunks[state["i"]]
            state["i"] += 1
            return chunk
        return b""

    def should_stop() -> bool:
        return state["i"] >= len(chunks)

    return read_fn, should_stop


def test_pump_commands_forwards_bytes_verbatim():
    """The app -> board pump forwards every non-empty chunk unchanged.

    Why this test exists: this path carries Centaur's board commands; any
    reordering, coalescing loss, or dropping of a chunk would break the board
    protocol. An empty chunk in the middle must be a no-op, not a stop.
    Regression manifests as forwarded bytes differing from the input stream.
    """
    read_fn, should_stop = _draining_reader([b"abc", b"", b"de"])
    written = bytearray()
    pump_commands(read_fn, written.extend, should_stop, sleep_fn=lambda _s: None)
    assert bytes(written) == b"abcde"


def test_pump_commands_forwards_verbatim_and_surfaces_led_commands():
    """The app -> board pump forwards bytes AND decodes LED commands on the side.

    Why this test exists: capturing the stock Centaur software's LED intensity
    depends on this observer. A LED set frame must be (1) forwarded byte-for-byte
    to the board and (2) decoded into an LedCommand delivered to on_led, without
    the observer altering or gating the forward path. Regression manifests as
    altered forwarded bytes or a missing/incorrect LED command.
    """
    from universalchess.services.centaur_serial.command_decoder import (
        LedCommand,
        LedCommandDecoder,
    )

    # A real LED set frame: intensity 7 at square 0x38, speed 3, repeat 0.
    led_frame = bytes.fromhex("b0000b3e5e05030007381e".replace(" ", ""))
    # Recompute the checksum so the frame is valid regardless of the literal above.
    body = led_frame[:-1]
    led_frame = body + bytes((checksum(body),))

    read_fn, should_stop = _draining_reader([led_frame])
    written = bytearray()
    leds: list = []
    pump_commands(
        read_fn,
        written.extend,
        should_stop,
        sleep_fn=lambda _s: None,
        led_decoder=LedCommandDecoder(),
        on_led=leds.append,
    )

    assert bytes(written) == led_frame  # forwarded unchanged
    assert leds == [LedCommand(off=False, intensity=7, speed=3, repeat=0, squares=[0x38])]


class _DefectiveLedDecoder:
    """An LED decoder whose ``feed`` raises ``error``, counting its calls."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.feeds = 0

    def feed(self, _data: bytes):
        self.feeds += 1
        raise self.error


COMMAND_CHUNKS = [b"abc", b"de", b"fgh"]


def test_an_led_decode_defect_is_logged_once_and_stops_led_observation(caplog):
    """A decoder defect is one traceback, LED observation stops, forwarding goes on.

    Why: the decoder was fed every later chunk after a defect, and each failure
    was a one-line error -- at Centaur's poll rate, a line per poll for the
    rest of the session -- while its state after the defect was unknown.

    How a regression manifests: forwarded bytes differ from the input, the
    decoder is fed more than once, there is more than one error record, or the
    record lacks the defect's traceback.
    """
    decoder = _DefectiveLedDecoder(_RelayDefectError("decode"))
    read_fn, should_stop = _draining_reader(COMMAND_CHUNKS)
    written = bytearray()

    pump_commands(
        read_fn,
        written.extend,
        should_stop,
        sleep_fn=lambda _s: None,
        led_decoder=decoder,
        on_led=lambda _command: None,
    )

    assert bytes(written) == b"".join(COMMAND_CHUNKS)
    assert decoder.feeds == 1
    errors = _error_records(caplog)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is decoder.error


def test_a_defect_in_an_event_callback_is_logged_with_its_traceback(caplog):
    """A raising ``on_event`` is logged with its traceback and the pump goes on.

    Why: the relay's callback boundary logged one line without the traceback.

    How a regression manifests: forwarding stops, the exit does not fire, or
    the error record lacks ``exc_info``.
    """
    defect = _RelayDefectError("callback")

    def on_event(_event):
        raise defect

    read_fn, should_stop = _draining_reader([BACK_DOWN_FRAME])
    written = bytearray()
    exits: list[bool] = []

    pump_events(
        read_fn,
        written.extend,
        should_stop,
        decoder=EventDecoder(),
        detector=HoldToExitDetector(button="BACK", hold_seconds=0.0),
        on_event=on_event,
        on_exit=lambda: exits.append(True),
        sleep_fn=lambda _s: None,
    )

    assert bytes(written) == BACK_DOWN_FRAME
    assert exits == [True]
    errors = _error_records(caplog)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is defect


def test_pump_events_forwards_verbatim_and_decodes_and_exits():
    """The board -> app pump forwards bytes, surfaces events, and fires exit.

    Why this test exists: this is the whole value of the tap. A key-down BACK
    frame must be (1) forwarded byte-for-byte to Centaur, (2) decoded into a
    KeyEvent delivered to on_event, and (3) with a zero hold threshold, trigger
    on_exit exactly once. Regression manifests as altered forwarded bytes, a
    missing event, or the exit failing to fire.
    """
    read_fn, should_stop = _draining_reader([BACK_DOWN_FRAME])
    written = bytearray()
    events: list = []
    exits = {"n": 0}

    pump_events(
        read_fn,
        written.extend,
        should_stop,
        decoder=EventDecoder(),
        detector=HoldToExitDetector(button="BACK", hold_seconds=0.0),
        on_event=events.append,
        on_exit=lambda: exits.__setitem__("n", exits["n"] + 1),
        sleep_fn=lambda _s: None,
    )

    assert bytes(written) == BACK_DOWN_FRAME  # forwarded unchanged
    assert events == [KeyEvent(button="BACK", code=0x01, is_down=True)]
    assert exits["n"] == 1


def test_pump_events_forwards_unknown_bytes_without_events_or_exit():
    """Non-protocol bytes are still forwarded verbatim and trigger nothing.

    Why this test exists: the forward path must be transport-transparent even for
    bytes the decoder cannot frame, and garbage must never fire the exit gesture.
    Regression manifests as dropped bytes, a spurious event, or a false exit.
    """
    read_fn, should_stop = _draining_reader([b"\x11\x22\x33"])
    written = bytearray()
    events: list = []
    exits = {"n": 0}

    pump_events(
        read_fn,
        written.extend,
        should_stop,
        decoder=EventDecoder(),
        detector=HoldToExitDetector(button="BACK", hold_seconds=0.0),
        on_event=events.append,
        on_exit=lambda: exits.__setitem__("n", exits["n"] + 1),
        sleep_fn=lambda _s: None,
    )

    assert bytes(written) == b"\x11\x22\x33"
    assert events == []
    assert exits["n"] == 0


def test_pump_events_holds_board_bytes_until_release_event():
    """Board->Centaur bytes must not flow until the first-frame event is set.

    Why this test exists: in translate mode the shimmed first paint is slower
    than native serial, so a battery frame can reach Centaur's T5D update()
    while the framebuffer is still None (AttributeError tobytes, traceback on
    the panel). The hold is the gate. How the regression manifests: bytes are
    forwarded before release.set(), so the race is open again.

    should_stop is a separate Event, not "the reader is empty": the production
    stop flag is independent of whether a chunk is in flight, and the hold must
    still block after that chunk has been read.
    """
    release = threading.Event()
    stop = threading.Event()
    written = bytearray()
    state = {"i": 0}
    chunks = [BACK_DOWN_FRAME]

    def read_fn():
        if state["i"] < len(chunks):
            chunk = chunks[state["i"]]
            state["i"] += 1
            return chunk
        return b""

    def delayed_release():
        time.sleep(0.15)
        assert bytes(written) == b""
        release.set()
        time.sleep(0.05)
        stop.set()

    waiter = threading.Thread(target=delayed_release)
    waiter.start()
    pump_events(
        read_fn,
        written.extend,
        stop.is_set,
        decoder=EventDecoder(),
        sleep_fn=lambda _s: None,
        release_event=release,
        release_timeout_seconds=2.0,
    )
    waiter.join(timeout=2.0)
    assert bytes(written) == BACK_DOWN_FRAME


def test_pump_commands_releases_the_hold_when_centaur_transmits():
    """Centaur speaking must lift the first-frame hold immediately.

    Why this test exists: the hold guards board chatter arriving before Centaur
    is listening, but it was holding *every* first chunk -- including the reply
    to Centaur's own startup handshake. On an emulated host that handshake is the
    first board traffic, so its reply sat in the hold, ``doPing`` failed four
    times, and Centaur powered itself off without ever painting the frame the
    hold was waiting for. Measured on an Orange Pi Zero 2W: with the hold
    disabled the same launch produced zero PING failures.

    How the regression manifests: the event is not set after forwarding
    Centaur's bytes, so a reply chunk is delayed by the full timeout and the
    handshake starves exactly as it did on hardware.
    """
    release = threading.Event()
    stop = threading.Event()
    to_board = bytearray()
    state = {"i": 0}
    chunks = [BACK_DOWN_FRAME]

    def read_fn():
        if state["i"] < len(chunks):
            chunk = chunks[state["i"]]
            state["i"] += 1
            return chunk
        stop.set()
        return b""

    assert not release.is_set()

    pump_commands(
        read_fn,
        to_board.extend,
        stop.is_set,
        sleep_fn=lambda _s: None,
        release_event=release,
    )

    # Forwarded verbatim, and the hold lifted so the answer can come straight back.
    assert bytes(to_board) == BACK_DOWN_FRAME
    assert release.is_set()


def test_pump_commands_leaves_the_hold_alone_when_centaur_is_silent():
    """An idle Centaur must not lift the hold.

    Why this test exists: the release must be caused by Centaur actually
    transmitting, not merely by the pump running. If an idle read (the PTY
    master returns empty constantly) set the event, the hold would be dead on
    every launch and the pre-paint battery race it guards would be reopened on
    hardware that never had this problem.

    How the regression manifests: ``release`` is set despite nothing being
    forwarded, so the gate is permanently disabled.
    """
    release = threading.Event()
    stop = threading.Event()
    to_board = bytearray()
    reads = {"n": 0}

    def read_fn():
        reads["n"] += 1
        if reads["n"] > 5:
            stop.set()
        return b""

    pump_commands(
        read_fn,
        to_board.extend,
        stop.is_set,
        sleep_fn=lambda _s: None,
        release_event=release,
    )

    assert bytes(to_board) == b""
    assert not release.is_set()


def test_pump_commands_without_a_release_event_still_forwards():
    """Direct mode passes no hold, and the pump must not require one.

    Why this test exists: ``release_event`` is optional -- direct mode runs the
    tap with no first-frame gate at all. An unguarded ``.set()`` would raise
    AttributeError on None inside the forward path and kill the pump, taking the
    board link down in the mode that has nothing to do with translated frames.

    How the regression manifests: the forwarded bytes are missing because the
    pump died on the first chunk.
    """
    stop = threading.Event()
    to_board = bytearray()
    state = {"i": 0}
    chunks = [BACK_DOWN_FRAME]

    def read_fn():
        if state["i"] < len(chunks):
            chunk = chunks[state["i"]]
            state["i"] += 1
            return chunk
        stop.set()
        return b""

    pump_commands(read_fn, to_board.extend, stop.is_set, sleep_fn=lambda _s: None)

    assert bytes(to_board) == BACK_DOWN_FRAME


def test_pump_events_releases_hold_when_timeout_elapses():
    """A silent gateway must not deadlock the board link.

    Why this test exists: if Centaur never paints (shim/gateway failure), holding
    forever leaves the board mute. The timeout forwards anyway. How the
    regression manifests: the pump hangs past the timeout, or never forwards.
    """
    release = threading.Event()
    stop = threading.Event()
    written = bytearray()
    state = {"i": 0}
    chunks = [BACK_DOWN_FRAME]

    def read_fn():
        if state["i"] < len(chunks):
            chunk = chunks[state["i"]]
            state["i"] += 1
            return chunk
        return b""

    def stop_after_write():
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if bytes(written) == BACK_DOWN_FRAME:
                stop.set()
                return
            time.sleep(0.01)
        stop.set()

    waiter = threading.Thread(target=stop_after_write)
    waiter.start()
    pump_events(
        read_fn,
        written.extend,
        stop.is_set,
        decoder=EventDecoder(),
        sleep_fn=lambda _s: None,
        release_event=release,
        release_timeout_seconds=0.05,
    )
    waiter.join(timeout=2.0)
    assert bytes(written) == BACK_DOWN_FRAME


# ---------------------------------------------------------------------------
# Threaded lifecycle (real PTY, no hardware/root)
# ---------------------------------------------------------------------------


class PtyTap:
    """A SerialTap-shaped fake backed by a real PTY, for the threaded relay test.

    Uses os.openpty() so the master fd is genuinely bidirectional (a pipe is not),
    letting the board -> app forward be observed on the PTY slave. run_cmd is a
    no-op so nothing touches /dev.
    """

    def __init__(self) -> None:
        self._serial = FakeSerial()
        self._master_fd: int | None = None
        self.slave_fd: int | None = None
        self.restored = False

    def setup(self) -> None:
        import tty

        master_fd, slave_fd = os.openpty()
        tty.setraw(master_fd)
        tty.setraw(slave_fd)
        os.set_blocking(master_fd, False)
        self._master_fd = master_fd
        self.slave_fd = slave_fd

    @property
    def master_fd(self) -> int | None:
        return self._master_fd

    @property
    def serial(self) -> FakeSerial:
        return self._serial

    def restore(self) -> None:
        self.restored = True
        for fd in (self._master_fd, self.slave_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:  # noqa: S110 - test teardown; fd may already be closed
                    pass


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_threaded_tap_forwards_board_to_app_and_restores_on_stop():
    """start() swaps + pumps; a queued frame is forwarded to the PTY and decoded;
    stop() restores the port and ends the threads.

    Why this test exists: proves the thread wiring actually connects the pumps to
    the real fds and that stop() cleanly tears down. A queued BACK-down frame must
    reach the PTY slave verbatim and surface as an event; after stop() the tap
    must be restored and no relay thread left alive. Regression manifests as the
    frame not reaching the slave, no event, or a lingering thread after stop.
    """
    tap = PtyTap()
    events: list = []
    threaded = ThreadedSerialTap(
        tap,
        on_event=events.append,
        stop_centaur_fn=None,  # exit gesture disabled; lifecycle-only test
    )

    threaded.start()
    try:
        tap.serial.queue(BACK_DOWN_FRAME)
        assert _wait_until(lambda: events), "event was never decoded from the relayed frame"
        forwarded = _read_all(tap.slave_fd, min_len=len(BACK_DOWN_FRAME))
        assert forwarded == BACK_DOWN_FRAME
        assert events == [KeyEvent(button="BACK", code=0x01, is_down=True)]
    finally:
        threaded.stop(timeout=2.0)

    assert tap.restored is True
    assert all(
        not t.is_alive() for t in threading.enumerate() if t.name.startswith("centaur-serial")
    )


def _key_frame(code_bytes: bytes) -> bytes:
    """A key-poll reply carrying ``code_bytes`` after the key signature."""
    return build_frame(0xB1, bytes((0x00, 0x14, 0x0A, 0x05)) + code_bytes)


BACK_UP_FRAME = _key_frame(bytes((0x00, 0x01)))
EMPTY_KEY_POLL = build_frame(0xB1, b"")
# The reporter's captured PLAY frames, at this file's 00 00 address.
PLAY_DOWN_FRAME = _key_frame(bytes.fromhex("04 00 00 00 00 2a"))
PLAY_UP_FRAME = _key_frame(bytes.fromhex("00 04 00 00 1e 7d 27"))
SLEEP_COMMAND = build_frame(0xB2, b"\x0a")
LED_OFF_COMMAND = build_frame(0xB0, b"\x00")


class _MarkerAndStops:
    """``running.info`` presence and fallback stops, set and counted by the test."""

    def __init__(self) -> None:
        self.marker_exists = True
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1


def _native_exit_tap(state: _MarkerAndStops, **sequencer_kwargs):
    sequencer = NativeExitSequencer(
        running_marker_exists=lambda: state.marker_exists,
        stop_centaur_fn=state.stop,
        play_hold_seconds=0.0,
        **sequencer_kwargs,
    )
    tap = PtyTap()
    threaded = ThreadedSerialTap(tap, native_exit=sequencer, hold_seconds=0.0)
    return sequencer, tap, threaded


def test_threaded_tap_returns_through_the_native_shutdown():
    """A held and released BACK reaches Centaur as a PLAY long press, and the sleep is dropped.

    Why this test exists: the sequencer is only useful if the tap wires it in
    four places -- the hold detector, the decoded physical events, the board ->
    Centaur bytes, and the Centaur -> board bytes. The decoded events must come
    from the physical stream, not the rewritten one, or the synthetic PLAY
    would read as a physical press and abandon the return it belongs to.

    How a regression manifests: Centaur receives the empty polls instead of the
    PLAY frames (no injection, or a self-veto after the key-down), the sleep
    reaches the board, the LED command after it is lost, or the old stop runs.
    """
    state = _MarkerAndStops()
    _, tap, threaded = _native_exit_tap(state)
    board_chunks = [BACK_DOWN_FRAME, BACK_UP_FRAME, EMPTY_KEY_POLL, EMPTY_KEY_POLL]
    expected_at_centaur = BACK_DOWN_FRAME + BACK_UP_FRAME + PLAY_DOWN_FRAME + PLAY_UP_FRAME

    threaded.start()
    try:
        for chunk in board_chunks:
            tap.serial.queue(chunk)
        at_centaur = _read_all(tap.slave_fd, min_len=len(expected_at_centaur))
        state.marker_exists = False
        os.write(tap.slave_fd, SLEEP_COMMAND + LED_OFF_COMMAND)
        assert _wait_until(lambda: bytes(tap.serial.written).endswith(LED_OFF_COMMAND))
    finally:
        threaded.stop(timeout=2.0)

    assert at_centaur == expected_at_centaur
    assert bytes(tap.serial.written) == LED_OFF_COMMAND
    assert state.stops == 0


def test_threaded_tap_ticks_the_sequencer_so_the_fallback_stop_runs():
    """With no board traffic at all, the save deadline still triggers the stop.

    Why this test exists: the deadlines are checked by the relay's read loop,
    which spins on idle reads. If only a non-empty read ticked the sequencer, a
    silent board would leave the return waiting forever.

    How a regression manifests: the stop count stays at zero.
    """
    state = _MarkerAndStops()
    sequencer, _, threaded = _native_exit_tap(state, save_start_timeout_seconds=0.0)

    threaded.start()
    try:
        sequencer.request()
        assert _wait_until(lambda: state.stops == 1)
    finally:
        threaded.stop(timeout=2.0)

    assert state.stops == 1


def _read_all(fd: int, *, min_len: int, timeout: float = 1.0) -> bytes:
    """Accumulate at least ``min_len`` bytes from ``fd`` within the timeout window."""
    os.set_blocking(fd, False)
    out = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(out) < min_len:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            chunk = b""
        if chunk:
            out.extend(chunk)
        else:
            time.sleep(0.01)
    return bytes(out)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
