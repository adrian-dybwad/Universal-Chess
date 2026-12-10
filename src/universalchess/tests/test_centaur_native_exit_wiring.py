# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the translate launch connects the native-exit sequencer to the board.

The sequencer (``centaur_serial.native_exit``) returns from Original Centaur by
pressing PLAY for it, so Centaur saves its settings, games and clock state
before exiting. It needs three things from the launch: the serial tap must
carry it, it must look for ``running.info`` where DGT's software keeps it, and
the web's ``return_from_centaur`` command must reach it -- but only while a
Centaur session is running, since outside one there is nothing to return from.
"""

from pathlib import Path

import pytest

from universalchess import paths
from universalchess.app import board_app
from universalchess.services import centaur_serial, power
from universalchess.tests.centaur_translate_fixture import fake_translate_handoff

RETURN_COMMAND = {"command": "return_from_centaur"}


class _RecordingSequencer:
    """Stands in for ``NativeExitSequencer``; records construction and requests."""

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.requests = 0

    def request(self) -> None:
        self.requests += 1


@pytest.fixture
def sequencers(monkeypatch):
    """Replace the sequencer with the recorder; return the instances created."""
    created = []

    def _create(**kwargs):
        sequencer = _RecordingSequencer(**kwargs)
        created.append(sequencer)
        return sequencer

    monkeypatch.setattr(centaur_serial, "NativeExitSequencer", _create)
    return created


@pytest.fixture
def launch(monkeypatch):
    """Run the translate launch, sending a return command while the tap is up.

    The faked handoff runs the serial start and stop it is given, with one
    ``return_from_centaur`` between them -- the point at which the web's
    request arrives during a real session. Returns the tap constructor mock.
    """
    fake_translate_handoff(monkeypatch)
    recorded_handoff = power.perform_centaur_translate_handoff

    def _handoff_with_a_return(**kwargs):
        kwargs["start_serial_fn"]()
        board_app._on_board_command(RETURN_COMMAND)
        kwargs["stop_serial_fn"]()
        return recorded_handoff(**kwargs)

    monkeypatch.setattr(power, "perform_centaur_translate_handoff", _handoff_with_a_return)
    return centaur_serial.ThreadedSerialTap


def test_the_serial_tap_carries_the_sequencer(launch, sequencers):
    """The tap is built with the launch's sequencer, which can still stop Centaur.

    Why this test exists: the tap is where BACK is seen, PLAY is injected, and
    the sleep command is dropped. A sequencer built but not handed to it does
    nothing, and the held BACK goes back to sending SIGTERM -- the exit that
    loses Centaur's data.

    How a regression manifests: no sequencer is made, the tap's
    ``native_exit`` is not that sequencer, or the sequencer has no stop to
    fall back on.
    """
    board_app._run_centaur_translate()

    assert len(sequencers) == 1
    assert launch.call_args.kwargs["native_exit"] is sequencers[0]
    assert callable(sequencers[0].kwargs["stop_centaur_fn"])


@pytest.mark.usefixtures("launch")
def test_the_sequencer_watches_dgts_running_marker(sequencers, monkeypatch, tmp_path):
    """The marker the sequencer reads is ``settings/running.info`` under the Centaur home.

    Why this test exists: DGT's software deletes that file when its save
    finishes, and its absence is the only sign the save happened. Watching
    any other path reads as "never saved", so every return waits out the
    save timeout and then sends the SIGTERM this exists to avoid.

    How a regression manifests: the constant names another file, or the
    sequencer's answer does not follow the file.
    """
    assert str(Path(paths.CENTAUR_HOME) / "settings" / "running.info") == (
        paths.CENTAUR_RUNNING_MARKER
    )
    marker = tmp_path / "running.info"
    monkeypatch.setattr(paths, "CENTAUR_RUNNING_MARKER", str(marker))

    board_app._run_centaur_translate()
    running_marker_exists = sequencers[0].kwargs["running_marker_exists"]

    assert running_marker_exists() is False
    marker.write_text("")
    assert running_marker_exists() is True


@pytest.mark.usefixtures("launch")
def test_a_web_return_reaches_the_sequencer_only_during_the_session(sequencers):
    """``return_from_centaur`` starts a return while the tap runs, and is ignored after.

    Why this test exists: the command arrives on the settings subscriber
    thread, which outlives the session. A sequencer left registered after
    the tap stopped would accept a late request and press keys on a serial
    port Centaur no longer holds.

    How a regression manifests: the request count during the session is not
    one, a command after the session reaches the sequencer, or the
    command raises when no session is running.
    """
    board_app._run_centaur_translate()
    assert sequencers[0].requests == 1

    board_app._on_board_command(RETURN_COMMAND)

    assert sequencers[0].requests == 1
