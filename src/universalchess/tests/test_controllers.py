# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the controllers module.

Tests cover:
- GameController abstract base class
- LocalController initialization and event routing
- RemoteController initialization and protocol detection
- ControllerManager switching and event routing

Test Approach:
- Mock GameManager to avoid actual game logic
- Test event routing and state transitions
- Verify controller switching behavior
"""

import unittest
from unittest.mock import MagicMock, call, patch

from universalchess.controllers.manager import ControllerManager
from universalchess.emulators.chessnut import CMD_INIT
from universalchess.managers.protocol import ProtocolManager


class TestGameControllerBase(unittest.TestCase):
    """Test cases for GameController abstract base class."""

    def test_cannot_instantiate_abstract_class(self):
        """Test that GameController cannot be instantiated directly.

        Expected: Attempting to instantiate raises TypeError.
        Failure: Abstract base class is incorrectly concrete.
        """
        from universalchess.controllers.base import GameController

        mock_game_manager = MagicMock()

        with self.assertRaises(TypeError):
            GameController(mock_game_manager)

    def test_has_required_abstract_methods(self):
        """Test that GameController defines required abstract methods.

        Expected: Abstract methods start, stop, on_field_event, on_key_event exist.
        Failure: Interface contract is incomplete.
        """
        from universalchess.controllers.base import GameController

        # Check that abstract methods are defined
        abstract_methods = getattr(GameController, "__abstractmethods__", set())

        assert "start" in abstract_methods
        assert "stop" in abstract_methods
        assert "on_field_event" in abstract_methods
        assert "on_key_event" in abstract_methods


class TestLocalController(unittest.TestCase):
    """Test cases for LocalController."""

    def test_init_creates_inactive_controller(self):
        """Test that LocalController starts inactive.

        Expected: is_active should be False after initialization.
        Failure: Controller starts in wrong state.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        assert controller.is_active is False

    def test_start_activates_controller(self):
        """Test that start() activates the controller.

        Expected: is_active should be True after start().
        Failure: Controller doesn't activate properly.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        controller.start()

        assert controller.is_active is True

    def test_stop_deactivates_controller(self):
        """Test that stop() deactivates the controller.

        Expected: is_active should be False after stop().
        Failure: Controller doesn't deactivate properly.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        controller.start()
        controller.stop()

        assert controller.is_active is False

    def test_field_event_routes_to_game_manager_when_active(self):
        """Test that field events route to GameManager when active.

        Expected: receive_field should be called on GameManager.
        Failure: Field events not routed correctly.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        controller.start()
        controller.on_field_event(0, 12, 1.5)  # piece_event=0 (lift), field=12, time=1.5

        mock_game_manager.receive_field.assert_called_once_with(0, 12, 1.5)

    def test_field_event_ignored_when_inactive(self):
        """Test that field events are ignored when inactive.

        Expected: receive_field should NOT be called when controller is inactive.
        Failure: Events processed when controller should be paused.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        # Don't call start()
        controller.on_field_event(0, 12, 1.5)

        mock_game_manager.receive_field.assert_not_called()

    def test_key_event_routes_to_game_manager_when_active(self):
        """Test that key events route to GameManager when active.

        Expected: receive_key should be called on GameManager.
        Failure: Key events not routed correctly.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        mock_key = MagicMock()
        controller.start()
        controller.on_key_event(mock_key)

        mock_game_manager.receive_key.assert_called_once_with(mock_key)

    def test_key_event_ignored_when_inactive(self):
        """Test that key events are ignored when inactive.

        Expected: receive_key should NOT be called when controller is inactive.
        Failure: Events processed when controller should be paused.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        mock_key = MagicMock()
        # Don't call start()
        controller.on_key_event(mock_key)

        mock_game_manager.receive_key.assert_not_called()

    def test_set_player_manager(self):
        """Test setting the player manager.

        Expected: player_manager property should return the set manager.
        Failure: Player manager not stored correctly.

        Note: This test requires Raspberry Pi hardware modules (spidev).
        The actual functionality works correctly on the target platform.
        """
        from universalchess.controllers.local import LocalController

        mock_game_manager = MagicMock()
        controller = LocalController(mock_game_manager)

        mock_player_manager = MagicMock()
        mock_player_manager.white_player = MagicMock()
        mock_player_manager.white_player.name = "Human"
        mock_player_manager.black_player = MagicMock()
        mock_player_manager.black_player.name = "Engine"

        # Mock players to not be LichessPlayer instances
        mock_player_manager.white_player.__class__ = type("HumanPlayer", (), {})
        mock_player_manager.black_player.__class__ = type("EnginePlayer", (), {})

        try:
            controller.set_player_manager(mock_player_manager)
            assert controller.player_manager is mock_player_manager
        except ModuleNotFoundError as e:
            if "spidev" in str(e) or "RPi" in str(e):
                self.skipTest("Requires Raspberry Pi hardware modules")

    def test_local_controller_has_no_lichess_property(self):
        """LocalController must not name a player plugin.

        Why: is_lichess was isinstance LichessPlayer with no production
        callers. Rebuild vs in-place is requires_rebuild_on_new_game.

        Failure: is_lichess is back, so the controller still special-cases
        Lichess instead of the remote-session capability.
        """
        from universalchess.controllers.local import LocalController

        assert not hasattr(LocalController, "is_lichess")
        controller = LocalController(MagicMock())
        assert not hasattr(controller, "is_lichess")

    def test_new_game_requests_move_when_rebuild_not_required(self):
        """An engine/human board-reset still starts the next game in place.

        Why: EVENT_NEW_GAME must keep requesting a move after on_new_game for
        local opponents; a player still attached to an external game skips that.

        How the regression manifests: request_current_player_move is not called,
        so an engine game after a board-reset never asks White to move.
        """
        from universalchess.controllers.local import LocalController
        from universalchess.managers.events import EVENT_NEW_GAME

        controller = LocalController(MagicMock())
        controller._player_manager = MagicMock()
        controller._player_manager.requires_rebuild_on_new_game = False
        controller.request_current_player_move = MagicMock()
        controller._check_assistant_suggestion = MagicMock()

        controller._on_game_event(EVENT_NEW_GAME)

        controller._player_manager.on_new_game.assert_called_once()
        controller.request_current_player_move.assert_called_once()

    def test_new_game_with_remote_does_not_request_in_place_move(self):
        """Board-reset during remote play must not request a move from the old stream.

        Why: EVENT_NEW_GAME always called request_current_player_move after
        on_new_game. For engines that starts the next game in place; for a
        player still on a remote game, a move request would be against that
        abandoned game while the local board is at start.

        How the regression manifests: request_current_player_move is called.
        """
        from universalchess.controllers.local import LocalController
        from universalchess.managers.events import EVENT_NEW_GAME

        controller = LocalController(MagicMock())
        controller._player_manager = MagicMock()
        controller._player_manager.requires_rebuild_on_new_game = True
        controller.request_current_player_move = MagicMock()
        controller._check_assistant_suggestion = MagicMock()

        controller._on_game_event(EVENT_NEW_GAME)

        controller._player_manager.on_new_game.assert_called_once()
        controller.request_current_player_move.assert_not_called()


