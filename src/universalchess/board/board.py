# DGT Centaur board control functions
#
# This file is part of the DGTCentaur Mods open source software
# ( https://github.com/EdNekebno/DGTCentaur )
#
# DGTCentaur Mods is free software: you can redistribute
# it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either
# version 3 of the License, or (at your option) any later version.
#
# DGTCentaur Mods is distributed in the hope that it will
# be useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this file.  If not, see
#
# https://github.com/EdNekebno/DGTCentaur/blob/master/LICENSE.md
#
# This and any other notices must remain intact and unaltered in any
# distribution, modification, variant, or derivative of this software.

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from concurrent.futures import Future

    from universalchess.epaper import Manager, SplashScreen
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Optional, TypeVar

from universalchess.board.logging import log, logging
from universalchess.board.physical_orientation import NearEnd, orient_occupancy, orient_square
from universalchess.board.settings import Settings
from universalchess.board.sync_centaur import (
    DISCOVERY_RETRY_SECONDS,
    INJECTABLE_KEY_NAMES,
    RELEASE_ALREADY_CONSUMED,
    WAIT_ABORTED,
    Key,
    SyncCentaur,
    command,
    derived_long_press_key,
    dispatchable_after_poll,
    is_key_down_event,
    wait_for_matching_release,
)
from universalchess.i18n import t

# Inactivity timeout configuration
INACTIVITY_TIMEOUT_DEFAULT = 900  # Default: 15 minutes of inactivity before shutdown
INACTIVITY_WARNING_SECONDS = 120  # Show countdown 2 minutes before shutdown
# While the charger is connected the board uses a fixed 24-hour timeout instead
# of the battery setting: mains power removes the battery-saving motive, but a
# plugged-in board should still power off eventually rather than run for days.
CHARGER_CONNECTED_TIMEOUT = 86400  # 24 hours
# Effectively-infinite deadline used when the battery timeout is disabled (0).
# Far enough out that the events loop never elapses it in a single session.
DISABLED_TIMEOUT_SENTINEL = 100000000
# How long to wait for the inactivity splash's first frame, and for the panel
# to repaint once it is taken down.
INACTIVITY_SPLASH_SHOW_WAIT_SECONDS = 2.0
INACTIVITY_SPLASH_REMOVE_WAIT_SECONDS = 5.0

T = TypeVar("T")

# Thread-safe flag set by the web process (via IPC) to signal user activity.
# The events thread checks and clears this each iteration to reset the
# inactivity deadline, preventing shutdown while the web UI is in use.
_web_activity_event = threading.Event()


def get_inactivity_timeout() -> int:
    """Get the inactivity timeout from settings.

    Returns:
        Timeout in seconds (default 900 = 15 minutes, 0 = disabled)

    """
    timeout_str = Settings.read("system", "inactivity_timeout", str(INACTIVITY_TIMEOUT_DEFAULT))
    try:
        return int(timeout_str)
    except ValueError:
        return INACTIVITY_TIMEOUT_DEFAULT


def set_inactivity_timeout(seconds: int) -> None:
    """Set the inactivity timeout in settings.

    Args:
        seconds: Timeout in seconds (0 = disabled/infinite)

    """
    Settings.write("system", "inactivity_timeout", str(seconds))


def effective_inactivity_timeout(power_source: int, configured_timeout: int) -> tuple[int, bool]:
    """Resolve the auto power-off timeout for the current power source.

    Single source of truth for the events loop's power-off deadline. Keeping the
    decision here (pure, no I/O) lets the loop set the deadline once per
    power-source transition and simply count it down, instead of the previous
    behavior that re-applied an effectively-infinite deadline every iteration
    while charging (which meant a charging board never powered off).

    Args:
        power_source: ``POWER_UNKNOWN``, ``POWER_BATTERY`` or ``POWER_CHARGER``
            from :class:`SystemState`.
        configured_timeout: The battery ``system.inactivity_timeout`` in seconds
            (0 = disabled/infinite).

    Returns:
        ``(timeout_seconds, is_disabled)``. While charging, the fixed 24-hour
        ``CHARGER_CONNECTED_TIMEOUT`` applies and is never disabled, independent
        of the battery setting -- the charger cap is a safety limit for a
        plugged-in board, not the battery opt-out. On battery a 0 setting yields
        ``(DISABLED_TIMEOUT_SENTINEL, True)`` so the countdown UI is suppressed
        and no auto power-off occurs.

        An unknown source powers off at all, whatever the battery setting says.
        The idle power-off exists only to save a battery, and a board that has
        never reported one may not have one: a mains-fed Pi with no baseboard
        attached used to take the battery branch and power itself off after
        fifteen idle minutes, killing any engine install that was running.

    """
    if power_source == POWER_CHARGER:
        return (CHARGER_CONNECTED_TIMEOUT, False)
    if power_source == POWER_UNKNOWN:
        return (DISABLED_TIMEOUT_SENTINEL, True)
    if configured_timeout == 0:
        return (DISABLED_TIMEOUT_SENTINEL, True)
    return (configured_timeout, False)


def signal_web_activity() -> None:
    """Signal that user-initiated activity occurred in the web UI.

    Sets a thread-safe flag that the events thread checks each iteration.
    When the flag is set, the inactivity deadline is reset just as it would
    be for a physical key press or piece movement on the board.
    """
    _web_activity_event.set()


from universalchess.state import get_system as _get_system_state
from universalchess.state.system import POWER_CHARGER, POWER_UNKNOWN
from universalchess.utils.holders import Cell, Lazy

# Global display manager, installed by app.bootstrap. On a board whose panel
# did not initialize it is that Manager (``initialized`` False), which paints
# nothing. None only where bootstrap has not run (tests, tooling).
display_manager: Optional["Manager"] = None

_near_end = NearEnd()


