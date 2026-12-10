# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for rfcomm_manager.py"""

import subprocess
import unittest
from unittest.mock import MagicMock, patch


class TestRfcommManager(unittest.TestCase):
    """Test cases for RfcommManager"""

    def setUp(self):
        """Set up test fixtures"""
        # Speed up tests by disabling real sleeps inside rfcomm manager methods.
        self._sleep_patcher = patch("universalchess.managers.rfcomm.time.sleep", return_value=None)
        self._sleep_patcher.start()

    def tearDown(self):
        if hasattr(self, "_sleep_patcher"):
            self._sleep_patcher.stop()

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    def test_enable_bluetooth(self, mock_process_iter, mock_popen):
        """Test enabling Bluetooth and making device discoverable"""
        from universalchess.managers import RfcommManager

        # Mock subprocess
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_popen.return_value = mock_proc

        # Mock process iteration for bt-agent check
        mock_process_iter.return_value = []

        controller = RfcommManager()
        controller.enable_bluetooth()

        # Verify bluetoothctl commands were sent
        assert mock_proc.stdin.write.called
        write_calls = [str(call_args[0][0]) for call_args in mock_proc.stdin.write.call_args_list]
        assert any("power on" in str(call) for call in write_calls)
        assert any("discoverable on" in str(call) for call in write_calls)
        assert any("pairable on" in str(call) for call in write_calls)

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    @patch("select.poll")
    def test_start_pairing_classic_bluetooth(self, mock_poll, mock_process_iter, mock_popen):
        """Test starting pairing for Classic Bluetooth"""
        from universalchess.managers import RfcommManager

        # Mock subprocess for bluetoothctl
        mock_btctl_proc = MagicMock()
        mock_btctl_proc.stdin = MagicMock()
        mock_btctl_proc.stdout = MagicMock()

        # Mock subprocess for bt-agent
        mock_agent_proc = MagicMock()
        mock_agent_proc.stdin = MagicMock()
        mock_agent_proc.stdout = MagicMock()
        mock_agent_proc.poll.return_value = None

        def popen_side_effect(*args, **_kwargs):
            if "bluetoothctl" in str(args[0]):
                return mock_btctl_proc
            if "bt-agent" in str(args[0]):
                return mock_agent_proc
            return MagicMock()

        mock_popen.side_effect = popen_side_effect

        # Mock poll
        mock_poll_obj = MagicMock()
        mock_poll_obj.poll.return_value = []
        mock_poll.return_value = mock_poll_obj

        # Mock process iteration
        mock_process_iter.return_value = []

        controller = RfcommManager()
        result = controller.start_pairing(timeout=1)

        # Should return False due to timeout (no device detected)
        assert result is False

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    def test_set_device_name(self, mock_process_iter, mock_popen):
        """Test setting Bluetooth device name"""
        from universalchess.managers import RfcommManager

        # Mock subprocess
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_popen.return_value = mock_proc

        # Mock process iteration
        mock_process_iter.return_value = []

        controller = RfcommManager()
        controller.set_device_name("TEST DEVICE")

        # Verify system-alias command was sent
        assert mock_proc.stdin.write.called
        write_calls = [str(call_args[0][0]) for call_args in mock_proc.stdin.write.call_args_list]
        assert any("system-alias" in str(call) for call in write_calls)
        assert any("TEST DEVICE" in str(call) for call in write_calls)

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    def test_get_paired_devices(self, mock_process_iter, mock_popen):
        """Test getting list of paired devices"""
        from universalchess.managers import RfcommManager

        # Mock subprocess with output
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_proc.stdout.readline.side_effect = [
            b"Device AA:BB:CC:DD:EE:FF Test Device\n",
            b"Device 11:22:33:44:55:66 Another Device\n",
            b"[bluetooth]#\n",
            b"",
        ]
        mock_proc.poll.return_value = None
        mock_popen.return_value = mock_proc

        # Mock process iteration
        mock_process_iter.return_value = []

        controller = RfcommManager()
        devices = controller.get_paired_devices()

        # Should return list of devices
        assert isinstance(devices, list)

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    def test_remove_device(self, mock_process_iter, mock_popen):
        """Test removing a paired device"""
        from universalchess.managers import RfcommManager

        # Mock subprocess
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_popen.return_value = mock_proc

        # Mock process iteration
        mock_process_iter.return_value = []

        controller = RfcommManager()
        controller.remove_device("AA:BB:CC:DD:EE:FF")

        # Verify remove command was sent
        assert mock_proc.stdin.write.called
        write_calls = [str(call_args[0][0]) for call_args in mock_proc.stdin.write.call_args_list]
        assert any("remove" in str(call).lower() for call in write_calls)
        assert any("AA:BB:CC:DD:EE:FF" in str(call) for call in write_calls)

    @patch("subprocess.Popen")
    @patch("universalchess.managers.rfcomm._process_iter")
    def test_keep_discoverable(self, mock_process_iter, mock_popen):
        """Test keeping device discoverable"""
        from universalchess.managers import RfcommManager

        # Mock subprocess
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_popen.return_value = mock_proc

        # Mock process iteration
        mock_process_iter.return_value = []

        controller = RfcommManager()
        controller.keep_discoverable("TEST DEVICE")

        # Verify discoverable commands were sent
        assert mock_proc.stdin.write.called
        write_calls = [str(call_args[0][0]) for call_args in mock_proc.stdin.write.call_args_list]
        assert any("discoverable on" in str(call) for call in write_calls)
        assert any("pairable on" in str(call) for call in write_calls)

    @patch("universalchess.managers.rfcomm.RfcommManager.start_pairing")
    @patch("universalchess.managers.rfcomm.RfcommManager.kill_bt_agent")
    # Not asserted: the thread waits 2.5 s before keep_discoverable, longer than
    # this test runs. The patch only keeps a slow run off the real bluetoothctl.
    @patch("universalchess.managers.rfcomm.RfcommManager.keep_discoverable", new=MagicMock())
    def test_external_agent_mode_does_not_spawn_bt_agent(self, mock_kill, mock_start_pairing):
        """In external-agent mode the pairing thread must not run bt-agent.

        bt-agent registers itself as the *default* BlueZ agent and lacks the
        KeyboardDisplay capability, so if it ran it would prevent the board from
        displaying a keyboard passkey (host pairing in bluez_pairing relies on
        the application's KeyboardDisplay agent staying the default). The
        external-agent thread must instead only maintain discoverability.

        Failure manifestation: a call to start_pairing() (which spawns bt-agent)
        would mean the default agent gets hijacked and keyboard passkey pairing
        breaks. Also asserts stale bt-agents are killed so none can be default.
        """
        from universalchess.managers import RfcommManager

        manager = RfcommManager(device_name="Test Board", use_external_agent=True)

        thread = manager.start_pairing_thread()
        thread.join(timeout=1.0)
        manager.stop_pairing_thread()

        mock_start_pairing.assert_not_called()
        mock_kill.assert_called()


