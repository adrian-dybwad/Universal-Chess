# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for what happens when a chess app connects, over either transport.

A phone app reaches the board over BLE (as one of the emulated boards) or over
classic RFCOMM. What the board must do is the same either way, but the handlers
were written twice -- the BLE pair at module level, the RFCOMM pair nested inside
main() -- and had drifted in four places, each of which is asserted below for both
transports:

* RFCOMM did not snapshot the menu position, so suspending the game it started
  reopened the top of the main menu instead of the submenu the user was in.
* RFCOMM never activated the remote controller when the app arrived while a game
  was still being built, leaving the board playing locally against a connected app.
* RFCOMM never told the controller the app had gone, leaving it routing moves to a
  dead link after the phone disconnected.
* BLE never recorded the link in the live Bluetooth status, so a connected BLE app
  showed as "not connected" on the board and the web, and the advertising state
  could not report that advertising had paused because a client was connected.

Every test runs for both transports. That is the point: a difference between them
is now a failure rather than something to notice by reading two copies.
"""

import logging
import threading
from typing import NamedTuple

import chess
import pytest

from universalchess.app.app_services import AppServices
from universalchess.app.board_app import _on_client_connected, _on_client_disconnected
from universalchess.app.pending_work import PendingWork
from universalchess.app.session import Session
from universalchess.managers.bluetooth_status_state import (
    TRANSPORT_BLE,
    TRANSPORT_RFCOMM,
    BluetoothStatusState,
)
from universalchess.menus.client_connected_confirm import CANCEL_KEY, NEW_GAME_KEY
from universalchess.state.chess_game import get_chess_game, reset_chess_game

FIRST_MOVE = "e2e4"


class Client(NamedTuple):
    """A connecting app: its transport, emulated board, and how the board names it.

    BLE names the emulated board it is speaking as; RFCOMM has no emulator and is
    named by its transport in the log and the queued request.
    """

    transport: str
    emulator: str | None
    label: str


CLIENTS = [
    Client(TRANSPORT_BLE, "millennium", "millennium"),
    Client(TRANSPORT_RFCOMM, None, "rfcomm"),
]
CLIENT_IDS = [client.transport for client in CLIENTS]


HOLD = "hold"
HAND_OVER = "hand_over"
NEW_GAME = "new_game"


class FakeController:
    """The controller manager; ``order`` records holds and hand-overs."""

    def __init__(self, order):
        self.order = order
        self.held = False
        self.remote_activated = False
        self.told_disconnected = False

    @property
    def is_remote_held(self):
        return self.held

    def hold_remote(self):
        self.held = True
        self.order.append(HOLD)

    def activate_remote(self):
        self.held = False
        self.remote_activated = True
        self.order.append(HAND_OVER)

    def on_bluetooth_disconnected(self):
        self.held = False
        self.told_disconnected = True


class FakeProtocol:
    """The protocol manager; ``order`` records new games."""

    def __init__(self, order):
        self.order = order
        self.app_connected = False
        self.app_disconnected = False
        self.new_games_started = 0
        # Set when the in-game confirmation's answer hands the app over; the
        # dialog waits for that answer on its own thread.
        self.answered = threading.Event()

    def on_app_connected(self):
        self.app_connected = True
        self.answered.set()

    def on_app_disconnected(self):
        self.app_disconnected = True

    def start_new_game(self):
        self.new_games_started += 1
        self.order.append(NEW_GAME)


DIALOG_ANSWER_TIMEOUT_SECONDS = 5


class _FakeGameDisplay:
    """The game display, asked the in-game confirmation; it records the app and answers ``answer``.

    The question itself is tested on the DisplayManager in
    ``test_client_connected_confirm_overlay``.
    """

    def __init__(self, *, answer):
        self.answer = answer
        self.asked_about = []

    def show_client_connected_confirm(self, emulator, on_result):
        self.asked_about.append(emulator)
        on_result(self.answer)


class _UnansweredGameDisplay:
    """The game display with the in-game confirmation still up; ``answer`` gives the reply later."""

    def __init__(self):
        self._on_result = None
        self.menu_pause_resumes = 0

    def show_client_connected_confirm(self, _emulator, on_result):
        self._on_result = on_result

    def answer(self, result):
        self._on_result(result)

    def resume_clock_after_menu(self):
        self.menu_pause_resumes += 1


class FakeMenuManager:
    def __init__(self, active_widget=None):
        self.active_widget = active_widget
        self.cancelled_with = None

    def cancel_selection(self, reason):
        self.cancelled_with = reason


@pytest.fixture
def board(monkeypatch):
    """The application module with its game, session and menu replaced by fakes.

    Patched on the module because the handlers read these as module globals; the
    routing itself is what is under test, not how the globals are reached.
    """
    from universalchess.app import board_app

    order = []
    controller = FakeController(order)
    protocol = FakeProtocol(order)
    status = BluetoothStatusState(broadcast=lambda *_a, **_k: None)

    session = Session()
    monkeypatch.setattr(board_app, "_session", session)
    monkeypatch.setattr(board_app, "_pending", PendingWork())
    monkeypatch.setattr(board_app, "_services", AppServices(menu_manager=FakeMenuManager()))
    monkeypatch.setattr(board_app._game, "controller", controller)
    monkeypatch.setattr(board_app._game, "protocol", protocol)
    monkeypatch.setattr(
        "universalchess.managers.bluetooth_status_state.get_bluetooth_status_state",
        lambda: status,
    )

    board_app.controller = controller
    board_app.protocol = protocol
    board_app.order = order
    board_app.status = status
    board_app.session = session
    reset_chess_game()
    yield board_app
    reset_chess_game()


def _enter_a_game_with_a_move_played(board):
    """Put the board in a game that has something to pause: one move played."""
    board.session.enter_game()
    get_chess_game().push_move(chess.Move.from_uci(FIRST_MOVE))


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestAClientConnectingWhileAMenuIsOpen:
    def test_the_menu_position_is_snapshotted_before_the_game_starts(
        self, board, monkeypatch, client
    ):
        # The RFCOMM omission. The snapshot has to be taken here, while the menu
        # stack is still standing: cancelling the selection unwinds it and clears
        # the live navigation, so a later suspend has nothing to reopen and drops
        # the user at the top of the main menu.
        captured = []
        monkeypatch.setattr(board, "_capture_menu_for_resume", lambda: captured.append(True))
        board._services.menu_manager.active_widget = object()

        board._on_client_connected(client.transport, emulator=client.emulator)

        assert captured == [True]

    def test_the_open_menu_is_cancelled_to_start_the_game(self, board, monkeypatch, client):
        # How the game actually starts from a menu: the blocking menu call returns
        # this sentinel, which the main loop reads as "enter the game".
        monkeypatch.setattr(board, "_capture_menu_for_resume", lambda: None)
        board._services.menu_manager.active_widget = object()

        board._on_client_connected(client.transport, emulator=client.emulator)

        assert board._services.menu_manager.cancelled_with == "CLIENT_CONNECTED"

    def test_a_connection_between_menus_is_left_for_the_main_loop(self, board, client):
        # With no menu widget on screen there is no selection to cancel, so the
        # request is queued and the loop enters the game on its next pass. The label
        # is carried so the log names the transport that arrived.
        board._services.menu_manager.active_widget = None

        board._on_client_connected(client.transport, emulator=client.emulator)

        request = board._pending.ble_client.take()
        assert request is not None
        assert request.payload == client.label


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestAClientConnectingDuringAGame:
    def test_the_dialog_names_the_app_and_defaults_to_keeping_the_game(
        self, board, monkeypatch, client
    ):
        # A game in progress is not thrown away silently: the game display asks
        # about the app that connected, and Cancel keeps the game and hands the app
        # the board. How a regression manifests: the display is not asked, is asked
        # about another app, or the game is torn down or never handed over.
        display = _FakeGameDisplay(answer="cancel")
        monkeypatch.setattr("universalchess.app.board_app._game.display", display)
        torn_down = []
        monkeypatch.setattr(board, "_cleanup_game", lambda: torn_down.append(True))
        _enter_a_game_with_a_move_played(board)

        board._on_client_connected(client.transport, emulator=client.emulator)

        assert board.protocol.answered.wait(timeout=DIALOG_ANSWER_TIMEOUT_SECONDS)
        assert display.asked_about == [client.emulator]
        assert torn_down == []
        assert board.controller.remote_activated

    def test_a_new_game_starts_in_place_so_the_app_keeps_its_session(
        self, board, monkeypatch, client
    ):
        # Choosing the new game tore the game down and built another, whose
        # controller had new emulators that never saw the app's handshake. The
        # app, already past it, waited for reports the board never sent: on the
        # board a Millennium session went silent and Black went back to the
        # engine. The new game starts in place, as one does when the pieces are
        # set to the start during a session, after the hand-over: the app hears
        # of the new game only once it has the board. How a regression
        # manifests: the game is torn down or rebuilt, no new game is started,
        # it starts before the hand-over, or the protocol is not handed the app.
        display = _FakeGameDisplay(answer=NEW_GAME_KEY)
        monkeypatch.setattr("universalchess.app.board_app._game.display", display)
        torn_down = []
        rebuilt = []
        monkeypatch.setattr(board, "_cleanup_game", lambda: torn_down.append(True))
        monkeypatch.setattr(board, "_start_game_mode", lambda *_a, **_k: rebuilt.append(True))
        _enter_a_game_with_a_move_played(board)

        _on_client_connected(client.transport, emulator=client.emulator)

        assert board.protocol.answered.wait(timeout=DIALOG_ANSWER_TIMEOUT_SECONDS)
        assert torn_down == []
        assert rebuilt == []
        assert board.order == [HOLD, HAND_OVER, NEW_GAME]
        assert board.protocol.app_connected

    def test_the_controller_is_held_behind_the_dialog(self, board, monkeypatch, client):
        # The handover waits for the answer. Recognising the app's protocol
        # handed it the game while the question was up, so a move played and
        # taken back before answering reached HIARCS; the controller is held
        # until the answer. How a regression manifests: no hold, or a hand-over
        # before the answer.
        monkeypatch.setattr(board, "_show_ble_connection_confirm", lambda _client: None)
        _enter_a_game_with_a_move_played(board)

        _on_client_connected(client.transport, emulator=client.emulator)

        assert board.order == [HOLD]

    @pytest.mark.parametrize("answer", [NEW_GAME_KEY, CANCEL_KEY])
    def test_an_answer_after_the_app_left_keeps_the_game(self, board, monkeypatch, client, answer):
        # The question can outlive the app it asks about. Answering it then
        # handed the game to the app that had gone, which stopped the local
        # controller, so the engine never moved again; New Game also paused a
        # game for nobody. A late answer keeps the game on the board and
        # resumes the clock the question paused. How a regression manifests: a
        # hand-over, a new game, the protocol told an app connected after the
        # disconnect, or the clock left paused.
        display = _UnansweredGameDisplay()
        monkeypatch.setattr("universalchess.app.board_app._game.display", display)
        _enter_a_game_with_a_move_played(board)
        _on_client_connected(client.transport, emulator=client.emulator)
        _on_client_disconnected()

        display.answer(answer)

        assert board.order == [HOLD]
        assert board.protocol.app_connected is False
        assert board.controller.told_disconnected
        assert display.menu_pause_resumes == 1

    def test_with_no_display_the_app_gets_the_board_and_the_game_is_kept(
        self, board, monkeypatch, client
    ):
        # The confirmation is drawn on the game display. With no display there is
        # no one to ask, and the dialog was skipped with nothing in its place, so
        # the app was never handed the board. Cancel's outcome is the one taken:
        # the game is kept and the app drives it. How a regression manifests: the
        # controller and protocol are never told, or the game is torn down.
        monkeypatch.setattr("universalchess.app.board_app._game.display", None)
        torn_down = []
        monkeypatch.setattr(board, "_cleanup_game", lambda: torn_down.append(True))
        _enter_a_game_with_a_move_played(board)

        _on_client_connected(client.transport, emulator=client.emulator)

        assert board.controller.remote_activated
        assert board.protocol.app_connected
        assert torn_down == []


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestAClientConnectingAtTheStartOfAGame:
    def test_with_no_move_played_the_app_gets_the_board_without_a_question(
        self, board, monkeypatch, client
    ):
        # A game with no move played has nothing to pause, yet the board asked
        # "New Game (pause current)" over the start position, and answering it
        # paused an empty game. The app is handed the board directly. How a
        # regression manifests: the display is asked, a new game is started, or
        # the controller and protocol are not told.
        display = _FakeGameDisplay(answer=NEW_GAME_KEY)
        monkeypatch.setattr("universalchess.app.board_app._game.display", display)
        board.session.enter_game()

        _on_client_connected(client.transport, emulator=client.emulator)

        assert display.asked_about == []
        assert board.order == [HAND_OVER]
        assert board.protocol.app_connected


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestAClientConnectingWhileAGameIsBeingBuilt:
    def test_the_board_hands_control_to_the_app(self, board, client):
        # The second RFCOMM omission. This is the window after the game screen is up
        # but before its protocol exists. Without activate_remote the board keeps
        # driving itself, so the connected app sees a board that ignores it.
        board._session.enter_game()
        board._game.protocol = None

        board._on_client_connected(client.transport, emulator=client.emulator)

        assert board.controller.remote_activated


def _connect_with_no_menu_open(board, client):
    board._services.menu_manager.active_widget = None
    board._on_client_connected(client.transport, emulator=client.emulator)


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestAClientDisconnecting:
    def test_the_controller_is_told_so_the_board_plays_locally_again(self, board, client):
        # The third RFCOMM omission, and the one a user would notice: left in remote
        # mode, the board goes on routing moves to a link that is gone, so pieces
        # moved on the board do nothing.
        _connect_with_no_menu_open(board, client)

        board._on_client_disconnected()

        assert board.controller.told_disconnected

    def test_the_protocol_is_told_the_app_has_gone(self, board, client):
        # Its counterpart, which both handlers already did. Asserted so the unified
        # handler cannot lose it while gaining the line above.
        _connect_with_no_menu_open(board, client)

        board._on_client_disconnected()

        assert board.protocol.app_disconnected

    def test_the_engine_is_restored_before_local_play_resumes(self, board, client):
        # request_move used to run while the Human "Pegasus" player was still
        # seated, so the restored engine never thought on disconnect. Protocol
        # restore must happen first; the controller then asks for the move.
        _connect_with_no_menu_open(board, client)
        order = []
        board.protocol.on_app_disconnected = lambda: order.append("protocol")
        board.controller.on_bluetooth_disconnected = lambda: order.append("controller")

        board._on_client_disconnected()

        assert order == ["protocol", "controller"]


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestTheLiveBluetoothStatus:
    def test_the_link_is_recorded_with_its_transport(self, board, client):
        # The BLE omission. Nothing recorded a BLE link, so a connected BLE app read
        # as disconnected on the board and the web, and the advertising state could
        # not report that advertising had paused for a connected client -- it is
        # derived from this transport field.
        board._services.menu_manager.active_widget = None

        board._on_client_connected(client.transport, emulator=client.emulator)

        snapshot = board.status.to_dict()
        assert snapshot["connected"]
        assert snapshot["transport"] == client.transport
        assert snapshot["emulator"] == client.emulator
        assert snapshot["connected_since"] is not None

    def test_the_link_is_cleared_when_the_app_goes(self, board, client):
        # A stale link left behind shows a phone still connected after it has gone,
        # and keeps the advertising state reporting "paused" while it advertises.
        _connect_with_no_menu_open(board, client)

        board._on_client_disconnected()

        snapshot = board.status.to_dict()
        assert not snapshot["connected"]
        assert snapshot["transport"] is None
        assert snapshot["emulator"] is None


@pytest.mark.parametrize("client", CLIENTS, ids=CLIENT_IDS)
class TestABrokenStatusEngineIsNotFatal:
    def test_a_failing_status_record_still_connects_the_client(
        self, board, monkeypatch, client, caplog
    ):
        # Status is for display only. A fault there must not cost the user their
        # connection, which is what an unguarded call would do -- the exception
        # would propagate into the transport's callback thread and kill it. The
        # status state contains its own send failures, so the fault is a defect
        # and is logged with its traceback; it was one debug line, which the
        # error assertions catch.
        error = RuntimeError("status engine unavailable")

        def explode():
            raise error

        monkeypatch.setattr(
            "universalchess.managers.bluetooth_status_state.get_bluetooth_status_state",
            explode,
        )
        board._services.menu_manager.active_widget = None

        board._on_client_connected(client.transport, emulator=client.emulator)

        request = board._pending.ble_client.take()
        assert request is not None
        assert request.payload == client.label
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1
        assert errors[0].exc_info[1] is error