def set_white_near(*, white_near: bool) -> None:
    """Set which colour stands at the near end for every sensor read and LED."""
    _near_end.white_near = bool(white_near)
    log.info("[board] %s at the near end", "White" if _near_end.white_near else "Black")


def is_white_near() -> bool:
    """Whether White's pieces stand at the near (e-paper) end."""
    return _near_end.white_near


# Sound command constants
SOUND_GENERAL = command.SOUND_GENERAL
SOUND_FACTORY = command.SOUND_FACTORY
SOUND_POWER_OFF = command.SOUND_POWER_OFF
SOUND_POWER_ON = command.SOUND_POWER_ON
SOUND_WRONG = command.SOUND_WRONG
SOUND_WRONG_MOVE = command.SOUND_WRONG_MOVE

command_name = command

# Get the config
dev = Settings.read("system", "developer", "False")

# Board initialization with retry logic
# If the board fails to initialize, we retry up to MAX_INIT_RETRIES times
MAX_INIT_RETRIES = 3
INIT_TIMEOUT_SECONDS = 10  # Shorter timeout per attempt for faster retry

# Set by init_board in the main service and by sleep_controller in the shutdown
# hook; None until then.
_controller: Cell[SyncCentaur | None] = Cell(None)


def get_controller() -> SyncCentaur | None:
    """Return this process's board controller, or None before one is created."""
    return _controller.get()


def set_controller(controller: SyncCentaur | None) -> None:
    """Install ``controller`` as the one every function in this module talks to."""
    _controller.set(controller)


# Shutdown-time sleep. Two processes can sleep the controller: the main service
# during its own cleanup, and the universal-chess-stop-controller hook, which
# runs in a process that never called init_board. The hook therefore needs a
# controller of its own, bounded so it cannot stall shutdown -- its unit has no
# start timeout. A present, awake board answers discovery in well under this.
SHUTDOWN_INIT_TIMEOUT_SECONDS = 5
# Written once the controller has acknowledged sleep, so the second sleeper skips
# a board that is already asleep instead of waiting out discovery against it.
# /run/universalchess is created per boot by tmpfiles.d and emptied on every
# boot, so a stale stamp can never silently disable the shutdown hook.
CONTROLLER_SLEPT_STAMP = Path("/run/universalchess/controller-slept")

# Import init callback module for status updates during initialization
from universalchess.board import init_callback


def _create_controller():
    """Create a new SyncCentaur controller instance."""
    return SyncCentaur(developer_mode=False)


def init_board():
    """Initialize the board controller with retry logic.

    Called explicitly during startup (from main.py). After this returns,
    the controller returned by :func:`get_controller` is set and is used by
    every function in this module.

    If the board fails to initialize within the timeout, the controller is
    cleaned up and a new one is created. This handles cases where the board
    communication hangs during discovery: recreating the controller reopens the
    serial port, which a bare re-probe cannot do.

    Exhausting the attempts is not the end of discovery. The returned controller
    keeps re-probing in the background (SyncCentaur._discovery_retry_worker), so
    a board that was asleep at startup and is later woken with its power button
    is picked up without restarting the service. Startup is bounded here so the
    splash advances to the menu instead of blocking on an absent board.

    Returns:
        SyncCentaur: The initialized controller

    """
    controller = _controller.get()
    for attempt in range(1, MAX_INIT_RETRIES + 1):
        log.info(f"[board] Initializing board controller (attempt {attempt}/{MAX_INIT_RETRIES})...")

        # Update status callback if provided
        if attempt == 1:
            init_callback.notify("Board init...")
        else:
            init_callback.notify(f"Board retry {attempt}...")

        # Create new controller if needed
        if controller is None:
            controller = _create_controller()
            set_controller(controller)

        # Wait for board to become ready with timeout
        ready = controller.wait_ready(timeout=INIT_TIMEOUT_SECONDS)

        if ready:
            log.info(f"[board] Board initialized successfully on attempt {attempt}")
            return controller

        # Initialization failed - cleanup and retry
        log.warning(
            f"[board] Board initialization timed out on attempt {attempt}/{MAX_INIT_RETRIES}"
        )

        if attempt < MAX_INIT_RETRIES:
            log.info("[board] Cleaning up and retrying...")
            controller.cleanup(leds_off=False)
            controller = None
            set_controller(None)
            time.sleep(0.5)  # Brief pause before retry

    # Startup attempts exhausted. The controller is deliberately left alive and
    # uncleaned so its discovery retry worker keeps probing; the board is picked
    # up whenever it answers.
    log.warning(f"[board] Board did not answer discovery in {MAX_INIT_RETRIES} startup attempts")
    log.info(
        "[board] Continuing without the board; discovery keeps re-probing every "
        f"{DISCOVERY_RETRY_SECONDS}s and will pick it up when it wakes"
    )
    return controller


# But the address might not be that :( Here we send an initial 0x4d to ask the board to provide its address


def read_board_meta() -> dict[str, str] | None:
    """Ask the controller for its DGT_SEND_TRADEMARK reply and parse it into properties.

    The first two reply lines are the trademark, stored under ``tm``; later
    lines hold comma-separated ``key: value`` pairs, and a part with no colon
    is a key with an empty value.

    Returns:
        The properties, or None when the controller is not ready or its reply
        is missing or shorter than the trademark.

    """
    controller = _controller.get()
    if controller is None or not controller.ready:
        log.warning("[board.read_board_meta] Controller not ready, skipping metadata extraction")
        return None

    _board_meta = controller.request_response(command.DGT_SEND_TRADEMARK)

    if _board_meta is None:
        log.warning("[board.read_board_meta] Failed to get board metadata")
        return None

    log.info(f"[board.read_board_meta] Board metadata: {' '.join(f'{b:02x}' for b in _board_meta)}")

    meta_text = _board_meta.decode("utf-8", errors="ignore")
    log.info(f"[board.read_board_meta] Board metadata: {meta_text}")
    # Split into lines
    lines = [line.strip() for line in meta_text.strip().split("\n") if line.strip()]

    # First two lines are trademark (tm)
    if len(lines) < 2:
        log.warning("[board.read_board_meta] Board metadata has fewer than 2 lines")
        return None

    properties = {"tm": "\n".join(lines[:2])}

    # Parse remaining lines as colon-separated key:value pairs
    # Lines can contain multiple key:value pairs separated by commas
    for line in lines[2:]:
        # Split by comma first to handle multiple key:value pairs per line
        parts = [part.strip() for part in line.split(",")]
        for part in parts:
            if ":" in part:
                key, value = part.split(":", 1)  # Split on first colon only
                properties[key.strip()] = value.strip()
            else:
                # Part without colon - store as key with empty value
                properties[part] = ""

    log.debug(f"[board.read_board_meta] Extracted {len(properties)} properties")
    return properties