class TestRemoteController(unittest.TestCase):
    """Test cases for RemoteController."""

    def test_init_creates_inactive_controller(self):
        """Test that RemoteController starts inactive.

        Expected: is_active should be False after initialization.
        Failure: Controller starts in wrong state.
        """
        from universalchess.controllers.remote import RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        assert controller.is_active is False

    def test_start_activates_controller_and_creates_emulators(self):
        """Test that start() activates and creates emulators.

        Expected: is_active should be True after start().
        Failure: Controller doesn't initialize properly.
        """
        from universalchess.controllers.remote import RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        # Mock _create_emulators to avoid actual emulator imports
        with patch.object(controller, "_create_emulators"):
            controller.start()

            assert controller.is_active is True

    def test_stop_deactivates_controller(self):
        """Test that stop() deactivates the controller.

        Expected: is_active should be False after stop().
        Failure: Controller doesn't deactivate properly.
        """
        from universalchess.controllers.remote import RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        with patch.object(controller, "_create_emulators"):
            controller.start()

        controller.stop()

        assert controller.is_active is False

    def test_client_type_unknown_initially(self):
        """Test that client_type is unknown before protocol detection.

        Expected: client_type should be 'unknown' initially.
        Failure: Wrong initial client type.
        """
        from universalchess.controllers.remote import CLIENT_UNKNOWN, RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        assert controller.client_type == CLIENT_UNKNOWN

    def test_is_protocol_detected_false_initially(self):
        """Test that is_protocol_detected is False initially.

        Expected: No protocol should be detected before data arrives.
        Failure: Protocol detection state wrong.
        """
        from universalchess.controllers.remote import RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        assert controller.is_protocol_detected is False

    def test_set_client_type_hint(self):
        """Test setting client type hint.

        Expected: Hint should be stored for protocol detection priority.
        Failure: Hint not stored correctly.
        """
        from universalchess.controllers.remote import CLIENT_MILLENNIUM, RemoteController

        mock_game_manager = MagicMock()
        controller = RemoteController(mock_game_manager)

        controller.set_client_type_hint(CLIENT_MILLENNIUM)

        assert controller._client_type_hint == CLIENT_MILLENNIUM


