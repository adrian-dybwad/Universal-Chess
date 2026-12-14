# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Lichess player handles failures from Lichess and from its own code.

A Lichess call fails for reasons outside the program -- the network drops, the
server refuses -- and the player reports that and goes on. A defect in the
player, or in a callback it was given, is logged with its traceback or raised
to the caller, and is never reported as a network failure.

The player is started through its public ``start()`` with a fake berserk
client injected as its connection, and observed through its public methods,
its callbacks, and the log.
"""

import logging
import threading
import time

import chess
import pytest
import requests

pytest.importorskip("berserk.exceptions")

from universalchess.i18n import t
from universalchess.players.base import PlayerState
from universalchess.players.lichess import player as player_module
from universalchess.players.lichess.accounts import add_lichess_credential
from universalchess.players.lichess.hosts import HOST_ORG
from universalchess.players.lichess.player import (
    LichessGameMode,
    LichessPlayer,
    LichessPlayerConfig,
)
from universalchess.services.account_store import ResolvedIdentity
from universalchess.tests.lichess_errors import (
    UNREACHABLE_MESSAGE,
    lichess_cloudflare_challenge,
    lichess_refusal,
    lichess_unreachable,
)
from universalchess.tests.log_records import records_carrying

WAIT_SECONDS = 3.0
POLL_SECONDS = 0.01
GAME_ID = "g1"
LOCAL_USERNAME = "Alice"
START_MILLIS = 600_000
CORRESPONDENCE_DAYS = 3
SEEK_URL = "https://lichess.org/api/board/seek"


def _game_state(moves: str = "", status: str = "started", winner: str | None = None) -> dict:
    state = {
        "type": "gameState",
        "moves": moves,
        "wtime": START_MILLIS,
        "btime": START_MILLIS,
        "winc": 0,
        "binc": 0,
        "status": status,
    }
    if winner is not None:
        state["winner"] = winner
    return state


def _game_full(moves: str = "") -> dict:
    """The first stream event: the local account (Alice) sits White."""
    return {
        "type": "gameFull",
        "id": GAME_ID,
        "speed": "rapid",
        "white": {"id": LOCAL_USERNAME.lower(), "name": LOCAL_USERNAME, "rating": 1500},
        "black": {"id": "bob", "name": "Bob", "rating": 1600},
        "clock": {"initial": START_MILLIS, "increment": 0},
        "state": _game_state(moves),
    }


class GameDefectError(RuntimeError):
    """Stands in for a programming error in the player or a callback."""


def _raise(error):
    def raiser(*_args, **_kwargs):
        raise error

    return raiser


class _GameStream:
    """Yields ``events``; then, unless released, stays open; then ends with ``end_error``."""

    def __init__(self, events=(), *, end_error=None, stay_open=False):
        self.events = list(events)
        self.end_error = end_error
        self.release = threading.Event()
        if not stay_open:
            self.release.set()
        self.finished = threading.Event()

    def __iter__(self):
        try:
            yield from self.events
            self.release.wait(WAIT_SECONDS)
            if self.end_error is not None:
                raise self.end_error
        finally:
            self.finished.set()


class _Api:
    """A berserk API group that records calls; ``errors`` maps a method name to what it raises."""

    def __init__(self):
        self.calls = []
        self.errors = {}

    def _call(self, name, *args, result=None):
        self.calls.append((name, args))
        error = self.errors.get(name)
        if error is not None:
            raise error
        return result


class _Account(_Api):
    def get(self):
        return self._call("get", result={"username": LOCAL_USERNAME})


class _Games(_Api):
    def get_ongoing(self, count):
        return self._call("get_ongoing", count, result=[])


class _Board(_Api):
    def __init__(self, game_stream):
        super().__init__()
        self.game_stream = game_stream

    def stream_game_state(self, game_id):
        self._call("stream_game_state", game_id)
        return iter(self.game_stream)

    def stream_incoming_events(self):
        return self._call("stream_incoming_events", result=iter(()))

    def seek(self, *args, **_kwargs):
        return self._call("seek", *args)

    def make_move(self, game_id, move):
        return self._call("make_move", game_id, move)

    def resign_game(self, game_id):
        return self._call("resign_game", game_id)

    def abort_game(self, game_id):
        return self._call("abort_game", game_id)

    def offer_draw(self, game_id):
        return self._call("offer_draw", game_id)

    def decline_draw(self, game_id):
        return self._call("decline_draw", game_id)

    def handle_takeback_offer(self, game_id, accept):
        return self._call("handle_takeback_offer", game_id, accept)

    def post_message(self, game_id, text, spectator=False):  # noqa: FBT002 - berserk's signature
        return self._call("post_message", game_id, text, spectator)


class _Client:
    def __init__(self, game_stream):
        self.account = _Account()
        self.board = _Board(game_stream)
        self.games = _Games()
        self.challenges = _Api()


class _Session:
    """The connection's HTTP session; ``post`` answers with ``response``."""

    def __init__(self, response=None):
        self.response = response
        self.posts = []

    def post(self, url, data=None):
        self.posts.append((url, data))
        return self.response


