# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the original-DGT-Centaur handoff (display release ordering).

Background / why these tests exist
----------------------------------
Launching the original Centaur software (the "Original Centaur" menu/web action)
hands the board hardware to a foreign process. The bug these tests guard:
``board.cleanup()`` released only the *serial* port, so centaur received board
events (LEDs lit, moves registered) but Universal-Chess still owned the e-paper:
the refresh scheduler thread kept running and the SPI fd + gpiozero RST/DC/BUSY
lines stayed claimed. centaur then drove the *same* ``/dev/spidev1.0`` and the
*same* BCM pins, so its refreshes collided -- the panel showed centaur's first
screen but never updated.

The fix has two parts, each pinned here:
1. ``Manager.release_hardware()`` fully releases the panel (scheduler stopped,
   then SPI + GPIO lines closed via ``module_exit(cleanup=True)``), unlike
   ``shutdown()``/``sleep()`` which use ``cleanup=False`` and leave the lines
   claimed.
2. ``perform_centaur_handoff()`` releases the display BEFORE launching centaur,
   and does not release (or launch) at all when the binary is absent.
"""

import signal
from unittest.mock import MagicMock, patch

import pytest

from universalchess.epaper.framework.manager import Manager
from universalchess.services.power import (
    RESTART_UNIVERSAL_CHESS_CMD,
    centaur_direct_mode_enabled,
    classify_centaur_exit,
    perform_centaur_handoff,
    perform_centaur_translate_handoff,
    process_exit_code,
    restart_exit_code,
    return_to_universal_chess,
)


def _make_manager_with_mock_epd():
    """Build a Manager around a mock EPD (no real hardware/threads).

    width/height are concrete ints so the real FrameBuffer can size itself; the
    scheduler is replaced with a mock so release_hardware() can be asserted
    without starting a daemon thread.
    """
    epd = MagicMock()
    epd.width = 128
    epd.height = 296
    manager = Manager(epd=epd, batch_updates=False)
    manager._scheduler = MagicMock()
    return manager, epd


# ---------------------------------------------------------------------------
# Manager.release_hardware()
# ---------------------------------------------------------------------------


def test_release_hardware_closes_spi_and_gpio_with_cleanup_true():
    """release_hardware() must call module_exit(cleanup=True).

    Why: only cleanup=True closes the gpiozero RST/DC/BUSY lines (and the SPI fd).
    Every other path uses cleanup=False, which leaves the lines claimed and
    collides with centaur. Failure manifests as module_exit called with
    cleanup=False (or not at all) -> centaur cannot claim the GPIO/SPI.
    """
    manager, epd = _make_manager_with_mock_epd()

    with patch("universalchess.epaper.framework.manager.epdconfig.module_exit") as mock_exit:
        manager.release_hardware()

    mock_exit.assert_called_once_with(cleanup=True)
    epd.idle_sleep.assert_called_once()


def test_release_hardware_stops_scheduler_before_closing_hardware():
    """The scheduler must be stopped BEFORE SPI/GPIO are closed.

    Why: a queued refresh running after module_exit() would touch a closed SPI
    device / released GPIO lines (crash or corrupt the handoff). Ordering is the
    invariant. Failure manifests as module_exit appearing before scheduler.stop
    in the recorded call order.
    """
    manager, epd = _make_manager_with_mock_epd()

    order = []
    manager._scheduler.stop.side_effect = lambda: order.append("scheduler_stop")
    epd.idle_sleep.side_effect = lambda: order.append("idle_sleep")

    with patch("universalchess.epaper.framework.manager.epdconfig.module_exit") as mock_exit:
        mock_exit.side_effect = lambda **kw: order.append(("module_exit", kw))
        manager.release_hardware()

    manager._scheduler.stop.assert_called_once()
    assert order == ["scheduler_stop", "idle_sleep", ("module_exit", {"cleanup": True})]


def test_release_hardware_continues_when_panel_settle_fails():
    """A failing panel settle must NOT abort the GPIO/SPI release.

    Why: idle_sleep() sends SPI commands; if the panel is unresponsive it may
    raise, but the whole point of the handoff is to free the hardware -- so the
    release (module_exit) must still run. Failure manifests as module_exit not
    being called when idle_sleep raises (board left holding the panel).
    """
    manager, epd = _make_manager_with_mock_epd()
    epd.idle_sleep.side_effect = RuntimeError("panel unresponsive")

    with patch("universalchess.epaper.framework.manager.epdconfig.module_exit") as mock_exit:
        manager.release_hardware()

    mock_exit.assert_called_once_with(cleanup=True)


# ---------------------------------------------------------------------------
# Manager.reacquire_hardware()
# ---------------------------------------------------------------------------


def test_reacquire_hardware_forces_reinit_before_restarting_the_scheduler():
    """Taking the panel back must arm a re-init, and do it before the thread runs.

    Why this test exists: direct mode hands the panel to centaur and needs it
    back to draw the "Returning..." splash when centaur exits. ``force_reinit``
    is what makes that possible. ``release_hardware`` closed the SPI fd and freed
    the GPIO lines through ``module_exit(cleanup=True)``, but it settled the
    panel by calling ``epd.idle_sleep()`` directly rather than through the
    scheduler, so the scheduler's own ``_deep_asleep``/``_in_partial_mode`` state
    does not record that the hardware went away. Without the forced re-init the
    next refresh reads that stale state, skips ``epd.init()`` -- the call that
    re-runs ``module_init()`` and reopens SPI and GPIO -- and writes to a closed
    device.

    The ordering matters because ``start`` launches the refresh thread: a
    re-init armed after it could lose the race against the first refresh.

    How the regression manifests: ``force_reinit`` missing from the order (the
    splash never reaches the panel and the refresh fails on closed hardware), or
    appearing after ``start``.
    """
    manager, epd = _make_manager_with_mock_epd()
    order = []
    manager._scheduler.force_reinit.side_effect = lambda: order.append("force_reinit")
    manager._scheduler.start.side_effect = lambda: order.append("start")

    manager.reacquire_hardware()

    assert order == ["force_reinit", "start"]


def test_reacquire_hardware_lets_the_panel_accept_updates_again():
    """The shutdown gate raised by release_hardware must be lowered again.

    Why this test exists: ``release_hardware`` sets ``_shutting_down``, and
    ``update()`` short-circuits to a "not-initialized" future while it is set. If
    the re-acquire restarted the hardware but left that flag raised, every draw
    would be silently dropped -- no exception, no log, just a panel that never
    changes, which is the hardest kind of failure to spot.

    How the regression manifests: the flag stays True, so the splash is discarded
    before it ever reaches the scheduler.
    """
    manager, epd = _make_manager_with_mock_epd()

    with patch("universalchess.epaper.framework.manager.epdconfig.module_exit"):
        manager.release_hardware()
    assert manager._shutting_down is True

    manager.reacquire_hardware()

    assert manager._shutting_down is False


# ---------------------------------------------------------------------------
# perform_centaur_handoff()
# ---------------------------------------------------------------------------


def test_handoff_releases_display_before_launching_centaur():
    """The display must be released BEFORE centaur is launched.

    Why: this is the core regression. If centaur starts while UC still owns the
    panel, the two processes contend for SPI/GPIO and the display freezes after
    the first frame. Asserts the exact order release -> launch -> on-exit. The
    on-exit hook must run only AFTER launch returns (centaur has exited), so it
    restores Universal Chess at the right moment. Failure manifests as 'launch'
    preceding 'release', or the exit hook running before 'launch', in the order.
    """
    order = []
    display_manager = MagicMock()
    display_manager.release_hardware.side_effect = lambda: order.append("release")
    launch_fn = MagicMock(side_effect=lambda _path: order.append("launch"))
    on_centaur_exit_fn = MagicMock(side_effect=lambda: order.append("on_exit"))

    result = perform_centaur_handoff(
        display_manager=display_manager,
        software_path="/home/pi/centaur/centaur",
        launch_fn=launch_fn,
        on_centaur_exit_fn=on_centaur_exit_fn,
        path_exists_fn=lambda _p: True,
    )

    assert result is True
    assert order == ["release", "launch", "on_exit"]
    display_manager.release_hardware.assert_called_once()
    launch_fn.assert_called_once_with("/home/pi/centaur/centaur")


def test_handoff_does_not_release_or_launch_when_binary_absent():
    """When the centaur binary is missing, do nothing destructive.

    Why: a missing binary means UC must keep running and keep owning the panel.
    Releasing the display (or launching) would blank/relinquish the board for no
    reason. Asserts neither release_hardware nor launch run, and the result is
    False so the caller stays in Universal Chess.
    """
    display_manager = MagicMock()
    launch_fn = MagicMock()
    on_centaur_exit_fn = MagicMock()

    result = perform_centaur_handoff(
        display_manager=display_manager,
        software_path="/home/pi/centaur/centaur",
        launch_fn=launch_fn,
        on_centaur_exit_fn=on_centaur_exit_fn,
        path_exists_fn=lambda _p: False,
    )

    assert result is False
    display_manager.release_hardware.assert_not_called()
    launch_fn.assert_not_called()
    on_centaur_exit_fn.assert_not_called()


# ---------------------------------------------------------------------------
# perform_centaur_translate_handoff()
# ---------------------------------------------------------------------------


def test_translate_handoff_starts_gateway_before_launch_and_stops_after():
    """Translate mode must start the gateway, launch, then stop the gateway.

    Why: the gateway must be listening before centaur emits its first frame
    (else the opening screen is lost), and must be torn down after centaur exits.
    Asserts the exact order start -> launch -> stop. Failure manifests as 'launch'
    preceding 'start' (dropped first frame) or 'stop' missing (leaked server).
    """
    order = []
    start_gateway_fn = MagicMock(side_effect=lambda: order.append("start"))
    launch_fn = MagicMock(side_effect=lambda _path: order.append("launch"))
    stop_gateway_fn = MagicMock(side_effect=lambda: order.append("stop"))

    result = perform_centaur_translate_handoff(
        software_path="/home/pi/centaur/centaur",
        start_gateway_fn=start_gateway_fn,
        launch_fn=launch_fn,
        stop_gateway_fn=stop_gateway_fn,
        path_exists_fn=lambda _p: True,
    )

    assert result is True
    assert order == ["start", "launch", "stop"]
    launch_fn.assert_called_once_with("/home/pi/centaur/centaur")


def test_translate_handoff_stops_gateway_even_if_launch_raises():
    """The gateway must be stopped even if launching centaur raises.

    Why: a leaked gateway server would hold the socket and a thread after a
    failed launch. Asserts stop_gateway_fn runs despite launch_fn raising.
    """
    stop_gateway_fn = MagicMock()

    def _boom(_path):
        raise RuntimeError("launch failed")

    with pytest.raises(RuntimeError):
        perform_centaur_translate_handoff(
            software_path="/home/pi/centaur/centaur",
            start_gateway_fn=MagicMock(),
            launch_fn=_boom,
            stop_gateway_fn=stop_gateway_fn,
            path_exists_fn=lambda _p: True,
        )

    stop_gateway_fn.assert_called_once()


def test_translate_handoff_starts_serial_and_gateway_before_launch_stops_both_after():
    """The serial tap starts first and stops last, wrapping the gateway + launch.

    Why this test exists: the tap owns the physical port, so it must be swapped in
    before centaur opens the board and restored only after centaur exits and the
    gateway is down. Asserts the exact nesting order. Regression manifests as the
    port being restored before the gateway stops, or the tap starting after
    launch (centaur would open the un-swapped port and the tap would see nothing).
    """
    order = []
    result = perform_centaur_translate_handoff(
        software_path="/home/pi/centaur/centaur",
        start_gateway_fn=lambda: order.append("start_gateway"),
        launch_fn=lambda _path: order.append("launch"),
        stop_gateway_fn=lambda: order.append("stop_gateway"),
        start_serial_fn=lambda: order.append("start_serial"),
        stop_serial_fn=lambda: order.append("stop_serial"),
        path_exists_fn=lambda _p: True,
    )

    assert result is True
    assert order == ["start_serial", "start_gateway", "launch", "stop_gateway", "stop_serial"]


def test_translate_handoff_stops_serial_and_gateway_even_if_launch_raises():
    """Both the gateway and the serial tap are torn down if launch raises.

    Why this test exists: a leaked serial tap leaves the port swapped (board
    unusable); a leaked gateway holds the socket. Asserts both stops run, in the
    right order, despite launch throwing. Regression manifests as the port never
    being restored after a failed launch.
    """
    order = []

    def _boom(_path):
        raise RuntimeError("launch failed")

    with pytest.raises(RuntimeError):
        perform_centaur_translate_handoff(
            software_path="/home/pi/centaur/centaur",
            start_gateway_fn=lambda: order.append("start_gateway"),
            launch_fn=_boom,
            stop_gateway_fn=lambda: order.append("stop_gateway"),
            start_serial_fn=lambda: order.append("start_serial"),
            stop_serial_fn=lambda: order.append("stop_serial"),
            path_exists_fn=lambda _p: True,
        )

    assert order == ["start_serial", "start_gateway", "stop_gateway", "stop_serial"]


def test_translate_handoff_does_nothing_when_binary_absent():
    """Missing binary: do not start the gateway or launch.

    Asserts the result is False and neither side effect runs, so UC stays as-is.
    """
    start_gateway_fn = MagicMock()
    launch_fn = MagicMock()
    stop_gateway_fn = MagicMock()

    result = perform_centaur_translate_handoff(
        software_path="/home/pi/centaur/centaur",
        start_gateway_fn=start_gateway_fn,
        launch_fn=launch_fn,
        stop_gateway_fn=stop_gateway_fn,
        path_exists_fn=lambda _p: False,
    )

    assert result is False
    start_gateway_fn.assert_not_called()
    launch_fn.assert_not_called()
    stop_gateway_fn.assert_not_called()


# ---------------------------------------------------------------------------
# centaur_direct_mode_enabled()
# ---------------------------------------------------------------------------


def test_direct_mode_defaults_to_false_translate_mode():
    """An unset [centaur] direct_mode must mean translate mode (False).

    Why: translate mode is the shipped default so centaur renders on any panel.
    The reader passes 'False' as the default to Settings.read, so an absent key
    must come back False. A regression (wrong default, inverted logic) would make
    a fresh board launch centaur in direct mode and blank a mismatched panel.

    The fake read_setting_fn returns the default it is given, emulating a missing
    key; the test asserts that default ('False') parses to False.
    """

    def read_missing(section, key, default):
        assert (section, key) == ("centaur", "direct_mode")
        return default

    assert centaur_direct_mode_enabled(read_missing) is False


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("True", True),
        ("true", True),
        ("1", True),
        ("on", True),
        ("yes", True),
        ("  TRUE  ", True),
        ("False", False),
        ("false", False),
        ("0", False),
        ("off", False),
        ("no", False),
        ("", False),
        ("garbage", False),
    ],
)
def test_direct_mode_parses_stored_value_leniently(stored, expected):
    """Stored direct_mode strings must parse to the right boolean.

    Why: the value is hand-editable in centaur.ini and written by the UI, so the
    parser must accept the common truthy spellings and treat everything else as
    off -- matching the other boolean flags (debug_serial, display flags). A
    regression manifests as a truthy spelling reading False (toggle appears to do
    nothing) or a non-truthy string reading True (unexpected direct mode).
    """
    assert centaur_direct_mode_enabled(lambda _s, _k, _d: stored) is expected


# ---------------------------------------------------------------------------
# classify_centaur_exit()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "returncode,expected_level",
    [
        # Clean exit and expected terminations (return/exit chord, shutdown) are
        # info -- they are how a user normally leaves centaur, not failures.
        (0, "info"),
        (-signal.SIGTERM, "info"),  # translate: killed directly
        (128 + int(signal.SIGTERM), "info"),  # direct: killed via sudo child
        (-signal.SIGINT, "info"),
        (-signal.SIGHUP, "info"),
        (-signal.SIGKILL, "info"),
        # Crash signals and any other non-zero exit are errors worth surfacing.
        (-signal.SIGSEGV, "error"),
        (128 + int(signal.SIGSEGV), "error"),  # sudo-wrapped crash
        (1, "error"),
        (2, "error"),  # exit code 2 != killed by SIGINT
    ],
)
def test_classify_centaur_exit_levels(returncode, expected_level):
    """Exit codes must classify as info (expected) vs error (crash/failure).

    Why this test exists: the launch now logs/emits an Event Log entry based on
    this classification. The return/exit chord pkills centaur, which surfaces as
    a negative signal (translate) or 128+signal (direct via sudo); both must read
    as an expected 'info' termination, not a scary error. Conversely a crash
    (SIGSEGV, either encoding) or a non-zero exit must read as 'error' so a
    handed-over centaur that dies is visible instead of silently swallowed.

    A regression manifests as an expected termination logged as an error (noise
    every time the user returns from centaur) or a real crash logged as info
    (the failure the user reported staying invisible).
    """
    level, message = classify_centaur_exit(returncode)
    assert level == expected_level
    # The message must mention Centaur so the Event Log line is self-describing
    # without the numeric code.
    assert "Centaur" in message


def test_classify_centaur_exit_names_a_missing_epaper_definition():
    """A non-zero exit whose log is Invalid epaper definition file must say how to recapture.

    Why this test exists: original dgt_epaper.createEPaper writes that SystemError
    to centaur.log and exits 1. The Event Log used to record only "Original
    Centaur exited with code 1. See centaur.log", which hid the recapture that
    actually fixes it. The classification must carry the missing-file diagnosis
    and the recapture instruction so Settings -> Event Log shows them.

    How the regression manifests: the message is the generic code-1 line, and
    the Event Log does not mention epaper.info or recapturing the original SD.
    """
    log_text = (
        "FileNotFoundError: [Errno 2] No such file or directory: "
        "'settings/epaper.info'\n"
        "SystemError: Invalid epaper definition file\n"
    )
    level, message = classify_centaur_exit(1, log_text=log_text)
    assert level == "error"
    assert "epaper.info" in message
    assert "recapture" in message.lower()
    assert "Invalid epaper definition file" in message


def test_classify_centaur_exit_keeps_the_generic_code_without_epaper_log():
    """A code-1 exit with no epaper traceback must stay the generic Event Log line.

    Why this test exists: not every exit 1 is a missing settings file (sudo
    password, missing binary). Replacing every code-1 with the recapture
    instruction would send those boards to recapture an SD that is not the
    problem.

    How the regression manifests: a non-epaper code-1 is labelled as Invalid
    epaper definition file.
    """
    level, message = classify_centaur_exit(
        1, log_text="a terminal is required to read the password"
    )
    assert level == "error"
    assert message == "Original Centaur exited with code 1"
    assert "epaper.info" not in message


# ---------------------------------------------------------------------------
# return_to_universal_chess()
# ---------------------------------------------------------------------------


def test_return_to_universal_chess_restarts_not_stops():
    """Returning from centaur must RESTART the service, never `stop` it.

    Why this test exists: this is the board-goes-dark regression. The board used
    `systemctl stop`, but an explicit stop is terminal -- systemd leaves the unit
    inactive regardless of Restart=on-failure -- so Universal Chess never came
    back. This pins the command to `restart` (via the shared constant) and pins
    the order settle -> restart -> exit.

    How a regression manifests: the command reverts to `stop` (board stays dead),
    the restart is skipped, or the settle/exit ordering changes so the restart
    fires before centaur has released the board.
    """
    order = []
    return_to_universal_chess(
        run_fn=lambda cmd: order.append(("run", cmd)),
        exit_fn=lambda code: order.append(("exit", code)),
        sleep_fn=lambda secs: order.append(("sleep", secs)),
        settle_seconds=3.0,
    )

    assert order == [
        ("sleep", 3.0),
        ("run", RESTART_UNIVERSAL_CHESS_CMD),
        ("exit", 1),
    ]
    # The command must be a restart, not a stop -- the exact bug being guarded.
    # ``-n`` keeps a board missing the sudoers grant from stalling on a password
    # prompt it has no terminal to answer.
    assert RESTART_UNIVERSAL_CHESS_CMD == [
        "sudo",
        "-n",
        "systemctl",
        "restart",
        "universal-chess.service",
    ]


def test_return_to_universal_chess_exits_nonzero_as_restart_fallback():
    """If the restart returns (did not replace us), exit non-zero as a fallback.

    Why this test exists: the restart normally kills this process during its stop
    phase, so the code after it never runs. But a failed/denied restart returns
    instead -- and then a plain exit(0) would leave the board dead. The fallback
    exit MUST be non-zero so Restart=on-failure still recovers the board.

    How a regression manifests: exit_fn is called with 0 (or not at all), so a
    failed restart leaves Universal Chess down with no recovery.
    """
    exit_codes = []
    return_to_universal_chess(
        run_fn=lambda _cmd: None,  # simulates a restart that returned (did not kill us)
        exit_fn=exit_codes.append,
        sleep_fn=lambda _secs: None,
    )

    assert exit_codes == [1]


# ---------------------------------------------------------------------------
# restart_exit_code()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pending,expected",
    [
        (SystemExit(1), 1),  # the return-from-Centaur fallback code
        (SystemExit(2), 2),  # any non-zero code is preserved verbatim
        (SystemExit(0), 0),  # explicit clean exit stays clean
        (SystemExit(None), 0),  # bare sys.exit() -> code None -> clean
        (SystemExit("boom"), 0),  # string code (exit 1 + msg) is not our contract
        (None, 0),  # no exception in flight (normal loop end)
        (RuntimeError("x"), 0),  # a non-SystemExit that was already handled
        (KeyboardInterrupt(), 0),
    ],
)
def test_restart_exit_code_maps_pending_exception(pending, expected):
    """cleanup must exit non-zero iff a non-zero SystemExit is propagating.

    Why this test exists: this is the stock-board return-from-Centaur regression.
    return_to_universal_chess raises SystemExit(1) as a privilege-free fallback so
    systemd's Restart=on-failure brings Universal Chess back when `sudo systemctl
    restart` is denied (no passwordless-sudo grant on a stock board). That
    SystemExit unwinds into the main loop's `finally`, which runs cleanup_and_exit
    -- and cleanup ends the process itself. cleanup therefore must ADOPT the
    propagating SystemExit's code (via this function) instead of forcing 0, or the
    fallback is swallowed and the board stays dead. A clean/absent/handled exit
    must map to 0 so an ordinary shutdown still exits cleanly (systemd must not
    restart-loop a deliberate stop). Only an explicit integer code is honored,
    because the restart contract uses integer codes.

    How a regression manifests: SystemExit(1) mapping back to 0 reintroduces the
    board-goes-dark bug; a normal shutdown (None) mapping to non-zero would make
    systemd treat every clean exit as a failure.
    """
    assert restart_exit_code(pending) == expected


def test_process_exit_code_restarts_after_main_loop_crash():
    """A caught main-loop exception must exit 1 so Restart=on-failure fires.

    Why: the Lichess New Game ModuleNotFoundError was logged, then cleanup
    exited 0, and the panel stayed on the last frame. KeyboardInterrupt and a
    clean end still exit 0.

    How the regression manifests: uncaught_main_loop_error True maps to 0.
    """
    assert process_exit_code(RuntimeError("boom"), uncaught_main_loop_error=True) == 1
    assert process_exit_code(None, uncaught_main_loop_error=False) == 0
    assert process_exit_code(KeyboardInterrupt(), uncaught_main_loop_error=False) == 0
    assert process_exit_code(SystemExit(1), uncaught_main_loop_error=False) == 1


if __name__ == "__main__":
    import pytest

    pytest.main([__file__, "-v"])