# A failed read leaves the holder empty, so the next property request asks again.
_board_meta: Lazy[dict[str, str] | None] = Lazy(read_board_meta)


def cleanup(leds_off: bool = True):
    # Releases the board controller (serial port + listener thread). The e-paper
    # subsystem is intentionally NOT released here: callers that need the panel
    # released (e.g. the Original Centaur handoff) call
    # display_manager.release_hardware() explicitly, while normal shutdown leaves
    # the panel settled by the scheduler's idle-sleep.
    _controller.get().cleanup(leds_off=leds_off)


def wait_for_key_up(timeout=None, accept=None):
    """Wait for a key up event from the board"""
    return _controller.get().wait_for_key_up(timeout=timeout, accept=accept)


# Physical buttons the web remote (interactive board control) may press. These
# are the six labelled keys on the board's control panel. LONG_PLAY and
# LONG_TICK are deliberately excluded from the set: they are derived hold
# gestures, not real button codes. A PLAY long-press (which powers the board
# off) and a TICK long-press (move-list overlay) are still reachable, but only
# via long_press=True so they stay a deliberate hold, never a single tap.
INJECTABLE_KEYS = INJECTABLE_KEY_NAMES


def inject_key(key_name: str, long_press: bool = False):
    """Deliver a synthetic button gesture to the board's event consumer.

    Enqueues the gesture on the controller so board.eventsThread dispatches it
    exactly like a physical press. This backs the interactive board-control
    remote, which mirrors the board's six physical buttons from the browser.

    Args:
        key_name: One of INJECTABLE_KEYS (case-insensitive).
        long_press: When True, hold the key past the events thread's long-press
            threshold (e.g. PLAY long-press starts the shutdown countdown;
            TICK long-press emits LONG_TICK).

    Raises:
        ValueError: If key_name is not an injectable button (unknown or a
            derived gesture such as LONG_PLAY / LONG_TICK), so callers can
            reject bad input instead of silently pressing the wrong key.
        RuntimeError: If the board controller is not initialized yet.

    """
    name = (key_name or "").strip().upper()
    if name not in INJECTABLE_KEYS:
        raise ValueError(f"Unknown or non-injectable key: {key_name!r}")
    controller = _controller.get()
    if controller is None:
        raise RuntimeError("Board controller not initialized")
    controller.inject_key(name, long_press=long_press)


#
# Board control - functions related to making the board do something
#


def beep(beeptype, event_type: str | None = None):
    """Play a beep sound if sound settings allow it.

    Checks both the master sound enable and the specific event type setting.

    Args:
        beeptype: Sound type constant (e.g., SOUND_GENERAL, SOUND_WRONG)
        event_type: Optional event category for granular control:
                   'key_press' - button press feedback
                   'error' - error/invalid move sounds
                   'game_event' - check, checkmate, game end sounds
                   'piece_event' - piece lift/place sounds
                   If not provided, only the master enable is checked.

    """
    from universalchess.epaper.sound_settings import is_sound_enabled, should_beep_for

    if event_type:
        # Check both master enable and specific event setting
        should_play = should_beep_for(event_type)
        if not should_play:
            log.info(f"Beep BLOCKED for event_type={event_type}")
            return
        log.debug(f"Beep ALLOWED for event_type={event_type}")
    else:
        # No event type specified - just check master enable
        master_on = is_sound_enabled()
        if not master_on:
            log.info("Beep BLOCKED (master disabled, no event_type)")
            return
        log.debug("Beep ALLOWED (master enabled, no event_type)")

    # Ask the centaur to make a beep sound
    log.debug(f"Beep: sending to controller, type={beeptype}")
    _controller.get().beep(beeptype)


def ledsOff():
    # Switch the LEDs off on the centaur
    _controller.get().ledsOff()


def _square_to_led(square: int) -> int:
    """Map chess ``square`` to the controller's LED number for where its piece stands."""
    return rotateField(orient_square(square, white_near=_near_end.white_near))


def ledArray(inarray, speed=3, intensity=5, repeat=1):
    # Lights all the leds in the given inarray with the given speed and intensity
    inarray = list[int](inarray.copy())
    inarray.reverse()
    for i in range(len(inarray)):
        inarray[i] = _square_to_led(inarray[i])
    _controller.get().ledArray(inarray, speed, intensity, repeat)


def ledFromTo(lfrom, lto, intensity=5, speed=3, repeat=1):
    """Light up a from and to LED for move indication.

    Note the call to this function is 0 for a1 and runs to 63 for h8
    but the electronics runs 0x00 from a8 right and down to 0x3F for h1.

    Args:
        lfrom: Source square (0-63, chess library format)
        lto: Target square (0-63, chess library format)
        intensity: LED brightness (1-5)
        speed: Flash speed (1-5)
        repeat: Number of repetitions (0=continuous)

    """
    log.debug(
        f"[board.ledFromTo] from={lfrom} to={lto} intensity={intensity} speed={speed} repeat={repeat}"
    )
    _controller.get().ledFromTo(
        _square_to_led(lfrom), _square_to_led(lto), intensity, speed, repeat
    )