class _Connection:
    def __init__(self, client, session):
        self.client = client
        self.session = session

    def close(self):
        self.client.board.game_stream.release.set()
        return 0


def _http_response(status_code: int) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.reason = "Bad Request"
    response.url = SEEK_URL
    return response


def _wait_until(predicate):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(POLL_SECONDS)
    return predicate()


@pytest.fixture
def lichess_account(config_files):  # noqa: ARG001 - keeps the account in tmp_path
    """Alice's lichess.org account, saved the way the app saves one."""
    result = add_lichess_credential(
        {"api_token": "lip_alice", "host": HOST_ORG},
        resolver=lambda _fields: ResolvedIdentity(identity=LOCAL_USERNAME),
    )
    assert result.account is not None, result


@pytest.fixture
def make_player(lichess_account):  # noqa: ARG001 - the account start() authenticates with
    """Build Lichess players on a fake connection; every one is stopped afterwards."""
    players = []

    def build(*, stream=None, session=None, connect=None, **config):
        client = _Client(stream if stream is not None else _GameStream())
        connection = _Connection(client, session)
        player = LichessPlayer(
            LichessPlayerConfig(name="Lichess", **config),
            connect=connect or (lambda _token, _host_id: connection),
        )
        players.append(player)
        return player, client

    yield build
    for player in players:
        player.stop()


def _ongoing(make_player, events, **kwargs):
    return make_player(
        stream=_GameStream(events, **kwargs), mode=LichessGameMode.ONGOING, game_id=GAME_ID
    )


@pytest.fixture
def connected(make_player):
    """A player in a live game: started, READY, its game stream open."""
    player, client = _ongoing(make_player, [_game_full()], stay_open=True)
    ready = threading.Event()
    player.set_ready_callback(ready.set)
    assert player.start()
    assert ready.wait(WAIT_SECONDS), "the game never became ready"
    return player, client


GAME_ACTIONS = [
    pytest.param(lambda player: player.on_resign(chess.WHITE), "resign_game", id="resign"),
    pytest.param(lambda player: player.on_draw_offer(), "offer_draw", id="offer-draw"),
    pytest.param(lambda player: player.accept_draw(), "offer_draw", id="accept-draw"),
    pytest.param(lambda player: player.decline_draw(), "decline_draw", id="decline-draw"),
    pytest.param(
        lambda player: player.accept_takeback(), "handle_takeback_offer", id="accept-takeback"
    ),
    pytest.param(
        lambda player: player.decline_takeback(), "handle_takeback_offer", id="decline-takeback"
    ),
    pytest.param(lambda player: player.abort_game(), "abort_game", id="abort"),
]


@pytest.mark.parametrize(("action", "api_method"), GAME_ACTIONS)
def test_lichess_failing_a_game_action_is_a_warning(connected, action, api_method, caplog):
    """A resign, draw, takeback, or abort that Lichess cannot take is a warning.

    Why: these were logged at error, the level kept for defects, although the
    network or the server is what failed. How the regression manifests: an
    error record appears, or the warning is missing, or it carries a traceback.
    """
    player, client = connected
    client.board.errors[api_method] = lichess_unreachable()

    with caplog.at_level(logging.WARNING):
        action(player)

    warnings = [r for r in caplog.records if UNREACHABLE_MESSAGE in r.getMessage()]
    assert [r.levelno for r in warnings] == [logging.WARNING]
    assert warnings[0].exc_info is None
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize(("action", "api_method"), GAME_ACTIONS)
def test_a_defect_in_a_game_action_raises(connected, action, api_method):
    """A defect while sending a game action reaches the caller.

    Why: every exception was logged as a failed request, so a programming
    error read like Lichess being down. How the regression manifests: the
    call returns normally.
    """
    player, client = connected
    defect = GameDefectError("action bug")
    client.board.errors[api_method] = defect

    with pytest.raises(GameDefectError) as raised:
        action(player)
    assert raised.value is defect