class TestControllerManager(unittest.TestCase):
    """Test cases for ControllerManager."""

    def test_init_no_controllers(self):
        """Test that ControllerManager starts with no controllers.

        Expected: Both local and remote controllers should be None initially.
        Failure: Controllers created prematurely.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        assert manager.local_controller is None
        assert manager.remote_controller is None
        assert manager.active_controller is None

    def test_create_local_controller(self):
        """Test creating a local controller.

        Expected: local_controller should be set after creation.
        Failure: Controller not created correctly.
        """
        from universalchess.controllers.local import LocalController
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        controller = manager.create_local_controller()

        assert controller is not None
        assert isinstance(controller, LocalController)
        assert manager.local_controller is controller

    def test_create_remote_controller(self):
        """Test creating a remote controller.

        Expected: remote_controller should be set after creation.
        Failure: Controller not created correctly.
        """
        from universalchess.controllers.manager import ControllerManager
        from universalchess.controllers.remote import RemoteController

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        mock_send_callback = MagicMock()
        controller = manager.create_remote_controller(mock_send_callback)

        assert controller is not None
        assert isinstance(controller, RemoteController)
        assert manager.remote_controller is controller

    def test_activate_local(self):
        """Test activating the local controller.

        Expected: local controller should become active.
        Failure: Controller activation failed.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        manager.create_local_controller()
        manager.activate_local()

        assert manager.is_local_active is True
        assert manager.is_remote_active is False

    def test_activate_remote(self):
        """Test activating the remote controller.

        Expected: remote controller should become active.
        Failure: Controller activation failed.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        remote = manager.create_remote_controller()
        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        assert manager.is_remote_active is True
        assert manager.is_local_active is False

    def test_switching_stops_previous_controller(self):
        """Test that switching controllers stops the previous one.

        Expected: Previous controller should be stopped when new one activates.
        Failure: Multiple controllers active simultaneously.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        local = manager.create_local_controller()
        remote = manager.create_remote_controller()

        manager.activate_local()
        assert local.is_active is True

        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        # Local should now be inactive
        assert local.is_active is False

    def test_on_field_event_routes_to_active(self):
        """Test that field events route to active controller.

        Expected: Event should be sent to active controller's on_field_event.
        Failure: Events not routed correctly.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        manager.create_local_controller()
        manager.activate_local()

        manager.on_field_event(0, 12, 1.5)

        # Field event should have been routed to game manager via local controller
        mock_game_manager.receive_field.assert_called_with(0, 12, 1.5)

    def test_on_key_event_routes_to_active(self):
        """Test that key events route to active controller.

        Expected: Event should be sent to active controller's on_key_event.
        Failure: Events not routed correctly.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        manager.create_local_controller()
        manager.activate_local()

        mock_key = MagicMock()
        manager.on_key_event(mock_key)

        # Key event should have been routed to game manager via local controller
        mock_game_manager.receive_key.assert_called_with(mock_key)

    def test_deactivate_all(self):
        """Test deactivating all controllers.

        Expected: No controller should be active after deactivate_all.
        Failure: Controllers still active after deactivation.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        local = manager.create_local_controller()
        manager.activate_local()
        assert manager.is_local_active is True

        manager.deactivate_all()

        assert manager.active_controller is None
        assert local.is_active is False

    def test_on_controller_change_callback(self):
        """Test that controller change callback is called.

        Expected: Callback should be called with is_remote flag.
        Failure: Callback not invoked on controller change.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        callback = MagicMock()
        manager.set_on_controller_change(callback)

        manager.create_local_controller()
        manager.activate_local()

        callback.assert_called_once_with(False)  # False = not remote

        callback.reset_mock()

        remote = manager.create_remote_controller()
        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        callback.assert_called_once_with(True)  # True = remote