def led(num, intensity=5, speed=3, repeat=1):
    # Flashes a specific led
    # Note the call to this function is 0 for a1 and runs to 63 for h8
    # but the electronics runs 0x00 from a8 right and down to 0x3F for h1
    _controller.get().led(_square_to_led(num), intensity, speed, repeat)


def ledFlash(speed=3, repeat=1, intensity=5):
    # Flashes the last led lit by led(num) above
    _controller.get().ledFlash(speed, repeat, intensity)


def sendCustomBeep(data: bytes):
    """Send a custom beep pattern using SOUND_GENERAL command.

    Args:
        data: Custom beep pattern bytes (e.g., b'\x50\x08\x00\x08\x59\x08\x00')

    """
    _controller.get().sendCommand(command.SOUND_GENERAL, data)


def sendCustomLedArray(data: bytes):
    """Send a custom LED array command using LED_CMD.

    Args:
        data: Custom LED array data bytes (e.g., b'\x05\x12\x00\x05' followed by square indices)

    """
    _controller.get().sendCommand(command.LED_CMD, data)


def _play_key_up_queued() -> bool:
    """Return True if a PLAY key-up is in the queue, discarding other keys.

    Shutdown cancel is PLAY released. Other keys are dropped so they cannot
    dispatch after the countdown returns to the events thread. PLAY itself must
    not be thrown away as 'pending' after the splash render wait: that wait is
    the e-paper refresh, which on a slow panel (dgt-64 SSD1680) outlasts the
    physical release. A drain of the whole queue after that wait discarded the
    cancel, so the countdown ran to completion.
    """
    released = False
    while True:
        key = _controller.get().get_next_key(timeout=0.0)
        if key is None:
            return released
        if key == Key.PLAY:
            released = True


def _paint_feedback(description: str, paint: Callable[[], T]) -> T | None:
    """Run one panel step of a power-off countdown; a failure is logged and None returned.

    The countdowns keep their own deadlines and the panel only reports them,
    so a panel that fails must not stop a power-off or the cancel of one.
    """
    try:
        return paint()
    except Exception:
        # Cosmetic boundary: the panel reports a countdown, it does not run it.
        log.exception(f"[board] Failed to {description}")
        return None


def _wait_for_paint(future: "Future | None", timeout_seconds: float) -> None:
    """Wait for a panel refresh; one still painting after ``timeout_seconds`` is left to finish."""
    if future is None:
        return
    try:
        future.result(timeout=timeout_seconds)
    except TimeoutError:
        log.debug(f"[board] Panel still painting after {timeout_seconds}s")


def _add_splash(message: str) -> tuple["SplashScreen | None", "Future | None"]:
    """Put a full-screen splash showing ``message`` on the panel.

    Returns ``(splash, paint_future)``, or ``(None, None)`` without a panel.
    """
    if display_manager is None:
        return None, None
    from universalchess.epaper import SplashScreen

    splash = SplashScreen(display_manager.update, message=message, leave_room_for_status_bar=False)
    return splash, display_manager.add_widget(splash)


def _remove_splash(splash: "SplashScreen", wait_seconds: float | None = None) -> None:
    """Take ``splash`` off the panel, restoring what it covered; optionally wait for the paint."""
    if display_manager is None:
        return
    future = display_manager.remove_widget(splash)
    if wait_seconds is not None:
        _wait_for_paint(future, wait_seconds)


def _remove_countdown_splash(countdown_splash) -> None:
    """Take the countdown splash off the panel; restore whatever it covered."""
    if countdown_splash is not None:
        _paint_feedback("remove the shutdown countdown", lambda: _remove_splash(countdown_splash))


def _cancel_shutdown_countdown(countdown_splash) -> bool:
    """User released PLAY. Clear the splash and tell the caller not to shut down."""
    log.info("[board.shutdown_countdown] Cancelled (PLAY released)")
    beep(SOUND_GENERAL, event_type="key_press")
    _remove_countdown_splash(countdown_splash)
    return False


def shutdown_countdown(countdown_seconds: int = 3) -> bool:
    """Display a shutdown countdown with option to cancel.

    Shows a modal splash screen counting down from countdown_seconds to 0.
    The modal widget takes over the display, ignoring all other widgets.
    Releasing PLAY cancels the shutdown.

    Args:
        countdown_seconds: Number of seconds to count down (default 3)

    Returns:
        True if countdown completed (proceed with shutdown)
        False if the user released PLAY

    """
    log.info(f"[board.shutdown_countdown] Starting {countdown_seconds}s countdown")
    beep(SOUND_POWER_OFF)

    # SplashScreen is modal: only it is rendered while it is up.
    added = _paint_feedback(
        "show the shutdown countdown",
        lambda: _add_splash(t("power.shutdown_in", seconds=countdown_seconds)),
    )
    countdown_splash, splash_future = added or (None, None)

    # Watch for PLAY release during the splash paint. Blocking on
    # future.result(timeout=2) without polling is how the cancel was lost:
    # the key-up is queued while the panel refreshes, then never read.
    splash_deadline = time.monotonic() + 2.0
    while splash_future is not None:
        if _play_key_up_queued():
            return _cancel_shutdown_countdown(countdown_splash)
        remaining_wait = splash_deadline - time.monotonic()
        if remaining_wait <= 0:
            break
        try:
            splash_future.result(timeout=min(0.1, remaining_wait))
            break
        except TimeoutError:
            log.debug("[board.shutdown_countdown] Splash render still in progress")
        except Exception:
            # Cosmetic boundary: the countdown goes on without its first frame.
            log.exception("[board.shutdown_countdown] Countdown splash failed to paint")
            break
    if _play_key_up_queued():
        return _cancel_shutdown_countdown(countdown_splash)

    # Countdown loop - releasing PLAY button (PLAY key-up) cancels
    for remaining in range(countdown_seconds, 0, -1):
        if countdown_splash is not None:
            _paint_feedback(
                "update the shutdown countdown",
                lambda remaining=remaining: countdown_splash.set_message(
                    t("power.shutdown_in", seconds=remaining)
                ),
            )

        # Wait 1 second, checking for PLAY release every 100ms
        for _ in range(10):
            if _play_key_up_queued():
                return _cancel_shutdown_countdown(countdown_splash)
            time.sleep(0.1)

    log.info("[board.shutdown_countdown] Countdown complete, proceeding with shutdown")
    # Don't remove countdown splash here - shutdown() will add its own modal splash
    # which automatically replaces this one, avoiding a flash of the previous UI
    return True