def test_a_defect_posting_a_move_raises_without_a_retry(connected, monkeypatch):
    """A defect while posting the local move raises at once.

    Why: the retry loop caught every exception and tried twice more, so a
    defect was retried as a network drop and then reported as one. How the
    regression manifests: no exception, and three ``make_move`` calls.
    """
    monkeypatch.setattr(player_module, "MOVE_RETRY_DELAY_SECONDS", 0)
    player, client = connected
    defect = GameDefectError("move bug")
    client.board.errors["make_move"] = defect
    board = chess.Board()
    move = chess.Move.from_uci("e2e4")
    board.push(move)

    with pytest.raises(GameDefectError):
        player.on_move_made(move, board)
    assert [name for name, _args in client.board.calls if name == "make_move"] == ["make_move"]


def test_a_defect_handling_one_stream_event_is_logged_and_the_stream_goes_on(make_player, caplog):
    """A callback that raises on one event does not stop the next from being handled.

    Why: the clock update caught every exception as a warning with no
    traceback. How the regression manifests: no record carries the defect's
    exc_info, the second event's clock never arrives, or the player is in error.
    """
    player, _client = _ongoing(make_player, [_game_full(), _game_state("e2e4")])
    defect = GameDefectError("clock bug")
    clocks = []

    def clock(white, black, ticking=None):
        clocks.append((white, black, ticking))
        if len(clocks) == 1:
            raise defect

    player.bind_remote_session(clock_callback=clock)
    assert player.start()
    assert _wait_until(lambda: len(clocks) == 2), clocks

    assert len(records_carrying(caplog, defect)) == 1
    assert player.state == PlayerState.READY


