# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the two token-authenticating entry points of the lobby.

resolve_lichess_identity is the only place the account store touches the network:
it authenticates a not-yet-saved Lichess token and returns the username the
account is keyed on. get_lichess_connection does the same for a stored token and
hands the caller the connection to use. Both open an HTTP session, so both are
tested here against one fake: the berserk client is the external boundary and is
faked via sys.modules so these tests exercise the real classification logic
(success vs the distinct error codes) without any network call.
"""

import sys
import types
from unittest.mock import MagicMock

import pytest

berserk_exceptions = pytest.importorskip("berserk.exceptions")

from universalchess.i18n import t  # noqa: E402
from universalchess.players.lichess.api_errors import is_cloudflare_challenge  # noqa: E402
from universalchess.players.lichess.lobby import (  # noqa: E402
    get_lichess_connection,
    resolve_lichess_identity,
)
from universalchess.tests.lichess_errors import (  # noqa: E402
    lichess_cloudflare_challenge,
    lichess_refusal,
    lichess_unreachable,
)


class SignInDefectError(RuntimeError):
    """Stands in for a programming error while signing in."""


@pytest.fixture
def fake_berserk(monkeypatch):
    """Install a controllable fake ``berserk`` module.

    Returns a setter so each test decides what ``client.account.get()`` yields or
    raises, mirroring berserk's real surface (TokenSession + Client.account.get).
    """
    state = {"username": "MagnusC", "raises": None, "sessions": []}

    class FakeAccount:
        def get(self):
            if state["raises"] is not None:
                raise state["raises"]
            return {"username": state["username"]}

    class FakeTokenSession:
        """A class, not a lambda: the plugin subclasses TokenSession to make its
        streams abortable, which a factory function cannot support."""

        def __init__(self, token):
            self.token = token
            self.closed = False
            state["sessions"].append(self)

        def close(self):
            self.closed = True

    class FakeClient:
        def __init__(self, session=None, **_kwargs):
            self.session = session
            self.account = FakeAccount()

    module = types.ModuleType("berserk")
    module.TokenSession = FakeTokenSession
    module.Client = FakeClient
    module.exceptions = berserk_exceptions
    monkeypatch.setitem(sys.modules, "berserk", module)
    monkeypatch.setitem(sys.modules, "berserk.exceptions", berserk_exceptions)
    return state


@pytest.mark.usefixtures("fake_berserk")
def test_resolves_username_for_valid_token():
    """A valid token must resolve to its Lichess username with no error.

    This is the success path the Add Account flow relies on to key the account.
    A regression manifests as a missing identity or a spurious error code.
    """
    result = resolve_lichess_identity("lip_valid", host_id="org")
    assert result.error is None
    assert result.identity == "MagnusC"


@pytest.mark.usefixtures("fake_berserk")
def test_placeholder_and_empty_token_return_no_token():
    """The 'tokenhere' placeholder and empty string must short-circuit as no_token.

    These mean "unset" and must never reach the network. A regression shows as an
    auth attempt or a different error code for an obviously-unset token.
    """
    assert resolve_lichess_identity("").error == "no_token"
    assert resolve_lichess_identity("tokenhere").error == "no_token"


def test_resolve_does_not_assume_org_when_host_is_omitted(fake_berserk):
    """A token without a host must not authenticate against lichess.org.

    Why: host is stored with the credential. Defaulting the resolver to org
    sent a .dev token to the wrong server.

    How the regression manifests: a session is opened, or error is None.
    """
    result = resolve_lichess_identity("lip_valid", host_id="")
    assert result.error == "unknown_host"
    assert fake_berserk["sessions"] == []


def test_empty_username_is_auth_failed(fake_berserk):
    """A response with no username must be classified as auth_failed.

    A token that authenticates but yields no account name cannot key an account;
    the flow must reject it rather than store a blank identity.
    """
    fake_berserk["username"] = ""
    result = resolve_lichess_identity("lip_valid", host_id="org")
    assert result.error == "auth_failed"
    assert result.identity == ""


def test_cloudflare_challenge_is_detected_from_cf_mitigated_header_only():
    """Challenge detection must use Cloudflare's header, not HTML/URL substrings.

    Why: Cloudflare documents ``cf-mitigated: challenge`` as the signal for
    every Challenge Page type. Scraping ``Just a moment`` or
    ``challenges.cloudflare.com`` from the body is brittle (copy and script
    URLs change) and trips incomplete-URL-substring CodeQL. How a regression
    manifests: a header-only challenge is missed, or HTML that merely mentions
    Cloudflare without the header is treated as a challenge.
    """

    header_only = types.SimpleNamespace(
        headers={"cf-mitigated": "challenge", "content-type": "application/json"},
        text="",
    )
    body_only = types.SimpleNamespace(
        headers={"content-type": "text/html; charset=UTF-8", "server": "cloudflare"},
        text=(
            "<!DOCTYPE html><title>Just a moment...</title>"
            '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
        ),
    )

    class _WithHeader(Exception):
        response = header_only

    class _WithoutHeader(Exception):
        response = body_only

    assert is_cloudflare_challenge(_WithHeader()) is True
    assert is_cloudflare_challenge(_WithoutHeader()) is False
    assert is_cloudflare_challenge(RuntimeError("no response")) is False


@pytest.mark.parametrize(
    "raises,expected_error",
    [(None, None), (lichess_unreachable(), "network")],
    ids=["verified", "failed"],
)
def test_identity_resolution_closes_its_http_session(fake_berserk, raises, expected_error):
    """Verifying a token must not leave a connection to Lichess behind.

    This asks one question and keeps no client, so the session it opened has no
    reader after the answer -- on the failure path as much as the success path,
    since Add Account is where a wrong token is retried repeatedly. A regression
    manifests as a session that is never closed, holding a socket to lichess.org
    until the collector runs.
    """
    fake_berserk["raises"] = raises

    result = resolve_lichess_identity("lip_valid", host_id="org")

    assert result.error == expected_error
    assert [session.closed for session in fake_berserk["sessions"]] == [True]


def test_a_failed_lobby_sign_in_closes_the_session_it_opened(fake_berserk):
    """A sign-in that fails after connecting must not strand its session.

    get_lichess_connection returns None in place of the connection when it
    fails, so the caller has nothing to close and the session it opened is
    reachable only from inside. A regression manifests as one unclosed session
    per failed sign-in -- the case that repeats when a token has been revoked
    and the lobby is reopened.
    """
    fake_berserk["raises"] = lichess_unreachable()

    connection, username, error = get_lichess_connection("lip_valid", MagicMock(), host_id="org")

    assert (connection, username, error) == (None, None, "network")
    assert [session.closed for session in fake_berserk["sessions"]] == [True]


def test_a_successful_lobby_sign_in_hands_over_an_open_connection(fake_berserk):
    """The caller owns the connection, so it must arrive usable.

    Closing eagerly here would break the Ongoing and Challenges lists, which
    query through this client after it is returned. A regression manifests as a
    closed session, and on the board as lobby lists that cannot load.
    """
    connection, username, error = get_lichess_connection("lip_valid", MagicMock(), host_id="org")

    assert (username, error) == ("MagnusC", None)
    assert connection is not None
    assert [session.closed for session in fake_berserk["sessions"]] == [False]

    connection.close()
    assert fake_berserk["sessions"][0].closed is True


SIGN_IN_FAILURES = [
    pytest.param(
        lambda: lichess_refusal(401, "Unauthorized"), "invalid_token", id="token-rejected"
    ),
    pytest.param(lichess_unreachable, "network", id="unreachable"),
    pytest.param(lambda: lichess_refusal(503, "Service Unavailable"), "network", id="server-error"),
    pytest.param(lichess_cloudflare_challenge, "network", id="cloudflare"),
]


@pytest.mark.parametrize(("failure", "expected_error"), SIGN_IN_FAILURES)
def test_a_lobby_sign_in_names_why_it_failed(fake_berserk, failure, expected_error):
    """A rejected token is reported as one; anything else as Lichess being unreachable.

    Why: every failure was reported as ``network``, so a revoked token showed
    "Could not reach Lichess server" and the lobby's Invalid Token panel, with
    its way into Accounts, never appeared. How the regression manifests: a
    401 yields ``network``, or a network failure yields ``invalid_token``.
    """
    fake_berserk["raises"] = failure()

    connection, username, error = get_lichess_connection("lip_valid", MagicMock(), host_id="org")

    assert (connection, username, error) == (None, None, expected_error)
    assert [session.closed for session in fake_berserk["sessions"]] == [True]


IDENTITY_FAILURES = [
    pytest.param(
        lambda: lichess_refusal(401, "Unauthorized"),
        "auth_failed",
        "lichess.identity.token_rejected",
        id="token-rejected",
    ),
    pytest.param(lichess_unreachable, "network", "lichess.identity.unreachable", id="unreachable"),
    pytest.param(
        lambda: lichess_refusal(503, "Service Unavailable"),
        "auth_failed",
        "lichess.identity.unverified",
        id="server-error",
    ),
    pytest.param(
        lichess_cloudflare_challenge,
        "host_blocked",
        "lichess.identity.host_blocked",
        id="cloudflare",
    ),
]


@pytest.mark.parametrize(("failure", "expected_error", "message_key"), IDENTITY_FAILURES)
def test_adding_an_account_names_why_the_token_was_not_accepted(
    fake_berserk, failure, expected_error, message_key
):
    """Add Account tells a rejected token apart from Lichess being out of reach.

    Why: every failure but a Cloudflare challenge was "Could not verify token
    with Lichess", whether Lichess had rejected the token or was never reached.
    How the regression manifests: the wrong code or message for a failure,
    e.g. a network outage asking the user to check a token Lichess never saw.
    """
    fake_berserk["raises"] = failure()

    result = resolve_lichess_identity("lip_valid", host_id="org")

    assert (result.error, result.identity, result.message) == (expected_error, "", t(message_key))
    assert [session.closed for session in fake_berserk["sessions"]] == [True]


@pytest.mark.parametrize(
    "sign_in",
    [
        pytest.param(
            lambda: get_lichess_connection("lip_valid", MagicMock(), host_id="org"), id="lobby"
        ),
        pytest.param(lambda: resolve_lichess_identity("lip_valid", host_id="org"), id="identity"),
    ],
)
def test_a_defect_signing_in_raises_and_closes_the_session(fake_berserk, sign_in):
    """A defect while signing in reaches the caller, and the session is still closed.

    Why: every exception was reported as a network or token failure. How the
    regression manifests: no exception, or the session opened for the sign-in
    is left open.
    """
    defect = SignInDefectError("sign-in bug")
    fake_berserk["raises"] = defect

    with pytest.raises(SignInDefectError) as raised:
        sign_in()
    assert raised.value is defect
    assert [session.closed for session in fake_berserk["sessions"]] == [True]