def sleep_controller() -> bool:
    """Send sleep command to DGT Centaur controller with confirmation.

    Called during system shutdown to properly power down the controller
    before the Raspberry Pi powers off. This prevents the controller
    from remaining powered when the Pi shuts down, which would drain
    the battery without the user knowing.

    Uses blocking request_response with retries to ensure the controller
    acknowledges the sleep command before the system powers down.

    Works in a process that never called :func:`init_board` -- the
    universal-chess-stop-controller hook is exactly that case, and before it
    initialised a controller here the global was None, so every fallback shutdown
    raised AttributeError and left the controller powered.

    Visual feedback: Single LED at h8 position (square 7)

    Returns:
        True if controller acknowledged sleep command, False if all attempts failed

    """
    log.info("Sending sleep command to DGT Centaur controller")

    controller = _controller.get()
    if controller is None:
        # A controller created here is deliberately not cleaned up: every
        # SyncCentaur thread is a daemon, so the hook process exits without
        # waiting on them, and a cleanup would write LEDs to a sleeping board.
        log.info("[board] No controller in this process; initialising to sleep the board")
        controller = _create_controller()
        set_controller(controller)
        if not controller.wait_ready(timeout=SHUTDOWN_INIT_TIMEOUT_SECONDS):
            log.error(
                "[board] Board did not answer discovery in "
                f"{SHUTDOWN_INIT_TIMEOUT_SECONDS}s; cannot confirm controller sleep"
            )
            return False

    # Visual feedback - single LED at h8
    try:
        ledFromTo(7, 7, repeat=0)
    except OSError as e:
        log.debug(f"LED failed during controller sleep: {e}")

    # Send sleep command with retries and wait for confirmation
    try:
        success = controller.sleep(retries=3, retry_delay=0.5)
    except Exception:
        # Teardown boundary: a failed port comes back as False, so what reaches
        # here is a defect, and shutdown goes on with the board reported as not slept.
        log.exception("Failed to send sleep command")
        return False
    if success:
        log.info("Controller sleep command acknowledged")
        _mark_controller_slept()
    else:
        log.error("Controller sleep command failed - battery may drain if board remains powered")
    return success


def controller_slept_this_boot() -> bool:
    """Return True when a process has already slept the controller this boot.

    Read by the universal-chess-stop-controller hook so a clean app shutdown --
    which sleeps the board itself -- is not followed by the hook probing a board
    that is already asleep. The stamp lives on tmpfs and is emptied every boot,
    so it can never suppress the hook on a later boot.
    """
    try:
        return CONTROLLER_SLEPT_STAMP.exists()
    except OSError as e:
        # An unreadable stamp must not suppress the sleep: report "not slept" so
        # the caller still tries, which is the safe direction for the battery.
        log.debug(f"[board] Could not read controller sleep stamp: {e}")
        return False


def _mark_controller_slept() -> None:
    """Record that the controller acknowledged sleep, best-effort.

    Only ever called after an acknowledged sleep, because the stamp is what stops
    the fallback hook from trying again. A write failure is logged and ignored:
    the sleep already succeeded, and the only cost is the hook waiting out
    discovery against a sleeping board.
    """
    try:
        CONTROLLER_SLEPT_STAMP.touch()
    except OSError as e:
        log.debug(f"[board] Could not record controller sleep stamp: {e}")


#
# Board response - functions related to get something from the board
#
def _raw_to_chess_state(board_data_raw, caller_name: str):
    """Transform raw hardware board data to chess library index order.

    Internal helper that converts hardware order (0=a8, 1=b8, ..., 63=h1)
    to chess order (0=a1, 1=b1, ..., 63=h8), then turns it 180 degrees when
    Black stands at the near end (see ``set_white_near``).

    Args:
        board_data_raw: Raw bytes from getBoardState (64 bytes)
        caller_name: Name of calling function for error logging

    Returns:
        list: 64-element list with 1 for occupied squares, 0 for empty, or None on error.

    """
    if board_data_raw is None:
        return None

    board_data = list(board_data_raw)

    if len(board_data) != 64:
        log.error(
            f"[board.{caller_name}] Invalid board data length: {len(board_data)}, expected 64"
        )
        return None

    # Transform: raw index i maps to chess index
    # Raw order: 0=a8, 1=b8, ..., 63=h1
    # Chess order: 0=a1, 1=b1, ..., 63=h8
    # Raw index i: row = i//8, col = i%8
    # Chess index: row = 7 - (i//8), col = i%8
    place_state = [0] * 64
    for i in range(64):
        raw_row = i // 8
        col = i % 8
        chess_row = 7 - raw_row
        chess_idx = chess_row * 8 + col
        place_state[chess_idx] = 1 if board_data[i] != 0 else 0

    return orient_occupancy(place_state, white_near=_near_end.white_near)


