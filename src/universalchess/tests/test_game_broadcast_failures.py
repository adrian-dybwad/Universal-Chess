# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Failure handling of the game and settings Unix-socket IPC.

The publishers treat a subscriber that is not listening as a normal outcome and
return False. Everything else is classified: a value that cannot be serialised is
the caller's bug and raises, a malformed incoming datagram is skipped with a
warning, and a failing callback or socket setup is logged with its traceback so
it reads as a defect, not as the other process being down.
"""

import json
import logging
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from universalchess.services import game_broadcast
from universalchess.services.game_broadcast import (
    GameBroadcaster,
    GameState,
    GameSubscriber,
    SettingsPublisher,
    SettingsSubscriber,
)

SOCKET_NAME = "ipc.sock"
RECEIVE_TIMEOUT_SECONDS = 2.0
PLACEMENT = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"

# (publisher class, call, the payload the subscriber must receive). The game-state
# payload is checked by the fields the call sets; the rest are GameState defaults.
PUBLISHER_MESSAGES = [
    pytest.param(
        GameBroadcaster,
        lambda pub: pub.broadcast(GameState(fen=PLACEMENT, last_move="e2e4")),
        {"type": "game_state", "fen": PLACEMENT, "last_move": "e2e4"},
        id="game_state",
    ),
    pytest.param(
        GameBroadcaster,
        lambda pub: pub.broadcast_event("epaper_changed", {"mtime": 1.5}),
        {"type": "epaper_changed", "mtime": 1.5},
        id="event",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.notify_settings_changed(),
        {"type": "settings_changed"},
        id="settings_changed",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.send_board_command("setup_position", {"fen": PLACEMENT}),
        {"type": "board_command", "command": "setup_position", "fen": PLACEMENT},
        id="board_command",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.request_game_state(),
        {"type": "request_game_state"},
        id="request_game_state",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.request_bt_status(),
        {"type": "request_bt_status"},
        id="request_bt_status",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.request_battery_status(),
        {"type": "request_battery_status"},
        id="request_battery_status",
    ),
    pytest.param(
        SettingsPublisher,
        lambda pub: pub.request_clock_status(),
        {"type": "request_clock_status"},
        id="request_clock_status",
    ),
]


@pytest.fixture
def socket_path(monkeypatch):
    """Point both IPC sockets at one short path that does not exist yet."""
    directory = Path(tempfile.mkdtemp(prefix="uc-ipc-", dir="/tmp"))  # noqa: S108 - AF_UNIX path length limit
    path = directory / SOCKET_NAME
    monkeypatch.setattr(game_broadcast, "get_socket_path", lambda: path)
    monkeypatch.setattr(game_broadcast, "get_settings_socket_path", lambda: path)
    yield path
    shutil.rmtree(directory)


def _bind(path: Path) -> socket.socket:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    listener.bind(str(path))
    listener.settimeout(RECEIVE_TIMEOUT_SECONDS)
    return listener


def _leave_stale_socket_file(path: Path) -> None:
    """Leave a socket file with no process bound to it, as a crashed subscriber does."""
    _bind(path).close()


@pytest.mark.parametrize(("publisher_cls", "send", "_expected"), PUBLISHER_MESSAGES)
@pytest.mark.parametrize("absent", ["missing", "stale"])
def test_publisher_returns_false_when_no_subscriber_is_listening(
    socket_path, publisher_cls, send, _expected, absent
):
    """A subscriber that is not running is reported as False, not raised.

    Why: the board and web services start and restart independently, so every
    send must tolerate the other side being down -- with the socket file absent,
    or left behind by a subscriber that died. How the regression manifests: the
    call raises FileNotFoundError or ConnectionRefusedError, or returns True.
    """
    if absent == "stale":
        _leave_stale_socket_file(socket_path)
    publisher = publisher_cls()

    assert send(publisher) is False


@pytest.mark.parametrize(("publisher_cls", "send", "expected"), PUBLISHER_MESSAGES)
def test_publisher_delivers_each_message_to_a_listening_subscriber(
    socket_path, publisher_cls, send, expected
):
    """Each publisher method puts exactly its message on the socket.

    Why: all eight sends share one path to the socket; a mistake there drops or
    garbles every message type at once. How the regression manifests: the call
    returns False, the receive times out, or a field is missing or wrong.
    """
    listener = _bind(socket_path)
    try:
        publisher = publisher_cls()

        assert send(publisher) is True
        received = json.loads(listener.recv(65536))
    finally:
        listener.close()

    assert {key: received.get(key) for key in expected} == expected
    if expected["type"] != "game_state":
        assert received == expected


def test_unserialisable_command_parameter_raises(socket_path):
    """A parameter JSON cannot encode is the caller's bug and must raise.

    Why: reporting it as False made it indistinguishable from the board being
    offline, so the route answered 503 "Board not running" for a programming
    error. How the regression manifests: the call returns False instead of
    raising TypeError.
    """
    listener = _bind(socket_path)
    try:
        with pytest.raises(TypeError):
            SettingsPublisher().send_board_command("setup_position", {"when": object()})
    finally:
        listener.close()


class _FakeRecvSocket:
    """Yields preset datagrams once, then behaves like an idle (timeout) socket."""

    def __init__(self, datagrams):
        self._datagrams = list(datagrams)

    def recvfrom(self, _bufsize):
        if self._datagrams:
            return self._datagrams.pop(0), None
        raise TimeoutError

    def close(self):
        pass


def _run_receive_loop(subscriber, datagrams):
    """Run the real receive loop over ``datagrams``; a callback must stop it."""
    fake = _FakeRecvSocket(datagrams)
    subscriber._ensure_socket = lambda: setattr(subscriber, "_socket", fake)
    subscriber._running = True
    subscriber._receive_loop()


def _encode(message: dict) -> bytes:
    return json.dumps(message).encode("utf-8")


def _game_state_message() -> dict:
    return json.loads(GameState(fen=PLACEMENT).to_json())


def _register_settings(subscriber, message_type, callback):
    adders = {
        "settings_changed": subscriber.add_callback,
        "request_game_state": subscriber.add_request_callback,
        "request_bt_status": subscriber.add_bt_status_request_callback,
        "request_battery_status": subscriber.add_battery_status_request_callback,
        "request_clock_status": subscriber.add_clock_status_request_callback,
        "board_command": subscriber.add_command_callback,
    }
    adders[message_type](callback)


SETTINGS_MESSAGE_TYPES = [
    "settings_changed",
    "request_game_state",
    "request_bt_status",
    "request_battery_status",
    "request_clock_status",
    "board_command",
]


class CallbackDefectError(RuntimeError):
    """Stands in for a bug inside a registered callback."""


def _failing_callback(*_args):
    raise CallbackDefectError


def _defect_records(caplog):
    return [r for r in caplog.records if r.exc_info and r.exc_info[0] is CallbackDefectError]


@pytest.mark.parametrize("message_type", SETTINGS_MESSAGE_TYPES)
def test_failing_settings_callback_is_logged_with_traceback_and_others_still_run(
    caplog, message_type
):
    """A callback that raises is a logged defect, and the next callback still runs.

    Why: the main process applies web commands and settings through these
    callbacks; a bug in one was logged as a bare message with no traceback,
    which reads like an IPC hiccup. How the regression manifests: no ERROR
    record carries the exception, or the second callback never runs and the
    loop never stops.
    """
    subscriber = SettingsSubscriber()
    delivered = []

    def stop_after_delivery(*args):
        delivered.append(args)
        subscriber._running = False

    _register_settings(subscriber, message_type, _failing_callback)
    _register_settings(subscriber, message_type, stop_after_delivery)
    message = {"type": message_type, "command": "abort_game"}

    with caplog.at_level(logging.DEBUG):
        _run_receive_loop(subscriber, [_encode(message)])

    assert len(delivered) == 1
    records = _defect_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR


@pytest.mark.parametrize("register", ["add_callback", "add_raw_callback"])
def test_failing_game_callback_is_logged_with_traceback_and_others_still_run(caplog, register):
    """The web's game-state callbacks follow the same rule as the settings ones.

    Why: these feed every live-board SSE client; a bug in one must be visible as
    a defect without starving the others. How the regression manifests: no
    ERROR record carries the exception, or the second callback never runs.
    """
    subscriber = GameSubscriber()
    delivered = []

    def stop_after_delivery(arg):
        delivered.append(arg)
        subscriber._running = False

    getattr(subscriber, register)(_failing_callback)
    getattr(subscriber, register)(stop_after_delivery)

    with caplog.at_level(logging.DEBUG):
        _run_receive_loop(subscriber, [_encode(_game_state_message())])

    assert len(delivered) == 1
    records = _defect_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR


# Datagrams another process could send that are not a valid message. Each must
# be skipped; none is a defect in this process.
MALFORMED_DATAGRAMS = [
    pytest.param(b"not json", id="not-json"),
    pytest.param(b"[1, 2]", id="json-not-an-object"),
    pytest.param(b"\xff\xfe\xfa", id="not-utf8"),
    pytest.param(
        _encode({**_game_state_message(), "field_from_a_newer_version": 1}),
        id="game-state-unknown-field",
    ),
    pytest.param(_encode({"type": "game_state"}), id="game-state-missing-fen"),
]


@pytest.mark.parametrize("malformed", MALFORMED_DATAGRAMS)
def test_malformed_datagram_is_skipped_with_a_warning(caplog, malformed):
    """A datagram that is not a valid message is skipped and the loop carries on.

    Why: the socket is the boundary with another process, so a bad message is
    input to validate, not a fault here. It was reported at ERROR level, the
    same as a real failure, and paused the loop. How the regression manifests:
    the record is ERROR rather than one WARNING, or the valid message after it
    is not delivered.
    """
    subscriber = GameSubscriber()
    delivered = []

    def stop_after_delivery(state):
        delivered.append(state)
        subscriber._running = False

    subscriber.add_callback(stop_after_delivery)

    with caplog.at_level(logging.DEBUG):
        _run_receive_loop(subscriber, [malformed, _encode(_game_state_message())])

    assert [state.fen for state in delivered] == [PLACEMENT]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("subscriber_cls", [GameSubscriber, SettingsSubscriber])
def test_socket_setup_failure_is_logged_with_traceback_and_stops_the_loop(caplog, subscriber_cls):
    """A subscriber that cannot bind its socket says why, with the traceback.

    Why: without the socket the live board or the web commands stop working
    entirely, so the cause must be in the log. How the regression manifests:
    the ERROR record has no exception info, or the loop keeps running.
    """
    subscriber = subscriber_cls()

    def refuse():
        raise PermissionError(13, "Permission denied", "/run/universalchess")

    subscriber._ensure_socket = refuse
    subscriber._running = True

    with caplog.at_level(logging.DEBUG):
        subscriber._receive_loop()

    assert subscriber._running is False
    records = [r for r in caplog.records if r.exc_info and r.exc_info[0] is PermissionError]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
