# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""PTY-based serial man-in-the-middle for Centaur "translate" mode.

In translate mode the original Centaur binary opens the board serial port
directly, so UC sees nothing of the physical board. This relay transparently
inserts itself between them (the proven pattern from
``tools/dev-tools/proxies/centaur.py``): the real device is moved aside to
``/dev/ttyS0.real`` and ``/dev/ttyS0`` is replaced with a PTY that Centaur opens
none the wiser. Two pumps forward bytes verbatim in each direction; the board ->
app direction is additionally fed to the :class:`EventDecoder` so UC can observe
lift/place and key events, and a held exit button can return control to UC.

Design constraints (see the plan's risk section):
  - The forward path is a dumb, verbatim byte pump; the decoder is a passive
    observer on a copy. Framing is never allowed to gate the live board bytes, so
    a decode bug can never corrupt or stall the board link. The one exception is
    the native-exit return (``native_exit.py``), whose filters replace idle key
    replies and drop one sleep command during a return; a filter that fails is
    switched off and the bytes are forwarded as read.
  - Translate mode may hold board->app bytes until the display gateway has
    rendered one frame (or a timeout). That hold is optional, time-bounded, and
    independent of decoding: Centaur's T5D driver crashes if a battery event
    reaches ``update()`` while the framebuffer is still ``None``, and the shim
    makes the first paint slower than native serial. Direct mode does not hold.
  - Port restoration is guaranteed on stop, and a stale ``.real`` from a crashed
    prior run is healed on start; a botched restore would leave both Centaur and
    UC unable to use the board.

The pure pump functions and the port-lifecycle steps take injected dependencies
so the whole flow is unit-testable without real serial hardware or root.
"""

import logging
import os
import subprocess  # nosec B404 - fixed device-node maintenance commands only
import threading
import time
from collections.abc import Callable
from typing import Protocol

from universalchess.services.centaur_serial.command_decoder import (
    LedCommand,
    LedCommandDecoder,
)
from universalchess.services.centaur_serial.decoder import (
    EventDecoder,
    HoldToExitDetector,
    KeyEvent,
    PieceEvent,
)
from universalchess.services.centaur_serial.native_exit import NativeExitSequencer

log = logging.getLogger(__name__)

# The node the Centaur binary opens on the Zero / Zero 2W (verified by strace,
# as in tools/dev-tools/proxies/centaur.py), and the board's baud rate. Both
# are also fixed in uc-centaur-serial-admin's whitelist, which refuses any
# other node or rate, so they cannot be configured here.
TAP_DEVICE = "/dev/ttyS0"
TAP_BAUD = 1000000
# How long translate mode may hold board->Centaur bytes waiting for the first
# painted frame. Long enough for shimmed GPIO/SPI init; short enough that a
# silent gateway cannot deadlock the board link.
SERIAL_HOLD_TIMEOUT_SECONDS = 10.0
# Env flag that turns on passive logging of the LED commands Centaur issues, for
# calibrating UC's own LED intensity against the stock software. Off by default
# so normal translate-mode play is not made noisy; set to "1" to capture.
LED_LOG_ENV_VAR = "UC_LOG_CENTAUR_LED"
# Read chunk for the hardware side; large enough for a full frame, small enough
# to keep latency negligible at 1 Mbaud.
_READ_CHUNK = 4096
# Idle backoff when a non-blocking read yields nothing, to avoid a busy spin
# (matches the dev-tool proxy's 1ms pacing).
_IDLE_SLEEP_SECONDS = 0.001


class SerialLike(Protocol):
    """Minimal serial interface the relay needs (satisfied by pyserial.Serial)."""

    def read(self, size: int) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def flush(self) -> None: ...
    def close(self) -> None: ...


EventCallback = Callable[["PieceEvent | KeyEvent"], None]
LedCallback = Callable[["LedCommand"], None]
ByteFilter = Callable[[bytes], bytes]


class _ForwardFilter:
    """Apply an optional byte filter to the forward path, never letting it break the link.

    A filter that raises is logged once with its traceback and switched off;
    that chunk and every later one are forwarded as read. Its state after a
    defect is unknown, and the board link matters more than the rewrite.
    """

    def __init__(self, filter_fn: ByteFilter | None) -> None:
        self._filter_fn = filter_fn

    def __call__(self, data: bytes) -> bytes:
        if self._filter_fn is None:
            return data
        try:
            return self._filter_fn(data)
        except Exception:
            # Boundary: the chunk must still reach its destination unchanged.
            log.exception("[SerialTap] Forward filter failed; forwarding unfiltered")
            self._filter_fn = None
            return data


def pump_commands(
    read_fn: Callable[[], bytes],
    write_fn: Callable[[bytes], None],
    should_stop: Callable[[], bool],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    led_decoder: LedCommandDecoder | None = None,
    on_led: LedCallback | None = None,
    release_event: threading.Event | None = None,
    filter_fn: ByteFilter | None = None,
) -> None:
    """Forward the app -> board direction verbatim until stopped.

    This carries Centaur's commands (polls, LED/sound, discovery) to the real
    board. The forward path is a pure byte relay: bytes are written to the board
    first and unchanged. When ``led_decoder`` and ``on_led`` are supplied, a copy
    of each chunk is additionally fed to the decoder and each decoded LED command
    is passed to ``on_led`` -- a passive observer that never gates the forward
    path, so Centaur's board link is never stalled by it. A decoder defect is
    logged once with its traceback and ends LED observation for the session:
    the decoder's state after it is unknown, and feeding it each later chunk
    would log the same failure at Centaur's poll rate.
    ``read_fn`` may return empty bytes when nothing is available (the PTY master
    is non-blocking); a short sleep then avoids a busy loop. IO errors (fd closed
    during teardown) end the pump.

    ``release_event`` is the translate-mode first-frame gate shared with
    :func:`pump_events`. This pump sets it as soon as Centaur transmits, so a
    reply to Centaur's own request is never held (see the note at the write).

    ``filter_fn`` rewrites each chunk before it is written (the native-exit
    sleep drop). The LED decoder still sees the chunk as Centaur sent it.
    """
    forward = _ForwardFilter(filter_fn)
    while not should_stop():
        try:
            data = read_fn()
        except BlockingIOError:
            sleep_fn(_IDLE_SLEEP_SECONDS)
            continue
        except OSError:
            break
        if data:
            try:
                write_fn(forward(data))
            except OSError:
                break
            # Centaur has asked the board something, so a reply is now owed and
            # must not sit in the first-frame hold: that hold exists for board
            # chatter arriving before Centaur is listening, not for answers to
            # Centaur's own requests. Releasing here breaks the deadlock where
            # Centaur cannot paint until its startup handshake completes and the
            # handshake cannot complete because its reply is being held.
            if release_event is not None:
                release_event.set()
            if (
                led_decoder is not None
                and on_led is not None
                and not _observe_led_commands(led_decoder, on_led, data)
            ):
                led_decoder = None
        else:
            sleep_fn(_IDLE_SLEEP_SECONDS)


def _observe_led_commands(decoder: LedCommandDecoder, on_led: LedCallback, data: bytes) -> bool:
    """Pass each LED command decoded from ``data`` to ``on_led``.

    Returns False when the decoder failed, so the caller stops feeding it.
    """
    try:
        commands = decoder.feed(data)
    except Exception:
        # Boundary: a decoder defect must not stop the live board link, which
        # has already forwarded this chunk.
        log.exception("[SerialTap] LED decoding failed; LED observation stopped")
        return False
    for command in commands:
        _safe_call(on_led, command)
    return True


def _wait_for_release(
    release_event: threading.Event,
    timeout_seconds: float,
    should_stop: Callable[[], bool],
    clock_fn: Callable[[], float],
) -> None:
    """Block until ``release_event`` is set, ``should_stop``, or ``timeout_seconds``.

    Wait is sliced so a stop during the hold still unwinds the pump instead of
    sitting until the full timeout. ``timeout_seconds <= 0`` returns immediately.
    """
    deadline = clock_fn() + max(0.0, timeout_seconds)
    while not release_event.is_set() and not should_stop():
        remaining = deadline - clock_fn()
        if remaining <= 0:
            return
        release_event.wait(timeout=min(0.1, remaining))


def pump_events(
    read_fn: Callable[[], bytes],
    write_fn: Callable[[bytes], None],
    should_stop: Callable[[], bool],
    *,
    decoder: EventDecoder,
    detector: HoldToExitDetector | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    on_event: EventCallback | None = None,
    on_exit: Callable[[], None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    release_event: threading.Event | None = None,
    release_timeout_seconds: float = SERIAL_HOLD_TIMEOUT_SECONDS,
    filter_fn: ByteFilter | None = None,
    tick_fn: Callable[[], None] | None = None,
) -> None:
    """Forward the board -> app direction verbatim, decoding events on the side.

    Every byte is forwarded to Centaur unchanged (the board link is never gated
    on decoding). A copy is fed to ``decoder``; each decoded event is passed to
    ``on_event`` (for web feedback) and to ``detector`` (for the exit gesture).
    ``on_exit`` is invoked at most once, when the exit button has been held past
    its threshold -- checked every iteration (even on an idle read) so a hold
    with no further traffic still triggers.

    When ``release_event`` is supplied, the first board chunk is held until that
    event is set or ``release_timeout_seconds`` elapses. Later chunks pass
    immediately. The hold is the translate-mode first-frame gate, not a decode
    gate: a decode bug still cannot stall the link.

    The event is set by the first painted frame *or* by :func:`pump_commands` the
    moment Centaur transmits. Holding replies to Centaur's own requests deadlocks
    it: on an emulated host its startup handshake is the first board traffic, so
    the reply was held for the full timeout, the handshake failed, and Centaur
    powered off without ever painting -- the paint the hold was waiting for.

    ``filter_fn`` rewrites each chunk before it is written (the native-exit
    PLAY injection). Events are decoded from the chunk as the board sent it,
    so an injected key is never reported as a physical one. ``tick_fn`` runs on
    every iteration, idle or not, so a deadline passes even when the board is
    silent.
    """
    forward = _ForwardFilter(filter_fn)
    released = release_event is None
    while not should_stop():
        try:
            data = read_fn()
        except OSError:
            break
        if data:
            if not released:
                _wait_for_release(release_event, release_timeout_seconds, should_stop, clock_fn)
                released = True
            try:
                write_fn(forward(data))
            except OSError:
                break
            now = clock_fn()
            for event in decoder.feed(data):
                if on_event is not None:
                    _safe_call(on_event, event)
                if detector is not None:
                    detector.observe(event, now)
        else:
            sleep_fn(_IDLE_SLEEP_SECONDS)
        if detector is not None and detector.expired(clock_fn()):
            if on_exit is not None:
                _safe_call(on_exit)
        if tick_fn is not None:
            _safe_call(tick_fn)


def _log_led_command(command: LedCommand) -> None:
    """Log one decoded Centaur LED command at INFO (env-gated diagnostic).

    Emits the raw protocol bytes (intensity/speed/repeat and the lit squares) so
    the stock software's values can be read straight from the service log.
    """
    if command.off:
        log.info("[CentaurLED] off")
    else:
        log.info(
            "[CentaurLED] intensity=%s speed=%s repeat=%s squares=%s",
            command.intensity,
            command.speed,
            command.repeat,
            command.squares,
        )


def _safe_call(fn: Callable, *args) -> None:
    """Invoke a relay callback, logging and swallowing any error.

    Callbacks (web publish, centaur kill) must never take down a relay thread and
    with it the live board link; a failure is logged and the pump continues.
    """
    try:
        fn(*args)
    except Exception:
        # Boundary: an application callback must not end the relay thread.
        log.exception("[SerialTap] Relay callback %s failed", getattr(fn, "__name__", fn))


def _each_safely(*callbacks: EventCallback | None) -> EventCallback:
    """One event callback that runs each given one, so a failure skips no other."""
    present = [callback for callback in callbacks if callback is not None]

    def _dispatch(event: "PieceEvent | KeyEvent") -> None:
        for callback in present:
            _safe_call(callback, event)

    return _dispatch


def _default_run_cmd(cmd: list[str]) -> None:
    """Run a privileged device-node step through the pinned serial-admin helper.

    The port swap needs root (stty/mv/ln on /dev). Call sites pass the bare
    tool argv (no ``sudo``); this runner prefixes the granted helper so a stock
    board without blanket NOPASSWD can still perform the tap. ``check=True`` so
    a missing grant or refused operation surfaces immediately rather than
    leaving ``/dev/ttyS0.real`` absent. Injected so tests assert the sequence
    without touching /dev.
    """
    from universalchess.paths import CENTAUR_SERIAL_ADMIN

    subprocess.run(  # noqa: S603  # nosec B603 B607
        ["sudo", "-n", CENTAUR_SERIAL_ADMIN, *cmd],  # noqa: S607
        check=True,
    )


def _default_configure_pty(master_fd: int, slave_fd: int) -> None:
    """Make the PTY a transparent binary pipe.

    A PTY defaults to cooked mode, whose line discipline mangles binary bytes
    (OPOST/ONLCR rewrites 0x0A, ICRNL rewrites 0x0D, etc.). The board protocol is
    raw binary, so both endpoints must be raw or forwarded frames get corrupted.
    The master is also made non-blocking so its read never blocks the pump.
    """
    import tty

    tty.setraw(master_fd)
    tty.setraw(slave_fd)
    os.set_blocking(master_fd, False)


def _default_serial_open(device: str, baud: int) -> SerialLike:
    """Open the real serial device (lazy import so the module loads without pyserial)."""
    import serial  # pyserial

    return serial.Serial(device, baudrate=baud, timeout=0.2)


def heal_swapped_serial_node(
    device: str,
    *,
    exists_fn: Callable[[str], bool] = os.path.exists,
    run_cmd: Callable[[list[str]], None] = _default_run_cmd,
) -> bool:
    """Move a real serial node back if the tap left it swapped aside.

    The tap parks the real device at ``{device}.real`` while a PTY stands in at
    ``device``. :meth:`SerialTap.restore` normally undoes that, but it can only
    run if the launching process survives to call it -- if the Universal Chess
    service is killed mid-teardown, ``device`` is left missing (its symlink
    removed) while ``{device}.real`` still holds the hardware. The next process
    to open the board (UC's controller at startup) then finds no port and retries
    the open indefinitely, which looks like a hang on return from Centaur.

    This heal detects exactly that state -- ``device`` absent while
    ``{device}.real`` present -- and moves the real node back before the open. It
    is a no-op in the normal case (``device`` present), so it is safe to call
    unconditionally at startup. A refused or failed move raises from
    ``run_cmd`` (the default runner checks the helper's exit status). Returns
    True iff a move was issued.

    Complements (does not replace) :meth:`SerialTap.restore`, which self-heals
    only when it actually gets to run.
    """
    real = f"{device}.real"
    if not exists_fn(device) and exists_fn(real):
        log.warning(
            "[SerialTap] %s missing but %s present; restoring swapped serial node",
            device,
            real,
        )
        run_cmd(["mv", real, device])
        return True
    return False


class SerialTap:
    """Owns the /dev/ttyS0 <-> PTY swap and the real-device handle.

    Responsible only for the port lifecycle (setup/restore) and opening the real
    device; the byte pumping lives in the module-level pump functions and the
    threading in :class:`ThreadedSerialTap`. All OS/privileged operations are
    injected so the swap sequence and the guaranteed restore are unit-testable
    without root or hardware.
    """

    def __init__(
        self,
        *,
        run_cmd: Callable[[list[str]], None] = _default_run_cmd,
        openpty_fn: Callable[[], tuple[int, int]] = os.openpty,
        ttyname_fn: Callable[[int], str] = os.ttyname,
        configure_pty_fn: Callable[[int, int], None] = _default_configure_pty,
        serial_open_fn: Callable[[str, int], SerialLike] = _default_serial_open,
        exists_fn: Callable[[str], bool] = os.path.exists,
        islink_fn: Callable[[str], bool] = os.path.islink,
    ) -> None:
        self._device = TAP_DEVICE
        self._real = f"{TAP_DEVICE}.real"
        self._baud = TAP_BAUD
        self._run_cmd = run_cmd
        self._openpty_fn = openpty_fn
        self._ttyname_fn = ttyname_fn
        self._configure_pty_fn = configure_pty_fn
        self._serial_open_fn = serial_open_fn
        self._exists_fn = exists_fn
        self._islink_fn = islink_fn

        self._master_fd: int | None = None
        self._slave_fd: int | None = None
        self._serial: SerialLike | None = None

    @property
    def master_fd(self) -> int | None:
        return self._master_fd

    @property
    def serial(self) -> SerialLike | None:
        return self._serial

    def setup(self) -> None:
        """Swap the port for a PTY and open the real device.

        Sequence (from the reference proxy): stop the login getty, free the port,
        move the real node aside to ``.real`` (only if not already moved -- so a
        stale ``.real`` from a crashed run is reused rather than clobbering the
        real device with a symlink), set the baud, create the PTY, point
        ``/dev/ttyS0`` at it, and open the real device.

        No mode is changed. The service user opens the UART as it does outside
        translate mode, and Centaur runs as that user, which owns the PTY. A
        ``chmod 666`` would outlive the tap: ``mv`` keeps the mode, so the
        restored ``/dev/ttyS0`` stayed world-writable until reboot.
        """
        basename = os.path.basename(self._device)
        self._run_cmd(["systemctl", "stop", f"serial-getty@{basename}.service"])
        self._run_cmd(["fuser", "-k", self._device])
        self._run_cmd(["fuser", "-k", self._real])

        # Move the real node aside only if it has not already been moved. If
        # ``.real`` already exists, a prior run crashed before restoring; reuse it
        # (self-heal) instead of moving the now-symlinked /dev/ttyS0 over it.
        if not self._exists_fn(self._real):
            self._run_cmd(["mv", self._device, self._real])

        self._run_cmd(["stty", "-F", self._real, str(self._baud)])

        master_fd, slave_fd = self._openpty_fn()
        self._master_fd, self._slave_fd = master_fd, slave_fd
        self._configure_pty_fn(master_fd, slave_fd)
        slave_name = self._ttyname_fn(slave_fd)

        self._run_cmd(["ln", "-sf", slave_name, self._device])

        self._serial = self._serial_open_fn(self._real, self._baud)

    def restore(self) -> None:
        """Tear down the PTY and put ``/dev/ttyS0`` back, best-effort but complete.

        Each step is attempted independently so one failure does not abort the
        rest -- leaving the real device stranded behind a symlink would break both
        Centaur and UC until the next boot. Safe to call more than once.
        """
        if self._serial is not None:
            try:
                self._serial.close()
            except OSError as exc:
                # pyserial's SerialException is an OSError; a handle teardown
                # already closed is routine.
                log.debug("[SerialTap] serial close during restore failed: %s", exc)
            except Exception:
                # Boundary: a secondary step before the node move-back, which
                # must still run or the board is stranded until reboot.
                log.exception("[SerialTap] Closing the serial handle failed")
            self._serial = None

        for fd_attr in ("_master_fd", "_slave_fd"):
            fd = getattr(self, fd_attr)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError as exc:
                    # Expected when the fd is already closed (e.g. a relay thread
                    # closed it) or was never a real fd; log at debug and continue
                    # so the rest of the restore still runs.
                    log.debug("[SerialTap] fd close during restore failed: %s", exc)
                setattr(self, fd_attr, None)

        # Restore the device nodes ONLY when the real device is actually parked
        # at ``.real`` -- that presence is the marker that we are in the swapped
        # state. If ``.real`` is absent (never swapped, or a prior restore already
        # completed) do nothing: in that state ``self._device`` is the real device
        # itself (a udev symlink to the UART), and removing it would strand the
        # board until reboot. Gating on ``.real`` this way makes restore
        # idempotent (safe to call more than once -- the second call is a no-op
        # instead of deleting the just-restored node) and lets it self-heal a
        # half-torn-down state: if the symlink was already removed (device
        # missing) but ``.real`` remains, the move-back still runs. The rm is
        # attempted before the mv but guarded independently so its failure does
        # not skip the (more important) move-back.
        if self._exists_fn(self._real):
            if self._islink_fn(self._device):
                self._run_node_cmd(["rm", "-f", self._device])
            self._run_node_cmd(["mv", self._real, self._device])

    def _run_node_cmd(self, cmd: list[str]) -> None:
        """Run a device-node command during restore, logging any failure.

        Restore must be best-effort but complete: one failed step must not abort
        the others, so a step the helper refuses (``CalledProcessError``) or
        cannot start (``OSError``) is logged and the next step runs. Anything
        else is a defect and propagates.
        """
        try:
            self._run_cmd(cmd)
        except (OSError, subprocess.SubprocessError):
            log.exception("[SerialTap] Restore step %s failed", cmd)


class ThreadedSerialTap:
    """Run a :class:`SerialTap`'s two pumps on background threads.

    Mirrors :class:`ThreadedGatewayServer`: the live UC process launches and
    blocks on Centaur, so the relay must pump on side threads. ``start`` performs
    the port swap and spawns the pumps; ``stop`` signals them, joins, and restores
    the port. Threads are daemons so a stuck pump can never make the process
    unkillable.

    Args:
        tap: The port-lifecycle owner.
        on_event: Optional per-event callback (e.g. web piece-in-hand feedback).
        stop_centaur_fn: Called when the exit button is held; returns control to
            UC by terminating Centaur (which unblocks the launcher and triggers
            teardown). None disables the exit gesture unless ``native_exit`` is
            given.
        native_exit: Returns through Centaur's own save-and-shutdown instead.
            The held exit button goes to it rather than to ``stop_centaur_fn``;
            it sees every physical event, filters both directions, and is
            ticked on every relay loop.
        exit_button / hold_seconds: Configure the exit gesture (default: hold BACK
            for 1s).
        release_event / release_timeout_seconds: Optional first-frame hold for
            translate mode (see :func:`pump_events`). None means no hold.

    """

    def __init__(
        self,
        tap: SerialTap,
        *,
        on_event: EventCallback | None = None,
        on_led: LedCallback | None = None,
        stop_centaur_fn: Callable[[], None] | None = None,
        native_exit: NativeExitSequencer | None = None,
        exit_button: str = "BACK",
        hold_seconds: float = 1.0,
        clock_fn: Callable[[], float] = time.monotonic,
        release_event: threading.Event | None = None,
        release_timeout_seconds: float = SERIAL_HOLD_TIMEOUT_SECONDS,
    ) -> None:
        self._tap = tap
        self._on_event = on_event
        self._on_led = on_led
        self._stop_centaur_fn = stop_centaur_fn
        self._native_exit = native_exit
        self._exit_button = exit_button
        self._hold_seconds = hold_seconds
        self._clock_fn = clock_fn
        self._release_event = release_event
        self._release_timeout_seconds = release_timeout_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Swap the port and start the two relay pumps (no-op if already running)."""
        if self._threads:
            return
        self._stop.clear()
        try:
            self._start_locked()
        except BaseException:
            # Any failure during the swap/spawn must restore the port; a
            # half-swapped node would leave both Centaur and UC unable to use the
            # board. restore() is idempotent, so a partial setup is safe to undo.
            self._tap.restore()
            raise

    def _start_locked(self) -> None:
        self._tap.setup()

        master_fd = self._tap.master_fd
        serial = self._tap.serial
        if master_fd is None or serial is None:
            raise RuntimeError("SerialTap.setup did not open the port")

        decoder = EventDecoder()
        native_exit = self._native_exit
        on_exit = (
            native_exit.back_hold_detected if native_exit is not None else self._stop_centaur_fn
        )
        detector = (
            HoldToExitDetector(button=self._exit_button, hold_seconds=self._hold_seconds)
            if on_exit is not None
            else None
        )
        on_event = self._on_event
        if native_exit is not None:
            on_event = _each_safely(native_exit.observe, self._on_event)

        def read_master() -> bytes:
            return os.read(master_fd, _READ_CHUNK)

        def write_master(data: bytes) -> None:
            os.write(master_fd, data)

        def read_real() -> bytes:
            return serial.read(_READ_CHUNK)

        def write_real(data: bytes) -> None:
            serial.write(data)
            serial.flush()

        # Effective LED observer: an explicit on_led callback if provided, else an
        # env-gated INFO logger so the LED bytes Centaur sends can be captured
        # without wiring code (see LED_LOG_ENV_VAR).
        on_led = self._on_led
        if on_led is None and os.environ.get(LED_LOG_ENV_VAR) == "1":
            on_led = _log_led_command
        led_decoder = LedCommandDecoder() if on_led is not None else None
        commands = threading.Thread(
            target=pump_commands,
            args=(read_master, write_real, self._stop.is_set),
            kwargs={
                "led_decoder": led_decoder,
                "on_led": on_led,
                "release_event": self._release_event,
                "filter_fn": native_exit.filter_centaur_to_board if native_exit else None,
            },
            name="centaur-serial-commands",
            daemon=True,
        )
        events = threading.Thread(
            target=pump_events,
            args=(read_real, write_master, self._stop.is_set),
            kwargs={
                "decoder": decoder,
                "detector": detector,
                "clock_fn": self._clock_fn,
                "on_event": on_event,
                "on_exit": on_exit,
                "release_event": self._release_event,
                "release_timeout_seconds": self._release_timeout_seconds,
                "filter_fn": native_exit.filter_board_to_centaur if native_exit else None,
                "tick_fn": native_exit.tick if native_exit else None,
            },
            name="centaur-serial-events",
            daemon=True,
        )
        self._threads = [commands, events]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the pumps to stop, join them, and restore the port."""
        self._stop.set()
        threads, self._threads = self._threads, []
        for thread in threads:
            thread.join(timeout=timeout)
        self._tap.restore()