def getBoardState(max_retries=2, retry_delay=0.1):
    """Get the current board state from the DGT Centaur in raw hardware order.

    WARNING: Returns data in hardware index order (0=a8, 1=b8, ..., 63=h1),
    NOT chess library order. For code that uses chess.Board or chess.square_name(),
    use getChessState() instead which transforms to chess order (0=a1, 1=b1, ..., 63=h8).

    Args:
        max_retries: Maximum number of retry attempts on timeout or checksum failure (default: 2)
        retry_delay: Delay in seconds between retries (default: 0.1)

    Returns:
        bytes: Raw board state data (64 bytes) in hardware order, or None if all attempts fail.
               Each byte is 1 if a piece is present, 0 if empty.

    Note:
        Retries are performed on timeout or checksum failure. This ensures
        transient communication errors don't cause permanent failures.

    """
    for attempt in range(max_retries + 1):
        raw_boarddata = _controller.get().request_response(command.DGT_BUS_SEND_STATE)
        if raw_boarddata is not None:
            return raw_boarddata
        # None can indicate timeout or checksum failure - retry in both cases
        if attempt < max_retries:
            log.warning(
                f"[board.getBoardState] Attempt {attempt + 1} failed (timeout or checksum failure), retrying in {retry_delay}s..."
            )
            time.sleep(retry_delay)
        else:
            log.error(
                f"[board.getBoardState] All {max_retries + 1} attempts failed (timeout or checksum failure)"
            )
    return None


def getBoardStateLowPriority():
    """Get the current board state using the low-priority queue in raw hardware order.

    WARNING: Returns data in hardware index order (0=a8, 1=b8, ..., 63=h1),
    NOT chess library order. For code that uses chess.Board or chess.square_name(),
    use getChessStateLowPriority() instead.

    This version yields to polling commands - it's only processed when the
    main serial queue is empty. Use this for validation that should not
    delay piece event detection.

    Returns:
        bytes: Raw board state data (64 bytes) in hardware order, or None if skipped/timeout.
               Each byte is 1 if a piece is present, 0 if empty.

    """
    return _controller.get().request_response_low_priority(command.DGT_BUS_SEND_STATE)


def getChessStateLowPriority():
    """Get the current board state transformed to chess library index order, using low-priority queue.

    Transforms hardware order (0=a8, 1=b8, ..., 63=h1) to chess order (0=a1, 1=b1, ..., 63=h8).
    Use this function when comparing with chess.Board positions or using chess.square_name().

    This version yields to polling commands - it's only processed when the
    main serial queue is empty. Use this for validation that should not
    delay piece event detection.

    Returns:
        list: 64-element list with 1 for occupied squares, 0 for empty, or None if skipped.

    """
    board_data_raw = getBoardStateLowPriority()
    if board_data_raw is None:
        return None
    return _raw_to_chess_state(board_data_raw, "getChessStateLowPriority")


def getMetaProperty(key: str):
    """Get a meta property value by key from the board metadata.

    Args:
        key: Property key to retrieve (e.g., 'serial no', 'software version', 'tm')

    Returns:
        str: Property value or None if key not found or properties not yet extracted

    """
    properties = _board_meta.get()
    if properties is None:
        log.warning(f"[board.getMetaProperty] Board meta properties not available for key: {key}")
        return None

    return properties.get(key)


def getChessState(field=None):
    """Get the current board state transformed to chess library index order.

    Transforms hardware order (0=a8, 1=b8, ..., 63=h1) to chess order (0=a1, 1=b1, ..., 63=h8).
    Use this function when comparing with chess.Board positions or using chess.square_name().

    Args:
        field: Optional square index (0-63 in chess order). If provided, returns only
               the state of that square (1 or 0). If None, returns the full 64-element list.

    Returns:
        list: 64-element list with 1 for occupied squares, 0 for empty (if field is None).
        int: 1 or 0 for the specified square (if field is provided).
        None: If board state could not be read.

    """
    board_data_raw = getBoardState()
    if board_data_raw is None:
        log.warning(
            "[board.getChessState] getBoardState() returned None, likely due to timeout or queue full"
        )
        return None

    chess_state = _raw_to_chess_state(board_data_raw, "getChessState")
    if chess_state is None:
        return None

    if field is not None:
        return chess_state[field]
    return chess_state


def sendCommand(command):
    resp = _controller.get().request_response(command)
    return resp


def printChessState(state=None, loglevel=logging.INFO):
    # Helper to display board state
    if state is None:
        state = (
            getChessState()
        )  # Use getChessState if available, or update to use transformed state
    if state is None:
        log.warning(
            "[board.printChessState] Cannot print board state: getChessState() returned None (likely due to timeout or communication failure)"
        )
        return
    line = "\n"
    # Display ranks from top (rank 8) to bottom (rank 1)
    # Chess coordinates: row 7 (56-63) = rank 8, row 0 (0-7) = rank 1
    for rank in range(7, -1, -1):  # Iterate from rank 8 (row 7) down to rank 1 (row 0)
        x = rank * 8  # Starting index for this rank
        line += "\r\n"
        for y in range(8):
            line += " " + str(state[x + y]) if state[x + y] != 0 else " ."
    line += "\r\n\n"
    log.log(loglevel, line)


#
# Helper functions - used by other functions or useful in manipulating board data
#


def rotateField(field):
    lrow = field // 8
    lcol = field % 8
    # Rotate rows for hardware coordinate system
    newField = (7 - lrow) * 8 + lcol
    return newField


def rotateFieldHex(fieldHex):
    squarerow = fieldHex // 8
    squarecol = fieldHex % 8
    # Rotate rows for hardware coordinate system
    field = (7 - squarerow) * 8 + squarecol
    return field


def dgt_to_chess(dgt_idx):
    """Convert DGT protocol index (0=h1 to 63=a8) to chess square index (0=a1 to 63=h8)"""
    dgt_row = dgt_idx // 8
    dgt_col = dgt_idx % 8
    chess_col = 7 - dgt_col  # Flip horizontally (DGT col 0=h, chess col 7=h)
    return dgt_row * 8 + chess_col


