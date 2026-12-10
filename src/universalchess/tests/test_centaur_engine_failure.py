# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""What the board does when Original Centaur's engine is missing or dies.

The DGT Centaur software starts its engine before it paints, and when that
engine exits it neither paints nor exits: it waits. The board's launch splash
then stays on the panel, Universal Chess is stopped, and the only way back is
holding BACK -- which first waits out a save Centaur will never make. A missing
engine (an uninstalled Original DGT Stockfish, an engine whose 32-bit libraries
are absent) produced exactly that.

Two defences are covered here. The engine proxy reports an engine that exited
mid-session (``centaur_engine_failed``), and the board then stops Centaur,
says on the panel which engine stopped, and records it in the Event Log. And
before any teardown, the launch checks that the configured engine resolves,
so a missing one never starts a session at all.
"""

import subprocess
from unittest.mock import MagicMock

import pytest

from universalchess.app import board_app
from universalchess.managers.engine_manager import engine_display_name
from universalchess.services import centaur_serial, power
from universalchess.services.centaur_engine_proxy.config import ProxyConfig
from universalchess.services.centaur_engine_proxy.failure import (
    ENGINE_FAILED_COMMAND,
    EXIT_STATUS_PARAM,
)
from universalchess.services.dgt_stockfish import DGT_STOCKFISH_ENGINE_NAME
from universalchess.services.power import CENTAUR_STOP_CMD
from universalchess.tests.centaur_translate_fixture import (
    REACQUIRE,
    RESTART,
    SPLASH,
    fake_direct_handoff,
    fake_translate_handoff,
)

FAILED_KEY = "splash.centaur_engine_failed"
MISSING_KEY = "splash.centaur_engine_missing"
RETURNING_KEY = "splash.returning"
# What a shell reports for a program the loader could not start -- the status
# Original DGT Stockfish exited with when libstdc++ was not installed.
ENGINE_COULD_NOT_START_STATUS = 127
CONFIGURED_ENGINE = DGT_STOCKFISH_ENGINE_NAME
CONFIGURED_ENGINE_DISPLAY = engine_display_name(CONFIGURED_ENGINE)
RESOLVED_ENGINE_PATH = "/opt/universalchess/engines/dgt-stockfish"

FAILURE_REPORT = {
    "command": ENGINE_FAILED_COMMAND,
    EXIT_STATUS_PARAM: ENGINE_COULD_NOT_START_STATUS,
}
TRANSLATE = "translate"
DIRECT = "direct"
MODES = [TRANSLATE, DIRECT]


@pytest.fixture
def event_log(monkeypatch, tmp_path):
    """Point the Event Log at a temp file; return a reader for its text."""
    path = tmp_path / "events.log"
    monkeypatch.setenv("UC_EVENT_LOG_PATH", str(path))
    return lambda: path.read_text() if path.exists() else ""


@pytest.fixture
def stop_commands(monkeypatch):
    """Record every argv run through ``subprocess.run``; Centaur is never signalled."""
    commands = []

    def _run(argv, *_args, **_kwargs):
        commands.append(list(argv))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", _run)
    return commands


@pytest.fixture
def configured_engine(monkeypatch):
    """Configure Original Centaur to use Original DGT Stockfish, installed.

    Returns a setter for the path the engine resolves to (``None`` is an engine
    that is not installed).
    """
    monkeypatch.setattr(
        "universalchess.services.centaur_engine_proxy.config.load_proxy_config",
        lambda _read: ProxyConfig(engine_name=CONFIGURED_ENGINE, options={}),
    )
    state = {"path": RESOLVED_ENGINE_PATH}
    monkeypatch.setattr(
        "universalchess.paths.get_engine_path",
        lambda name: state["path"] if name == CONFIGURED_ENGINE else None,
    )

    def _set_path(path):
        state["path"] = path

    return _set_path


class _RecordingTranslator:
    """Stands in for ``t``: returns the key and records each interpolation."""

    def __init__(self) -> None:
        self.calls = []

    def __call__(self, key, **kwargs):
        self.calls.append((key, kwargs))
        return key


@pytest.fixture
def translations(monkeypatch):
    """Replace ``t`` with a recorder; return it."""
    translator = _RecordingTranslator()
    monkeypatch.setattr(board_app, "t", translator)
    return translator


def _run_session(monkeypatch, mode, during_session=None, translate_fn=None):
    """Run one Original Centaur session in ``mode``; return the panel call log.

    ``during_session`` runs while Centaur would be running, where a report from
    the engine proxy arrives. ``translate_fn`` replaces the key-returning ``t``
    the session fakes install.
    """
    if mode == TRANSLATE:
        calls, _, _ = fake_translate_handoff(monkeypatch, during_session=during_session)
    else:
        calls, _ = fake_direct_handoff(monkeypatch, during_session=during_session)
    if translate_fn is not None:
        monkeypatch.setattr(board_app, "t", translate_fn)
    if mode == TRANSLATE:
        board_app._run_centaur_translate()
    else:
        with pytest.raises(SystemExit):
            board_app._run_centaur()
    return calls


def _report_failure():
    board_app._on_board_command(dict(FAILURE_REPORT))


@pytest.mark.usefixtures("configured_engine", "event_log")
@pytest.mark.parametrize("mode", MODES)
def test_a_dead_engine_stops_centaur_with_the_stop_helper(monkeypatch, stop_commands, mode):
    """An engine failure during a session stops Centaur once, through the root helper.

    Why this test exists: Centaur does not exit when its engine dies; it waits
    before painting, so nothing else ends the session. The stop must go through
    the pinned ``uc-centaur-launch stop`` grant, because direct mode runs
    Centaur as root and the board process cannot signal it any other way.

    How a regression manifests: no stop is run (the launch splash stays up with
    Universal Chess stopped, the reported fault), more than one is run, or a
    different command is used and fails under direct mode's root Centaur.
    """
    _run_session(monkeypatch, mode, during_session=_report_failure)

    assert stop_commands == [CENTAUR_STOP_CMD]


@pytest.mark.usefixtures("configured_engine", "event_log", "stop_commands")
def test_a_dead_engine_does_not_wait_for_centaur_to_save(monkeypatch):
    """An engine failure skips the native exit and stops Centaur directly.

    Why this test exists: the native exit presses PLAY and waits for Centaur to
    save and remove its running marker. A Centaur stuck on a dead engine never
    does either, so routing the failure through it would add the whole save
    timeout before the stop, with the splash still on the panel.

    How a regression manifests: the sequencer records a request, because the
    failure was handed to the same handler as a held BACK or a web return.
    """
    sequencers = []

    class _RecordingSequencer:
        def __init__(self, **_kwargs) -> None:
            self.requests = 0
            sequencers.append(self)

        def request(self) -> None:
            self.requests += 1

    monkeypatch.setattr(centaur_serial, "NativeExitSequencer", _RecordingSequencer)

    _run_session(monkeypatch, TRANSLATE, during_session=_report_failure)

    assert [s.requests for s in sequencers] == [0]


@pytest.mark.usefixtures("configured_engine", "event_log", "stop_commands")
@pytest.mark.parametrize(
    ("mode", "expected_calls"),
    [
        (TRANSLATE, [(SPLASH, FAILED_KEY), (RESTART, None)]),
        (DIRECT, [(REACQUIRE, None), (SPLASH, FAILED_KEY), (RESTART, None)]),
    ],
)
def test_the_panel_names_the_engine_that_stopped(monkeypatch, mode, expected_calls):
    """After an engine failure the panel says which engine stopped, not "Returning...".

    Why this test exists: the panel is where the user is looking, and "Returning..."
    after a session that never showed a board reads as Centaur having crashed.
    The splash stays up across the restart (e-ink holds it), so it is also what
    the user reads for the next eighteen seconds. The engine is named from the
    board's own Original Centaur setting, never from the report, so the panel
    cannot be made to show text another process chose.

    How a regression manifests: ``splash.returning`` is shown, the failure
    splash comes after the restart (and never renders), or the engine name is
    missing or is not the configured engine's display name.
    """
    translator = _RecordingTranslator()

    calls = _run_session(monkeypatch, mode, during_session=_report_failure, translate_fn=translator)

    assert calls == expected_calls
    assert (FAILED_KEY, {"engine": CONFIGURED_ENGINE_DISPLAY}) in translator.calls


@pytest.mark.usefixtures("configured_engine", "stop_commands")
@pytest.mark.parametrize("mode", MODES)
def test_a_dead_engine_is_recorded_in_the_event_log(monkeypatch, event_log, mode):
    """The Event Log says which engine exited, with its status, and what to do.

    Why this test exists: the panel has room for the engine's name only. The
    status is what separates an engine that could not load (127, a missing
    library) from one that crashed, and the remedy -- reinstall the engine or
    choose another -- has to be written down somewhere the user can find it.

    How a regression manifests: no entry, or one without the engine's name, its
    status, or the Chess Engines settings it points to.
    """
    _run_session(monkeypatch, mode, during_session=_report_failure)

    text = event_log()
    assert CONFIGURED_ENGINE_DISPLAY in text
    assert str(ENGINE_COULD_NOT_START_STATUS) in text
    assert "Chess Engines" in text


@pytest.mark.usefixtures("configured_engine", "stop_commands")
@pytest.mark.parametrize("unusable_status", ["127; reboot", None, True, 1.5, [127]])
def test_a_status_that_is_not_an_integer_is_not_written_down(
    monkeypatch, event_log, stop_commands, unusable_status
):
    """A malformed status still ends the session, but is not copied into the log.

    Why this test exists: the report arrives on the settings socket, which any
    local process can write to. Only an integer is a process exit status; any
    other value is either a defect or text someone wants on the Settings page.
    ``True`` is excluded explicitly because ``bool`` is an ``int`` in Python.

    How a regression manifests: the raw value appears in the Event Log, or a
    malformed report raises on the subscriber thread instead of stopping
    Centaur.
    """

    def _report_unusable():
        board_app._on_board_command(
            {"command": ENGINE_FAILED_COMMAND, EXIT_STATUS_PARAM: unusable_status}
        )

    _run_session(monkeypatch, TRANSLATE, during_session=_report_unusable)

    assert stop_commands == [CENTAUR_STOP_CMD]
    assert str(unusable_status) not in event_log()


@pytest.mark.usefixtures("configured_engine")
def test_a_report_with_no_session_running_is_ignored(event_log, stop_commands):
    """A failure report with no Centaur session running does nothing.

    Why this test exists: the command arrives on the settings subscriber
    thread, which outlives every session. A proxy left over from a session that
    already ended, or any local writer to the socket, must not be able to stop
    processes or fill the Event Log while Universal Chess is in use.

    How a regression manifests: a stop command is run, an Event Log entry is
    written, or the command raises when no handler is registered.
    """
    _report_failure()

    assert stop_commands == []
    assert event_log() == ""


@pytest.mark.usefixtures("configured_engine", "event_log", "stop_commands")
@pytest.mark.parametrize("mode", MODES)
def test_a_failure_does_not_carry_over_to_the_next_session(monkeypatch, mode):
    """The session after a failed one returns with the ordinary splash.

    Why this test exists: the failure is recorded for the session that saw it.
    Held in module state past the session's end, it would put an engine error
    on the panel after a later session that ended normally.

    How a regression manifests: the second session's splash is the failure
    splash instead of ``splash.returning``.
    """
    _run_session(monkeypatch, mode, during_session=_report_failure)

    calls = _run_session(monkeypatch, mode)

    assert (SPLASH, RETURNING_KEY) in calls
    assert (SPLASH, FAILED_KEY) not in calls


@pytest.fixture
def launch_entry(monkeypatch):
    """Fake everything ``_launch_original_centaur`` reaches; record what it did.

    Returns a dict of lists: ``launched`` (which mode's launch ran),
    ``polling_stopped`` (system-service stops) and ``splashes`` (splash
    messages put on the panel).
    """
    record = {"launched": [], "polling_stopped": [], "splashes": []}
    monkeypatch.setattr(board_app, "_run_centaur", lambda: record["launched"].append(DIRECT))
    monkeypatch.setattr(
        board_app, "_run_centaur_translate", lambda: record["launched"].append(TRANSLATE)
    )
    system_service = MagicMock()
    system_service.stop.side_effect = lambda: record["polling_stopped"].append(True)
    monkeypatch.setattr("universalchess.services.get_system_service", lambda: system_service)
    monkeypatch.setattr(
        "universalchess.services.centaur_import.ensure_factory_marker", lambda: None
    )
    monkeypatch.setattr(board_app, "board", MagicMock())
    monkeypatch.setattr(
        board_app,
        "SplashScreen",
        lambda *_args, message, **_kwargs: record["splashes"].append(message),
    )
    monkeypatch.setattr(board_app, "wait_for_render", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(board_app.time, "sleep", lambda _s: None)

    def _set_direct_mode(direct):
        monkeypatch.setattr(power, "centaur_direct_mode_enabled", lambda _read: direct)

    record["set_direct_mode"] = _set_direct_mode
    return record


@pytest.mark.parametrize("direct", [False, True])
def test_launch_is_refused_when_the_engine_is_not_installed(
    launch_entry, configured_engine, event_log, translations, direct
):
    """A missing engine keeps Universal Chess running and says why, in both modes.

    Why this test exists: the launch tears Universal Chess down before Centaur
    starts, and Centaur then waits forever on the engine it cannot run. The
    check has to come first, using the same resolution the engine proxy uses,
    so that a session that cannot work is never started.

    How a regression manifests: a launch function runs, board polling is
    stopped (Universal Chess is half torn down), no splash names the missing
    engine, or the Event Log has no entry naming it and Chess Engines.
    """
    launch_entry["set_direct_mode"](direct)
    configured_engine(None)

    board_app._launch_original_centaur()

    assert launch_entry["launched"] == []
    assert launch_entry["polling_stopped"] == []
    assert launch_entry["splashes"] == [MISSING_KEY]
    assert (MISSING_KEY, {"engine": CONFIGURED_ENGINE_DISPLAY}) in translations.calls
    text = event_log()
    assert CONFIGURED_ENGINE_DISPLAY in text
    assert "Chess Engines" in text


@pytest.mark.usefixtures("configured_engine")
@pytest.mark.parametrize(("direct", "mode"), [(False, TRANSLATE), (True, DIRECT)])
def test_launch_proceeds_when_the_engine_is_installed(launch_entry, event_log, direct, mode):
    """An installed engine passes the check and the chosen mode launches as before.

    Why this test exists: the check sits in front of both launches, so a check
    that misreads a resolved engine would lock every user out of Original
    Centaur.

    How a regression manifests: no launch, the other mode's launch, a refusal
    splash, or an Event Log entry for an engine that is installed.
    """
    launch_entry["set_direct_mode"](direct)

    board_app._launch_original_centaur()

    assert launch_entry["launched"] == [mode]
    assert launch_entry["polling_stopped"] == [True]
    assert MISSING_KEY not in launch_entry["splashes"]
    assert event_log() == ""