class TestControllerManagerBluetoothHandling(unittest.TestCase):
    """Test cases for ControllerManager Bluetooth handling."""

    def test_on_bluetooth_disconnected_activates_local(self):
        """Test that Bluetooth disconnect reactivates local controller.

        Expected: Local controller should be activated on BT disconnect.
        Failure: Local controller not reactivated after BT disconnect.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)

        manager.create_local_controller()
        remote = manager.create_remote_controller()

        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        assert manager.is_remote_active is True

        with patch.object(remote, "_create_emulators"):
            manager.on_bluetooth_disconnected()

        assert manager.is_local_active is True
        assert manager.is_remote_active is False

    def test_a_connection_alone_does_not_start_remote_app_session(self):
        """A client that has not spoken a board protocol must not silence the board.

        Why: the board activates the remote controller as soon as a BLE or
        RFCOMM client connects, before any bytes arrive. The engine swap waits
        for a recognised protocol, so a session started here would leave the
        engine playing with no correction, no LEDs, and a frozen clock for a
        client that never turns out to be a chess app.

        How the regression manifests: set_remote_app_session(True) appears in
        the game manager's calls after activate_remote alone.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)
        remote = manager.create_remote_controller()
        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        assert call(True) not in mock_game_manager.set_remote_app_session.call_args_list

    def test_protocol_detection_starts_remote_app_session_and_notifies_the_listener(self):
        """Recognising Millennium, Pegasus, or Chessnut is what hands the board to the app.

        Why: that is the point where ProtocolManager swaps the engine out, so
        the board stops refereeing at the same moment the app takes the game.
        The caller's own detection callback must still fire, or the engine
        swap never happens.

        How the regression manifests: set_remote_app_session is never called
        with True, or the listener does not receive the client type.
        """
        from universalchess.controllers.manager import ControllerManager
        from universalchess.managers.protocol import ProtocolManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)
        detected = []
        remote = manager.create_remote_controller(protocol_detected_callback=detected.append)
        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()

        for client_type in (
            ProtocolManager.CLIENT_MILLENNIUM,
            ProtocolManager.CLIENT_PEGASUS,
            ProtocolManager.CLIENT_CHESSNUT,
        ):
            with self.subTest(client_type=client_type):
                mock_game_manager.set_remote_app_session.reset_mock()
                remote._set_detected_protocol(client_type)
                mock_game_manager.set_remote_app_session.assert_called_once_with(True)
                assert detected[-1] == client_type

    def test_disconnect_clears_remote_session_before_requesting_move(self):
        """Disconnect must end the shadow session before asking the engine to move.

        Why: request_move while the session is still on would compute an engine
        reply with correction/LEDs still suppressed, and if the Human
        "Pegasus" player is still seated the engine never thinks at all.

        How the regression manifests: set_remote_app_session(False) is missing,
        or it is recorded after request_move in the call log.
        """
        from universalchess.controllers.manager import ControllerManager

        mock_game_manager = MagicMock()
        manager = ControllerManager(mock_game_manager)
        local = manager.create_local_controller()
        remote = manager.create_remote_controller()
        order = []
        mock_game_manager.set_remote_app_session.side_effect = lambda active: order.append(
            ("session", active)
        )
        local.request_current_player_move = lambda: order.append("request_move")

        with patch.object(remote, "_create_emulators"):
            manager.activate_remote()
            manager.on_bluetooth_disconnected()

        assert ("session", False) in order
        assert order.index(("session", False)) < order.index("request_move")