# This section is the start of a new way of working with the board functions where those functions are
# the board returning some kind of data

# Cleared by pauseEvents before the serial board is handed over or shut down;
# the events thread then stops reading keys and pieces.
_events_enabled = threading.Event()
_events_enabled.set()


class _InactivityCountdown:
    """The splash counting down to the inactivity power-off, owned by the events thread.

    The events loop keeps the deadline; this only shows it, so a panel that
    fails is logged with its traceback and never stops the power-off or a
    cancel. A splash that could not be shown is not retried until the
    countdown is cancelled: retrying logged the failure on every loop, twenty
    times a second.
    """

    def __init__(self) -> None:
        self._started = False
        self._splash = None
        self._shown_seconds: int | None = None

    def show(self, remaining_seconds: int) -> None:
        """Show the seconds left, adding the splash on the first call."""
        if not self._started:
            self._started = True
            log.info(
                f"[board.events] Showing inactivity countdown ({remaining_seconds}s remaining)"
            )
            _paint_feedback(
                "show the inactivity countdown", lambda: self._add_splash(remaining_seconds)
            )
        elif self._splash is not None and remaining_seconds != self._shown_seconds:
            _paint_feedback(
                "update the inactivity countdown", lambda: self._set_seconds(remaining_seconds)
            )

    def cancel(self, reason: str) -> bool:
        """Take the splash down, reporting whether one was on screen."""
        splash = self._splash
        self._started = False
        self._splash = None
        self._shown_seconds = None
        if splash is None:
            return False
        log.info(f"[board.events] Inactivity countdown cancelled by {reason}")
        _paint_feedback(
            "remove the inactivity countdown",
            lambda: _remove_splash(splash, INACTIVITY_SPLASH_REMOVE_WAIT_SECONDS),
        )
        return True

    def _add_splash(self, remaining_seconds: int) -> None:
        splash, future = _add_splash(t("power.inactivity_shutdown_in", seconds=remaining_seconds))
        self._splash = splash
        self._shown_seconds = remaining_seconds
        _wait_for_paint(future, INACTIVITY_SPLASH_SHOW_WAIT_SECONDS)

    def _set_seconds(self, remaining_seconds: int) -> None:
        self._splash.set_message(t("power.inactivity_shutdown_in", seconds=remaining_seconds))
        self._shown_seconds = remaining_seconds


