# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the web Lichess lobby endpoints.

GET /api/lichess/ongoing and /challenges list the same rows as the board lobby.
POST /api/lichess/start forwards lichess_start to the board. Auth is required.
The Lichess client is faked so these tests never hit the network.
"""

import configparser
import importlib
import json
import sys
from types import SimpleNamespace

import pytest
import requests
from berserk import exceptions as berserk_exceptions

from universalchess.players.lichess.hosts import HOST_DEV, HOST_ORG
from universalchess.tests.webapp_fixture import configure_for_testing

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

from PIL import Image

_orig_image_open = Image.open
Image.open = lambda *_a, **_k: Image.new("RGBA", (8, 8))
try:
    if "universalchess.web.app" in sys.modules:
        webapp = importlib.reload(sys.modules["universalchess.web.app"])
    else:
        import universalchess.web.app as webapp
finally:
    Image.open = _orig_image_open

from universalchess.board.settings import Settings  # noqa: E402

LOBBY_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
ONGOING_RESPONSE = {
    "games": [
        {
            "id": "g1",
            "opponent": "Bob",
            "rating": 1500,
            "color": "white",
            "fen": LOBBY_FEN,
            "lastMove": "e2e4",
            "isMyTurn": False,
        },
    ]
}
CHALLENGES_RESPONSE = {
    "challenges": [
        {"id": "c1", "direction": "in", "name": "Ann", "rating": 1400},
        {"id": "c2", "direction": "out", "name": "Bo", "rating": 1600},
    ]
}
LOBBY_RESPONSES = {
    "/api/lichess/ongoing": ONGOING_RESPONSE,
    "/api/lichess/challenges": CHALLENGES_RESPONSE,
}

DEFAULT_ACCOUNT_ID = f"{HOST_ORG}:alice"
DEFAULT_ACCOUNT_TOKEN = "lip_alice"  # noqa: S105 # nosec B105 - test fixture, not a secret
BOUND_ACCOUNT_ID = f"{HOST_DEV}:bob"
BOUND_ACCOUNT_TOKEN = "lip_bob"  # noqa: S105 # nosec B105 - test fixture, not a secret
GAME_SECTION = "game"


@pytest.fixture
def client(monkeypatch):
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    return webapp.app.test_client()


class _FakeGames:
    def get_ongoing(self, **_kwargs):
        return [
            {
                "gameId": "g1",
                "opponent": {"username": "Bob", "rating": 1500},
                "color": "white",
                "fen": LOBBY_FEN,
                "lastMove": "e2e4",
                "isMyTurn": False,
            }
        ]


class _FakeChallenges:
    def get_mine(self):
        return {
            "in": [{"id": "c1", "challenger": {"name": "Ann", "rating": 1400}}],
            "out": [{"id": "c2", "destUser": {"name": "Bo", "rating": 1600}}],
        }


class _FakeAccount:
    def get(self):
        return {"username": "alice"}


class _FakeConnection:
    """Stands in for LichessConnection, counting the close the endpoint owes."""

    def __init__(self):
        self.client = SimpleNamespace(
            account=_FakeAccount(), games=_FakeGames(), challenges=_FakeChallenges()
        )
        self.closes = 0

    def close(self) -> int:
        self.closes += 1
        return 0


_opened_connections = []


def _fake_ok_client(_account_id, _log):
    connection = _FakeConnection()
    _opened_connections.append(connection)
    return connection, "alice", None


@pytest.fixture
def lichess_connections(monkeypatch):
    """Serve the lobby endpoints a fake connection and expose the ones opened."""
    _opened_connections.clear()
    monkeypatch.setattr(
        "universalchess.players.lichess.lobby.lichess_connection_for_account",
        _fake_ok_client,
    )
    return _opened_connections


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    """Point Settings at a writable temp centaur.ini with empty defaults."""
    cfg = tmp_path / "centaur.ini"
    defcfg = tmp_path / "defaults.ini"
    defcfg.write_text("")
    monkeypatch.setattr(Settings, "configfile", str(cfg))
    monkeypatch.setattr(Settings, "defconfigfile", str(defcfg))
    return cfg


def _write_config(cfg, sections: dict) -> None:
    parser = configparser.ConfigParser()
    parser.read_dict(sections)
    with open(cfg, "w", encoding="utf-8") as handle:
        parser.write(handle)


def _credential_section(account_id: str, token: str) -> dict:
    host_id, username = account_id.split(":", 1)
    return {
        f"account:lichess:{account_id}": {
            "api_token": token,
            "host": host_id,
            "username": username,
        }
    }


def _two_credentials() -> dict:
    """org:alice (the default, since org sorts first) and dev:bob."""
    return {
        **_credential_section(DEFAULT_ACCOUNT_ID, DEFAULT_ACCOUNT_TOKEN),
        **_credential_section(BOUND_ACCOUNT_ID, BOUND_ACCOUNT_TOKEN),
    }


@pytest.fixture
def lichess_network(monkeypatch):
    """Fake only the HTTP boundary and record each (token, host_id) it opened.

    The account lookup between the route and this boundary stays real, so a
    route that hands it the wrong settings shape fails here.
    """
    opened = []

    def fake_create_lichess_connection(token, host_id):
        connection = _FakeConnection()
        opened.append((token, host_id, connection))
        return connection

    monkeypatch.setattr(
        "universalchess.players.lichess.match.create_lichess_connection",
        fake_create_lichess_connection,
    )
    return opened


@pytest.mark.usefixtures("lichess_connections")
def test_ongoing_returns_summaries(client):
    """GET /api/lichess/ongoing must return the board lobby's game rows.

    Why: the web list posts each id as a join. How a regression manifests: the
    payload shape changes, or Lichess is contacted (this fake would not be used).
    """
    resp = client.get("/api/lichess/ongoing")
    assert resp.status_code == 200
    assert json.loads(resp.data) == ONGOING_RESPONSE


@pytest.mark.usefixtures("lichess_connections")
def test_challenges_returns_incoming_then_outgoing(client):
    """GET /api/lichess/challenges must return IN then OUT summaries.

    Why: selecting a row posts direction+id. Regression: order flips or a field
    is renamed so the web card cannot start the join.
    """
    resp = client.get("/api/lichess/challenges")
    assert resp.status_code == 200
    assert json.loads(resp.data) == CHALLENGES_RESPONSE


@pytest.mark.parametrize("endpoint", ["/api/lichess/ongoing", "/api/lichess/challenges"])
def test_lobby_endpoints_close_the_connection_they_opened(client, lichess_connections, endpoint):
    """Each request must release its Lichess connection before responding.

    The lobby cards poll these endpoints, so a connection left to the garbage
    collector means an idle socket to lichess.org per poll. A regression
    manifests as closes staying at 0 while the response still looks correct.
    """
    assert client.get(endpoint).status_code == 200

    assert [connection.closes for connection in lichess_connections] == [1]


# Each lobby endpoint and the fake-client method it calls.
LOBBY_CALLS = [
    pytest.param("/api/lichess/ongoing", _FakeGames, "get_ongoing", id="ongoing"),
    pytest.param("/api/lichess/challenges", _FakeChallenges, "get_mine", id="challenges"),
]

# What berserk raises when Lichess cannot answer: every requests failure is wrapped
# in ApiError, and a body that is not JSON fails to decode with a ValueError.
LICHESS_UNREACHABLE = [
    pytest.param(
        lambda: berserk_exceptions.ApiError(requests.ConnectionError("lichess is down")),
        id="network",
    ),
    pytest.param(lambda: ValueError("Expecting value: line 1 column 1 (char 0)"), id="bad-body"),
]


@pytest.mark.parametrize("make_error", LICHESS_UNREACHABLE)
@pytest.mark.parametrize(("endpoint", "fake_cls", "method"), LOBBY_CALLS)
def test_a_lichess_failure_is_502_and_still_closes_the_connection(
    client, lichess_connections, monkeypatch, endpoint, fake_cls, method, make_error
):
    """Lichess being unreachable is 502 fetch_failed, and the connection is released.

    Lichess being unreachable is exactly when polling retries most, so the
    error path is where leaked connections would accumulate fastest. A
    regression manifests as a status other than 502, or closes staying at 0.
    """

    def _unreachable(_self, **_kwargs):
        raise make_error()

    monkeypatch.setattr(fake_cls, method, _unreachable)

    resp = client.get(endpoint)

    assert resp.status_code == 502
    assert json.loads(resp.data)["error"] == "fetch_failed"
    assert [connection.closes for connection in lichess_connections] == [1]


class LobbyDefectError(TypeError):
    """Stands in for a programming error in the lobby request, not an outage."""


@pytest.mark.parametrize(("endpoint", "fake_cls", "method"), LOBBY_CALLS)
def test_a_defect_is_not_reported_as_lichess_unreachable(
    client, lichess_connections, monkeypatch, endpoint, fake_cls, method
):
    """A bug in the request raises instead of answering 502 fetch_failed.

    Why: a blanket handler told the web card Lichess was down -- offering Retry
    -- for any error, logging one line with no traceback. How the regression
    manifests: a 502 response instead of the exception. The connection is
    still released.
    """

    def _defect(_self, **_kwargs):
        raise LobbyDefectError

    monkeypatch.setattr(fake_cls, method, _defect)

    with pytest.raises(LobbyDefectError):
        client.get(endpoint)
    assert [connection.closes for connection in lichess_connections] == [1]


def test_ongoing_no_token_is_409(client, monkeypatch):
    """No credential must be 409 with error no_token, not an empty success.

    Why: an empty games list looks like "this account has none" and hides that
    Accounts still needs a token. How a regression manifests: 200 with games [].
    """
    monkeypatch.setattr(
        "universalchess.players.lichess.lobby.lichess_connection_for_account",
        lambda _account_id, _log: (None, None, "no_token"),
    )
    resp = client.get("/api/lichess/ongoing")
    assert resp.status_code == 409
    body = json.loads(resp.data)
    assert body["error"] == "no_token"
    assert body["games"] == []


@pytest.mark.parametrize("endpoint", sorted(LOBBY_RESPONSES))
@pytest.mark.parametrize(
    ("lobby_account", "expected_token", "expected_host"),
    [
        (BOUND_ACCOUNT_ID, BOUND_ACCOUNT_TOKEN, HOST_DEV),
        ("", DEFAULT_ACCOUNT_TOKEN, HOST_ORG),
    ],
    ids=["bound_account", "default_account"],
)
def test_lobby_lists_authenticate_as_the_lobby_account(
    client, config_file, lichess_network, endpoint, lobby_account, expected_token, expected_host
):
    """The web lists must ask Lichess as the account chosen in the lobby.

    Why this test exists: the lobby account moved from the player slots to
    ``[game] lichess_account``, but the web routes kept building a slots-only
    settings object, so every request raised AttributeError before reaching
    Lichess and the web lobby never listed a challenge or an ongoing game while
    the board listed both. Every other test here fakes the account lookup, which
    is how that went unnoticed; this one keeps it real and fakes only the HTTP
    session.

    Bound ``dev:bob`` and empty (Default, which is ``org:alice``) differ in both
    token and host, so the recorded connection shows which account was used.

    How a regression manifests: a 500 (the settings shape and the lookup have
    drifted apart again), the default account's token or host on the bound case
    (the stored pick is not read), or no connection opened at all.
    """
    _write_config(
        config_file,
        {**_two_credentials(), GAME_SECTION: {"lichess_account": lobby_account}},
    )

    resp = client.get(endpoint)

    assert resp.status_code == 200
    assert json.loads(resp.data) == LOBBY_RESPONSES[endpoint]
    assert [(token, host_id) for token, host_id, _ in lichess_network] == [
        (expected_token, expected_host)
    ]
    assert [connection.closes for _, _, connection in lichess_network] == [1]


@pytest.mark.parametrize("endpoint", sorted(LOBBY_RESPONSES))
def test_listing_the_lobby_does_not_rewrite_the_config(
    client, config_file, lichess_network, endpoint
):
    """A list request must read the lobby account without migrating settings.

    Why this test exists: loading the board's full settings also adopts a legacy
    slot account into ``[game]`` and rewrites ``type=lichess`` slots to human,
    writing centaur.ini each time. The web lobby lists on every visit, so it
    must only read; the board performs that migration when it loads.

    The seeded config is the pre-lobby layout those migrations act on: a
    Lichess player slot carrying an account and no ``lichess_account`` key.

    How a regression manifests: centaur.ini differs after the GET (a
    ``lichess_account`` key added, or PlayerTwo's type changed to human).
    """
    _write_config(
        config_file,
        {
            **_two_credentials(),
            GAME_SECTION: {},
            "PlayerTwo": {"type": "lichess", "account": BOUND_ACCOUNT_ID},
        },
    )
    before = config_file.read_text(encoding="utf-8")

    resp = client.get(endpoint)

    assert resp.status_code == 200
    assert len(lichess_network) == 1
    assert config_file.read_text(encoding="utf-8") == before


def test_start_new_forwards_lichess_start(client, monkeypatch):
    """POST /api/lichess/start mode=new must send lichess_start to the board.

    Why: New Game on the web card must take the lobby path, not /api/board/new-game
    (that ignores ongoing/challenge ids). Regression: wrong command name or mode.
    """
    sent = []
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.send_board_command",
        lambda command, params=None: (
            (sent.append((command, params)) if command != "reset_inactivity" else None) or True
        ),
    )
    resp = client.post(
        "/api/lichess/start",
        data=json.dumps({"mode": "new"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert json.loads(resp.data)["success"] is True
    assert sent == [
        (
            "lichess_start",
            {
                "mode": "new",
                "game_id": "",
                "challenge_id": "",
                "challenge_direction": "in",
            },
        )
    ]


def test_start_ongoing_forwards_game_id(client, monkeypatch):
    """Ongoing start must include the selected game id in the board command.

    How a regression manifests: game_id dropped, so the board seeks instead.
    """
    sent = []
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.send_board_command",
        lambda command, params=None: (
            (sent.append((command, params)) if command != "reset_inactivity" else None) or True
        ),
    )
    resp = client.post(
        "/api/lichess/start",
        data=json.dumps({"mode": "ongoing", "game_id": "g1"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert sent[0][1]["mode"] == "ongoing"
    assert sent[0][1]["game_id"] == "g1"


def test_start_ongoing_without_game_id_is_400(client, monkeypatch):
    """Ongoing without a game id must not reach the board.

    Why: an empty game_id would seek. How a regression manifests: 200 and a
    lichess_start command with game_id "".
    """
    sent = []
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.send_board_command",
        lambda command, params=None: (
            (sent.append((command, params)) if command != "reset_inactivity" else None) or True
        ),
    )
    resp = client.post(
        "/api/lichess/start",
        data=json.dumps({"mode": "ongoing"}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert sent == []


def test_start_reports_board_not_running(client, monkeypatch):
    """When the board is not listening, start must report 503.

    send_board_command returns False if the main process isn't running; the UI
    needs a distinct failure so it does not claim the seek started.
    """
    monkeypatch.setattr(
        "universalchess.services.game_broadcast.send_board_command",
        lambda _command, _params=None: False,
    )
    resp = client.post(
        "/api/lichess/start",
        data=json.dumps({"mode": "new"}),
        content_type="application/json",
    )
    assert resp.status_code == 503
    assert json.loads(resp.data)["success"] is False


def test_lichess_lobby_endpoints_require_auth(monkeypatch):
    """Unauthenticated lobby GETs and start must be 401.

    These talk to Lichess with the stored token and start games on the board.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    unauth = webapp.app.test_client()
    assert unauth.get("/api/lichess/ongoing").status_code == 401
    assert unauth.get("/api/lichess/challenges").status_code == 401
    assert (
        unauth.post(
            "/api/lichess/start",
            data=json.dumps({"mode": "new"}),
            content_type="application/json",
        ).status_code
        == 401
    )
