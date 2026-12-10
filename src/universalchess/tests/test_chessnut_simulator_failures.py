# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Chessnut simulator handles failing Bluetooth calls and defects, and replays moves.

The simulator is a standalone developer tool that serves the Chessnut Air's
BLE services like a real board. BlueZ refusing an adapter setting or the agent
is an expected condition and logged as a warning; a defect is logged with its
traceback, or raised from ``main``.

D-Bus and GLib are faked in ``sys.modules`` because the simulator imports them
at load (see ``bluez_fakes``).
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import chess
import pytest

from universalchess.tests.bluez_fakes import (
    BlueZ,
    DBusError,
    MainLoop,
    SimulatorDefectError,
    dbus_modules,
    load_simulator,
    records_at,
)
from universalchess.tests.log_records import records_carrying

SIMULATOR_PATH = Path(__file__).resolve().parents[1] / "simulators" / "chessnut.py"
# The adapter settings are set in one block, as is the agent registration, so a
# refusing BlueZ stops each block at its first call.
REFUSED_SETUP_BLOCKS = 2
REPLAYED_MOVES = ("e2e4", "e7e5")
# Header bytes before the 32 position bytes of a FEN notification.
FEN_HEADER_BYTES = 2
FEN_POSITION_BYTES = 32


@pytest.fixture
def bluez():
    return BlueZ()


@pytest.fixture
def mainloop():
    return MainLoop()


@pytest.fixture
def simulator(monkeypatch, bluez, mainloop):
    return load_simulator(monkeypatch, SIMULATOR_PATH, dbus_modules(bluez, mainloop))


@pytest.fixture
def run_main(simulator, monkeypatch):
    """Run the simulator's ``main`` with no command-line arguments."""
    monkeypatch.setattr(sys, "argv", ["chessnut.py"])
    return simulator.main


def test_a_defect_handling_a_ble_write_is_logged_with_its_traceback(simulator, caplog):
    """A defect handling an app's command write is logged once with its traceback.

    Why: it was logged as one error line, with the traceback printed on
    stderr. How the regression manifests: no record carries the exception,
    or it escapes to BlueZ.
    """
    error = SimulatorDefectError("defect decoding the write")

    class _UndecodableByte:
        def __int__(self):
            raise error

    characteristic = simulator.OperationTXCharacteristic(
        None, 1, SimpleNamespace(path="/service1"), fen_char=None, op_rx_char=None
    )

    characteristic.WriteValue([_UndecodableByte()], {})

    assert len(records_carrying(caplog, error)) == 1


@pytest.mark.parametrize(
    ("refusal", "warning_count"),
    [
        pytest.param(None, 0, id="adapter-accepts"),
        pytest.param(
            DBusError("org.bluez.Error.Failed"), REFUSED_SETUP_BLOCKS, id="adapter-refuses"
        ),
    ],
)
def test_adapter_settings_bluez_refuses_are_warnings(
    run_main, bluez, caplog, refusal, warning_count
):
    """An adapter setting or agent registration BlueZ refuses is a warning; none is an error.

    Why: each was logged as an error reading "Warning: ...", and any other
    exception fell into the same catch. How the regression manifests: an
    error record, or a warning count that differs from the blocks refused.
    """
    bluez.refusal = refusal

    run_main()

    assert len(records_at(caplog, "WARNING")) == warning_count
    assert records_at(caplog, "ERROR") == []


@pytest.mark.parametrize("setup", ["adapter", "agent"])
def test_a_defect_setting_up_bluetooth_is_raised(run_main, bluez, setup):
    """A defect configuring the adapter or registering the agent ends the simulator.

    Why: both caught every exception and logged one line, so the simulator
    served on with a defect hidden behind "Could not configure". How the
    regression manifests: ``main`` returns instead of raising.
    """
    error = SimulatorDefectError(f"defect in {setup} setup")

    def defect(*_args, **_kwargs):
        raise error

    if setup == "adapter":
        bluez.Set = defect
    else:
        bluez.RegisterAgent = defect

    with pytest.raises(SimulatorDefectError):
        run_main()


def test_a_defect_in_the_main_loop_is_raised(run_main, mainloop):
    """A defect raised by the main loop ends the simulator with that error.

    Why: ``main`` caught every exception from the loop, logged one line and
    exited as if it had stopped normally. How the regression manifests:
    ``main`` returns instead of raising.
    """
    mainloop.error = SimulatorDefectError("defect in a GLib callback")

    with pytest.raises(SimulatorDefectError):
        run_main()


def _replayed_positions(sent: list) -> list[bytes]:
    """The position bytes of each FEN notification in ``sent``."""
    return [bytes(n[FEN_HEADER_BYTES : FEN_HEADER_BYTES + FEN_POSITION_BYTES]) for n in sent]


def test_moves_given_on_the_command_line_are_replayed_once_per_connection(simulator, monkeypatch):
    """``--moves`` replays the start and each move once per connection.

    Why: the replay state (the moves, the delay and whether this connection has
    replayed) is shared by ``main`` and the FEN characteristic; this pins what
    an app sees when it starts a game, and that a reconnect replays again. How
    a regression manifests: the positions sent differ, a second trigger in one
    connection replays again, or a reconnect does not.
    """
    monkeypatch.setattr(
        sys, "argv", ["chessnut.py", "--moves", " ".join(REPLAYED_MOVES), "--playback-delay", "0"]
    )
    simulator.main()
    fen = simulator.FENCharacteristic.fen_instance
    sent: list = []
    monkeypatch.setattr(fen, "send_notification", sent.append)
    board = chess.Board()
    expected = [simulator.fen_to_chessnut_bytes(board.fen())]
    for uci in REPLAYED_MOVES:
        board.push_uci(uci)
        expected.append(simulator.fen_to_chessnut_bytes(board.fen()))

    fen.StartNotify()
    fen.trigger_move_replay()
    fen.trigger_move_replay()
    assert _replayed_positions(sent) == expected

    sent.clear()
    fen.StopNotify()
    fen.StartNotify()
    fen.trigger_move_replay()
    assert _replayed_positions(sent) == expected