class _FakeStream:
    """A process pipe that records its close and can fail it."""

    def __init__(self, close_error=None):
        self.closed = False
        self._close_error = close_error

    def close(self):
        if self._close_error is not None:
            raise self._close_error
        self.closed = True


class _FakeProcess:
    """A Popen stand-in whose terminate/wait/kill outcomes are scripted.

    ``wait_outcomes`` is consumed one per ``wait()`` call: an exception
    instance is raised, anything else is returned.
    """

    def __init__(self, *, stdin=None, terminate_error=None, wait_outcomes=()):
        self.stdin = stdin
        self.stdout = _FakeStream()
        self.stderr = _FakeStream()
        self._terminate_error = terminate_error
        self._wait_outcomes = list(wait_outcomes)
        self.calls = []

    def terminate(self):
        self.calls.append("terminate")
        if self._terminate_error is not None:
            raise self._terminate_error

    def wait(self, timeout=None):
        self.calls.append(f"wait({timeout})")
        outcome = self._wait_outcomes.pop(0) if self._wait_outcomes else 0
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def kill(self):
        self.calls.append("kill")


_STILL_RUNNING = subprocess.TimeoutExpired("bt-agent", 2)


class TestSafeTerminate(unittest.TestCase):
    """_safe_terminate closes pipes, then stops the process, and never raises.

    Why: it is the cleanup path for every bluetoothctl / bt-agent process, run
    from finally blocks and teardown, so an escaping exception would abort the
    rest of that teardown. How a regression manifests: an exception escapes, a
    pipe is left open, or ``calls`` shows a kill skipped (or issued) for the
    wrong outcome.
    """

    def _terminate(self, process):
        from universalchess.managers.rfcomm import RfcommManager

        RfcommManager._safe_terminate(process)

    def test_none_is_ignored(self):
        """Regression: AttributeError on a process that was never started."""
        self._terminate(None)

    def test_clean_exit_closes_pipes_then_terminates_and_waits(self):
        """Regression: an open pipe after teardown, or a kill on a clean exit."""
        process = _FakeProcess(stdin=_FakeStream())

        self._terminate(process)

        assert (process.stdin.closed, process.stdout.closed, process.stderr.closed) == (
            True,
            True,
            True,
        )
        assert process.calls == ["terminate", "wait(2)"]

    def test_broken_pipe_on_close_still_terminates(self):
        """Regression: the close error escapes or skips terminate."""
        process = _FakeProcess(stdin=_FakeStream(close_error=BrokenPipeError()))

        self._terminate(process)

        assert process.stdout.closed is True
        assert process.calls == ["terminate", "wait(2)"]

    def test_already_exited_process_is_not_waited_on(self):
        """Regression: ProcessLookupError escapes, or wait/kill run after it."""
        process = _FakeProcess(terminate_error=ProcessLookupError())

        self._terminate(process)

        assert process.calls == ["terminate"]

    def test_process_ignoring_terminate_is_killed(self):
        """Regression: a hung process is left running because kill is skipped."""
        process = _FakeProcess(wait_outcomes=[_STILL_RUNNING])

        self._terminate(process)

        assert process.calls == ["terminate", "wait(2)", "kill", "wait(1)"]

    def test_process_surviving_kill_is_abandoned_without_raising(self):
        """Regression: the second TimeoutExpired escapes into the caller's teardown."""
        process = _FakeProcess(wait_outcomes=[_STILL_RUNNING, _STILL_RUNNING])

        self._terminate(process)

        assert process.calls == ["terminate", "wait(2)", "kill", "wait(1)"]


if __name__ == "__main__":
    unittest.main()