def test_a_type_error_in_the_clock_callback_is_not_retried_with_two_arguments(make_player, caplog):
    """A TypeError raised inside the clock callback is a defect, not an old signature.

    Why: the update retried any TypeError without the ticking side, so a bug
    inside the callback applied the same clock twice. How the regression
    manifests: the callback runs twice for one event.
    """
    stream = _GameStream([_game_full()])
    player, _client = make_player(stream=stream, mode=LichessGameMode.ONGOING, game_id=GAME_ID)
    defect = TypeError("clock bug")
    clocks = []

    def clock(white, black, ticking=None):
        clocks.append((white, black, ticking))
        raise defect

    player.bind_remote_session(clock_callback=clock)
    assert player.start()
    assert stream.finished.wait(WAIT_SECONDS)
    assert _wait_until(lambda: records_carrying(caplog, defect))

    assert clocks == [(START_MILLIS // 1000, START_MILLIS // 1000, "white")]


def test_a_dropped_game_stream_puts_the_player_in_error_without_a_traceback(make_player, caplog):
    """A game stream that Lichess or the network ends is reported, not traced.

    Why: guards the expected-failure path while defects get tracebacks. How
    the regression manifests: the player is not in error, or the record
    carries a traceback a network drop does not need.
    """
    error = lichess_unreachable()
    player, _client = _ongoing(make_player, [_game_full()], end_error=error)

    assert player.start()
    assert _wait_until(lambda: player.state == PlayerState.ERROR)

    dropped = [r for r in caplog.records if UNREACHABLE_MESSAGE in r.getMessage()]
    assert len(dropped) == 1
    assert dropped[0].exc_info is None


def test_a_defect_reading_the_game_stream_is_logged_with_its_traceback(make_player, caplog):
    """A defect that ends the game stream is logged with its traceback.

    Why: the stream thread logged every exception as one "Stream error" line.
    How the regression manifests: no record carries the defect's exc_info, or
    the player is not in error.
    """
    defect = GameDefectError("stream bug")
    player, _client = _ongoing(make_player, [_game_full()], end_error=defect)

    assert player.start()
    assert _wait_until(lambda: player.state == PlayerState.ERROR)

    assert len(records_carrying(caplog, defect)) == 1


def test_a_failing_game_connected_callback_is_logged_and_the_game_becomes_ready(
    make_player, caplog
):
    """The game-connected callback raising still lets the game become READY.

    How the regression manifests: no record carries the defect's exc_info
    (it was a warning without one), or READY is never reached.
    """
    player, _client = _ongoing(make_player, [_game_full()], stay_open=True)
    defect = GameDefectError("splash bug")
    player.set_on_game_connected(_raise(defect))
    ready = threading.Event()
    player.set_ready_callback(ready.set)

    assert player.start()
    assert ready.wait(WAIT_SECONDS)

    assert len(records_carrying(caplog, defect)) == 1


@pytest.mark.usefixtures("mock_controller")
def test_a_failing_game_over_callback_is_logged_and_the_player_stops(make_player, caplog):
    """The game-over callback raising still stops the player.

    How the regression manifests: no record carries the defect's exc_info
    (it was one error line), or the player never reaches STOPPED.
    """
    resigned = _game_state(status="resign", winner="white")
    player, _client = _ongoing(make_player, [_game_full(), resigned])
    defect = GameDefectError("result bug")
    player.set_game_over_callback(_raise(defect))

    assert player.start()
    assert _wait_until(lambda: player.state == PlayerState.STOPPED)

    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_showing_the_opponents_move_is_not_reported_as_an_invalid_move(
    make_player, caplog
):
    """The indicated-move callback raising is a defect, not a bad move from Lichess.

    Why: parsing the move and showing it shared one handler, so a bug in the
    game's handling was logged as "Invalid move from Lichess". How the regression
    manifests: that message appears, or no record carries the defect's exc_info.
    """
    player, _client = _ongoing(make_player, [_game_full("e2e4"), _game_state("e2e4 e7e5")])
    defect = GameDefectError("game bug")
    player.set_indicated_move_callback(_raise(defect))

    assert player.start()
    assert _wait_until(lambda: records_carrying(caplog, defect))

    assert [r for r in caplog.records if "Invalid move" in r.getMessage()] == []


def test_a_correspondence_seek_that_lichess_rejects_puts_the_player_in_error(make_player):
    """An error status answering the correspondence seek is a failed seek.

    Why: the seek POST's status was never checked, so a rejected seek left the
    board on "Finding opponent..." with nothing listed on Lichess. How the
    regression manifests: the player never reaches ERROR.
    """
    session = _Session(_http_response(400))
    player, _client = make_player(
        session=session, mode=LichessGameMode.NEW, days=CORRESPONDENCE_DAYS
    )

    assert player.start()
    assert _wait_until(lambda: player.state == PlayerState.ERROR)
    assert len(session.posts) == 1


def test_a_defect_posting_the_seek_is_logged_and_puts_the_player_in_error(make_player, caplog):
    """A defect in the seek thread is logged with its traceback.

    How the regression manifests: no record carries the defect's exc_info
    (it was one "Seek failed" line), or the player is not in error.
    """
    player, client = make_player(mode=LichessGameMode.NEW)
    defect = GameDefectError("seek bug")
    client.board.errors["seek"] = defect

    assert player.start()
    assert _wait_until(lambda: player.state == PlayerState.ERROR)

    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_in_the_incoming_event_stream_is_logged_with_its_traceback(make_player, caplog):
    """A defect that ends the incoming-event stream is logged with its traceback.

    How the regression manifests: no record carries the defect's exc_info (it
    was an "Event stream ended" warning).
    """
    player, client = make_player(mode=LichessGameMode.ATTACH)
    defect = GameDefectError("event bug")
    client.board.errors["stream_incoming_events"] = defect

    assert player.start()

    assert _wait_until(lambda: len(records_carrying(caplog, defect)) == 1)


AUTHENTICATION_FAILURES = [
    pytest.param(
        lambda: lichess_refusal(401, "Unauthorized"), "lichess.error.token_invalid", id="token"
    ),
    pytest.param(lichess_unreachable, "lichess.error.unreachable", id="unreachable"),
    pytest.param(
        lambda: lichess_refusal(503, "Service Unavailable"),
        "lichess.error.start_failed",
        id="server-error",
    ),
    pytest.param(lichess_cloudflare_challenge, "lichess.error.unreachable", id="cloudflare"),
]


@pytest.mark.parametrize(("failure", "message_key"), AUTHENTICATION_FAILURES)
def test_lichess_failing_authentication_names_why(make_player, failure, message_key):
    """A failed account lookup puts the player in error, naming what failed.

    Why: every failure was reported as an invalid token, a network outage
    included. How the regression manifests: start() raises or returns True, or
    the error message blames the token for a failure Lichess never judged.
    """
    player, client = make_player(mode=LichessGameMode.ONGOING, game_id=GAME_ID)
    client.account.errors["get"] = failure()

    assert player.start() is False
    assert (player.state, player.error_message) == (PlayerState.ERROR, t(message_key))


@pytest.mark.parametrize(
    "break_start",
    [
        pytest.param(
            lambda client, defect: client.account.errors.__setitem__("get", defect),
            id="authenticating",
        ),
        pytest.param(None, id="connecting"),
    ],
)
def test_a_defect_starting_the_player_raises(make_player, break_start):
    """A defect while connecting or authenticating reaches the caller of start().

    Why: start() reported any exception as an invalid token or an API client
    failure. How the regression manifests: start() returns False.
    """
    defect = GameDefectError("start bug")
    connect = _raise(defect) if break_start is None else None
    player, client = make_player(mode=LichessGameMode.ONGOING, game_id=GAME_ID, connect=connect)
    if break_start is not None:
        break_start(client, defect)

    with pytest.raises(GameDefectError) as raised:
        player.start()
    assert raised.value is defect