def eventsThread(keycallback, fieldcallback, tout):
    """Monitor the board for keypresses and piece lift/place events.

    Uses monotonic time for timeout tracking to avoid issues with system clock
    adjustments (e.g., NTP sync on Raspberry Pi startup that can jump the clock
    forward and trigger premature shutdown).

    Key handling (every key acts on release, except a hold that already fired):
    - Short press: the key-up event is passed to the callback.
    - PLAY_DOWN held 1+ second: starts the shutdown countdown (releasing during
      the countdown cancels it).
    - TICK_DOWN held 1+ second: emits LONG_TICK at that 1s boundary (beep, then
      the move-list overlay) while the button is still down, so the hold is
      audible and visible. The matching key-up is ignored because the event
      already fired. An unpaired leftover key-up (bounce) is not dispatched
      as a tap; the next complete down-up is.
    - Any other key held 1+ second: an "abort" gesture - a beep fires at the
      threshold to signal the press was cancelled, and on release the key is
      consumed (no callback). This lets the user back out of a press they
      changed their mind about. A full e-paper refresh is a short OK/TICK press
      during a game, handled in the app, not here.
    """
    # Get system state for charger status
    system_state = _get_system_state()

    # The power source the current deadline was chosen for, so a change of
    # source is detected as an edge and the deadline is set once rather than
    # pushed forward every loop. Seeded below from the source in force when the
    # first deadline is computed.
    deadline_power_source = system_state.power_source
    countdown = _InactivityCountdown()
    # Set by the piece listener, which runs on the controller's callback thread;
    # the countdown and the deadline are only touched here, on the events thread.
    piece_activity = threading.Event()

    def get_current_timeout():
        """Get the effective power-off timeout for the current power source.

        Returns a tuple of ``(effective_timeout, is_disabled)``. While charging,
        the fixed 24h charger timeout applies; on battery the configured setting
        applies (0 = disabled, returned as an effectively-infinite value); an
        unknown source never powers off.
        """
        return effective_inactivity_timeout(system_state.power_source, get_inactivity_timeout())

    # Get initial timeout from settings (ignore passed parameter, always read from settings)
    tout, timeout_disabled = get_current_timeout()
    if timeout_disabled:
        log.debug("Inactivity timeout disabled")
    else:
        log.debug("Timeout at %s seconds", str(tout))

    to = time.monotonic() + tout

    def restart_deadline() -> None:
        """Count down afresh, re-reading the timeout in case the setting changed."""
        nonlocal to, tout, timeout_disabled
        tout, timeout_disabled = get_current_timeout()
        to = time.monotonic() + tout

    def on_piece(piece_event, field_hex, time_in_seconds):
        """Deliver a piece event; it is activity even when the callback raises.

        The callback's exception is left to the controller's callback worker,
        which logs it with its traceback.
        """
        field = orient_square(rotateFieldHex(field_hex), white_near=_near_end.white_near)
        log.info(
            f"[board.events.push] piece_event={(piece_event == 0 and 'LIFT') or 'PLACE'} ({piece_event}) field={field} field_hex={field_hex} time_in_seconds={time_in_seconds}"
        )
        try:
            fieldcallback(piece_event, field, time_in_seconds)
        finally:
            piece_activity.set()

    while time.monotonic() < to:
        loopstart = time.monotonic()
        if _events_enabled.is_set():
            # Switch the deadline when the power source changes. On connect the
            # board adopts the fixed 24h charger timeout; on disconnect it
            # restores the battery timeout; when the baseboard first answers, an
            # unknown source becomes a real one and the board starts counting
            # down at all. Setting the deadline once per transition (rather than
            # every loop) lets it count down, so a charging board powers off
            # after 24h idle instead of never. Piece, key, and web activity below
            # still reset the deadline via get_current_timeout().
            if system_state.power_source != deadline_power_source:
                deadline_power_source = system_state.power_source
                restart_deadline()
                # A power-source change moves the deadline well past the warning
                # window, so any visible countdown is now stale - remove it.
                countdown.cancel(f"power-source change (power_source={system_state.power_source})")

            # Web activity is flagged by signal_web_activity, piece activity by on_piece.
            for reason, activity in (
                ("web activity", _web_activity_event),
                ("piece activity", piece_activity),
            ):
                if activity.is_set():
                    activity.clear()
                    restart_deadline()
                    countdown.cancel(reason)

            key_pressed = None
            completed_down_wait = False

            if fieldcallback is not None and _controller.get().piece_listener is None:
                _controller.get().piece_listener = on_piece

            try:
                key_pressed = _controller.get().get_next_key(timeout=0.0)
                completed_down_wait = False

                # All key-down events: every key acts on RELEASE, except a hold
                # that already fired at the 1s boundary. PLAY held 1s runs the
                # shutdown countdown; TICK held 1s emits LONG_TICK then; any
                # other key held 1s is an abort (beep at threshold, release
                # consumed). An unpaired key-up (bounce / leftover release) is
                # not a tap.
                if is_key_down_event(key_pressed):
                    key_down = key_pressed
                    is_play = key_down == Key.PLAY_DOWN

                    def on_threshold(is_play=is_play, key_down=key_down):
                        beep(SOUND_GENERAL, event_type="key_press")
                        if is_play:
                            log.info(
                                "[board.events] Long press PLAY detected, starting shutdown countdown"
                            )
                            if shutdown_countdown():
                                log.info(
                                    "[board.events] Countdown complete, sending LONG_PLAY to callback"
                                )
                                keycallback(Key.LONG_PLAY)
                                return WAIT_ABORTED
                            log.info("[board.events] Shutdown cancelled (button released)")
                            return RELEASE_ALREADY_CONSUMED
                        derived = derived_long_press_key(key_down)
                        if derived is not None:
                            log.info(f"[board.events] Long press detected, sending {derived.name}")
                            try:
                                keycallback(derived)
                            except Exception:
                                # Callback boundary: application code; the next key must still arrive.
                                log.exception(
                                    f"[board.events] Key callback failed for {derived.name}"
                                )
                        else:
                            log.info(
                                "[board.events] Long press detected, key-press cancelled (release to no-op)"
                            )
                        return None

                    key_pressed = wait_for_matching_release(
                        key_down,
                        _controller.get().get_next_key,
                        monotonic=time.monotonic,
                        sleep=time.sleep,
                        on_threshold=on_threshold,
                    )
                    if key_pressed is WAIT_ABORTED:
                        return
                    completed_down_wait = True
                    if key_pressed is not None:
                        # Short press: click on release. Long-press already
                        # beeped at the 1s boundary.
                        beep(SOUND_GENERAL, event_type="key_press")

            except Exception:
                # Thread boundary: one failed loop must not stop key and piece events.
                log.exception("[board.events] Failed to read a key")
                key_pressed = None
                completed_down_wait = False

            time.sleep(0.05)

            key_pressed = dispatchable_after_poll(
                key_pressed, completed_down_wait=completed_down_wait
            )
            if key_pressed is not None:
                restart_deadline()
                # A key that cancels the countdown is consumed, not passed on.
                if not countdown.cancel("key press (key consumed)"):
                    log.info(f"[board.events] btn{key_pressed} pressed, sending to keycallback")
                    try:
                        keycallback(key_pressed)
                    except Exception:
                        # Callback boundary: application code; the next key must still arrive.
                        log.exception(f"[board.events] Key callback failed for {key_pressed}")

            # Check if we should show/update inactivity countdown (skip if timeout disabled)
            time_remaining = to - time.monotonic()
            if not timeout_disabled and time_remaining <= INACTIVITY_WARNING_SECONDS:
                if time_remaining <= 0:
                    # Countdown complete - trigger shutdown
                    log.info(
                        f"[board.events] Inactivity timeout reached ({tout}s with no activity)"
                    )
                    keycallback(Key.LONG_PLAY)
                    return
                countdown.show(int(time_remaining))
        else:
            # Paused for good: keep pushing the deadline out so the thread never
            # reports an inactivity power-off while the board is handed over.
            to = time.monotonic() + 100000

        if time.monotonic() - loopstart > 30:
            to = time.monotonic() + tout
        time.sleep(0.05)
    # Timeout reached, while loop breaks. Send LONG_PLAY to callback for shutdown.
    log.info(f"[board.events] Inactivity timeout reached ({tout}s with no activity)")
    keycallback(Key.LONG_PLAY)


def subscribeEvents(keycallback, fieldcallback, timeout=None):
    # Called by any program wanting to subscribe to events
    # Arguments are firstly the callback function for key presses, secondly for piece lifts and places
    # If timeout is None, read from settings
    if timeout is None:
        timeout = get_inactivity_timeout()
    events_thread = threading.Thread(
        target=eventsThread, args=(keycallback, fieldcallback, timeout)
    )
    events_thread.daemon = True
    events_thread.start()


def pauseEvents():
    """Stop the events thread reading keys and pieces, for good.

    Called only before the serial board is released (Centaur hand-off, shutdown),
    so there is no resume. The half-second lets a loop already past the check
    finish its read before the caller cleans up the controller.
    """
    log.info("[board.pauseEvents] Pausing events")
    _events_enabled.clear()
    time.sleep(0.5)