class TestControllerManagerProtocolDetection(unittest.TestCase):
    """Bytes from a client that connected while the local controller plays."""

    UNRECOGNISED_BYTE = 0xFF
    EMPTY_PAYLOAD_LENGTH = 0
    SESSION_STARTED = True

    def setUp(self):
        # A Chessnut INIT packet is detected on its second byte and sends no reply.
        self.chessnut_init_packet = (CMD_INIT, self.EMPTY_PAYLOAD_LENGTH)
        self.client_chessnut = ProtocolManager.CLIENT_CHESSNUT
        self.game_manager = MagicMock()
        self.detected = []
        self.manager = ControllerManager(self.game_manager)
        self.manager.create_local_controller()
        self.remote = self.manager.create_remote_controller(
            protocol_detected_callback=self.detected.append
        )
        self.remote.set_client_type_hint(self.client_chessnut)
        self.manager.activate_local()

    def _send_chessnut_init(self):
        for byte_value in self.chessnut_init_packet:
            self.manager.receive_bluetooth_data(byte_value)

    def test_a_held_hand_over_detects_the_app_but_keeps_the_board_until_released(self):
        """While the board asks whether the app may end the game, the app waits.

        Why: an app that connected mid-game was handed the game as soon as its
        protocol was recognised, while the question was still on screen, so a
        move played and taken back before answering reached HIARCS. Detection
        still runs, so the app's handshake is answered, but the session, the
        seat swap and the remote controller wait for the answer.

        How the regression manifests: the remote is active, the session is
        started, or the app is seated before release; or after release the
        remote is not active, or the session or seat swap is skipped or doubled.
        """
        self.manager.hold_remote()

        self._send_chessnut_init()

        assert self.remote.is_protocol_detected is True
        assert self.manager.is_remote_held is True
        assert self.manager.is_local_active is True
        assert self.manager.is_remote_active is False
        self.game_manager.set_remote_app_session.assert_not_called()
        assert self.detected == []

        self.manager.activate_remote()

        assert self.manager.is_remote_held is False
        assert self.manager.is_remote_active is True
        self.game_manager.set_remote_app_session.assert_called_once_with(self.SESSION_STARTED)
        assert self.detected == [self.client_chessnut]

    def test_an_app_that_leaves_during_the_question_does_not_hold_the_next_one(self):
        """A disconnect ends the hold, so the next app is handed the board.

        Why: the hold belongs to the app the question was about. Kept past its
        disconnect, the next app to connect would be recognised and never get
        the board, with no question on screen to release it.

        How the regression manifests: the manager still reports the hold after
        the disconnect (so a late answer hands the game to the app that left),
        or a recognised packet afterwards leaves the local controller active.
        """
        self.manager.hold_remote()
        self.manager.on_bluetooth_disconnected()

        assert self.manager.is_remote_held is False

        self._send_chessnut_init()

        assert self.manager.is_remote_active is True
        assert self.detected == [self.client_chessnut]

    def test_protocol_packet_activates_remote(self):
        """A recognised packet hands the game to the app.

        Why: the inactive remote must still parse bytes for detection, or an
        app that connects mid-game is never recognised.

        How the regression manifests: the completing byte reports unparsed and
        the local controller stays active.
        """
        *leading, completing = self.chessnut_init_packet
        for byte_value in leading:
            assert self.manager.receive_bluetooth_data(byte_value) is False
        assert self.manager.is_local_active is True

        assert self.manager.receive_bluetooth_data(completing) is True

        assert self.manager.is_remote_active is True
        assert self.manager.is_local_active is False
        assert self.remote.client_type == self.client_chessnut

    def test_unrecognised_byte_leaves_remote_inactive(self):
        """A byte no emulator recognises must not take the game from the board.

        Why: detection runs without activating the remote; activating it for
        noise would stop the local controller refereeing.

        How the regression manifests: the remote reports active, or the local
        controller is no longer active.
        """
        assert self.manager.receive_bluetooth_data(self.UNRECOGNISED_BYTE) is False

        assert self.manager.is_remote_active is False
        assert self.manager.is_local_active is True
        assert self.remote.is_protocol_detected is False


if __name__ == "__main__":
    unittest.main()
