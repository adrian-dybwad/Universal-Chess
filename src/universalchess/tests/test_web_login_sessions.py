# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for browser login sessions, which replace the password the web app kept in the browser.

Root cause these guard
----------------------
The web app signed every request with HTTP Basic credentials it kept in
``localStorage``: base64 of the board's Linux account name and password, the
account with passwordless sudo. Any script that ran in the page could read and
decode it. The login dialog did not check the password either; it stored what
was typed, and the first refused request was the check.

A login now checks the password once and answers with a random token in an
``HttpOnly`` cookie, which page scripts cannot read. The board keeps only a
SHA-256 of each token, so its session file signs in nobody. Basic credentials
still sign in WebDAV clients and scripts, which send them with each request and
keep nothing in a page.

A cookie is sent by the browser on its own, so a write from another site is
refused by its ``Origin``. Browsers already attach credentials typed into their
own login prompt (the WebDAV share's) to requests other sites start, so the
check covers Basic credentials as well.
"""

import base64
import json
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from universalchess.tests.webapp_fixture import load_webapp, make_test_client
from universalchess.web.login_sessions import (
    BROWSER_SESSION_SECONDS,
    MAX_SESSIONS,
    REMEMBERED_SESSION_SECONDS,
    LoginSessionStore,
)

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

webapp = load_webapp()

ACCOUNT = "tester"
OTHER_ACCOUNT = "visitor"
PASSWORD = "correct horse"
WRONG_PASSWORD = "wrong horse"
NEW_PASSWORD = "battery staple"
SESSION_COOKIE = "__Host-universal-chess-session"
START_SECONDS = 1_800_000_000.0
# A stored-game read behind requires_auth, with the database read stubbed.
PROTECTED_READ = "/getpgn/7"
PGN = '[White "Alice"]\n\n1. e4 1-0'
# A game file on the WebDAV share that does not exist.
WEBDAV_GAME_FILE = "/PGNs/no-such-game.pgn"
# The Flask test client sends ``Host: localhost``.
BOARD_HOST = "localhost"


class _WallClock:
    """A wall clock the test moves by hand; sessions are stored across restarts."""

    def __init__(self):
        self.now_seconds = START_SECONDS

    def __call__(self):
        return self.now_seconds


@pytest.fixture
def wall_clock():
    return _WallClock()


@pytest.fixture
def store_path(tmp_path):
    return tmp_path / "web_login_sessions.json"


@pytest.fixture
def store(store_path, wall_clock):
    return LoginSessionStore(store_path, clock=wall_clock)


class TestLoginSessionStore:
    """The store keeps who each token signs in, until it expires or is closed."""

    def test_an_opened_session_signs_in_its_account(self, store):
        """A token from ``open_session`` names the account it was opened for.

        Why: it is the whole contract the login route relies on. How the
        regression manifests: the lookup answers None or another account.
        """
        token = store.open_session(ACCOUNT, remembered=True)

        assert store.username_for(token) == ACCOUNT

    @pytest.mark.parametrize(
        "token",
        [
            pytest.param("", id="empty"),
            pytest.param("x" * 43, id="never-issued"),
        ],
    )
    def test_a_token_that_was_never_issued_signs_in_nobody(self, store, token):
        """Only issued tokens sign in.

        Why: the cookie is attacker-controlled. ``x`` * 43 has the length of an
        issued token. How the regression manifests: an account name instead of None.
        """
        store.open_session(ACCOUNT, remembered=True)

        assert store.username_for(token) is None

    def test_each_session_gets_its_own_token(self, store):
        """Tokens are random, so two logins never share one.

        Why: closing one session, or the password change ending the others,
        must not reach a session it was not aimed at. How the regression
        manifests: fewer distinct tokens than logins.
        """
        login_count = 20
        tokens = {store.open_session(ACCOUNT, remembered=True) for _ in range(login_count)}

        assert len(tokens) == login_count

    @pytest.mark.parametrize(
        ("remembered", "lifetime_seconds"),
        [
            pytest.param(True, REMEMBERED_SESSION_SECONDS, id="remembered"),
            pytest.param(False, BROWSER_SESSION_SECONDS, id="browser-session"),
        ],
    )
    def test_a_session_ends_when_its_lifetime_does(
        self, store, wall_clock, remembered, lifetime_seconds
    ):
        """A session signs in up to its last second and not at its end.

        Why: an unremembered session's cookie ends with the browser, but a
        browser left open would keep it for good, so the board ends it too. How
        the regression manifests: the account is still named at the end, or is
        not named a second before it.
        """
        token = store.open_session(ACCOUNT, remembered=remembered)

        wall_clock.now_seconds = START_SECONDS + lifetime_seconds - 1
        assert store.username_for(token) == ACCOUNT
        wall_clock.now_seconds = START_SECONDS + lifetime_seconds
        assert store.username_for(token) is None

    def test_closing_a_session_ends_only_that_session(self, store):
        """Logging out in one browser leaves the account's other browsers signed in.

        Why: logout closes the session it was sent with. How the regression
        manifests: the closed token still signs in, or the other one stops.
        """
        closed = store.open_session(ACCOUNT, remembered=True)
        kept = store.open_session(ACCOUNT, remembered=True)

        store.close_session(closed)

        assert [store.username_for(closed), store.username_for(kept)] == [None, ACCOUNT]

    def test_closing_the_other_sessions_keeps_the_given_one_and_other_accounts(self, store):
        """A password change ends the account's other sessions and nothing else.

        Why: whoever held a session opened with the old password must lose it,
        while the browser that made the change stays signed in. How the
        regression manifests: the old session still signs in, the changing one
        is signed out, or another account's session ends.
        """
        kept = store.open_session(ACCOUNT, remembered=True)
        ended = store.open_session(ACCOUNT, remembered=True)
        other_account = store.open_session(OTHER_ACCOUNT, remembered=True)

        store.close_other_sessions(ACCOUNT, keep_token=kept)

        assert [store.username_for(t) for t in (kept, ended, other_account)] == [
            ACCOUNT,
            None,
            OTHER_ACCOUNT,
        ]

    def test_sessions_outlive_a_restart_of_the_web_service(self, store, store_path, wall_clock):
        """A store built on the same file signs in the sessions the previous one opened.

        Why: every update restarts the web service, and "Remember me" that
        forgot at each restart would ask for the password after every update.
        How the regression manifests: None after the reload.
        """
        token = store.open_session(ACCOUNT, remembered=True)

        assert LoginSessionStore(store_path, clock=wall_clock).username_for(token) == ACCOUNT

    def test_the_saved_file_holds_no_token_and_only_its_owner_may_read_it(self, store, store_path):
        """The file keeps a digest of each token, readable by the service account alone.

        Why: a token in the file would let anyone who reads it sign in, which is
        the stored password's problem moved to the board. How the regression
        manifests: the token appears in the file, or the mode grants group or
        other access.
        """
        token = store.open_session(ACCOUNT, remembered=True)

        assert token not in store_path.read_text()
        assert stat.S_IMODE(store_path.stat().st_mode) == 0o600

    @pytest.mark.parametrize(
        "contents",
        [
            pytest.param(None, id="missing"),
            pytest.param("{", id="malformed"),
            pytest.param("[]", id="not-an-object"),
            pytest.param('{"sessions": 5}', id="sessions-not-a-list"),
            pytest.param('{"sessions": [{"username": 1}]}', id="entry-missing-fields"),
        ],
    )
    def test_an_unusable_file_starts_with_no_sessions(self, store_path, wall_clock, contents):
        """A missing or damaged file means nobody is signed in, and logins still work.

        Why: raising here would take the web service down at import, and
        guessing at a damaged entry could sign in the wrong account. How the
        regression manifests: an exception, a session from nowhere, or a login
        that is not kept.
        """
        if contents is not None:
            store_path.write_text(contents)

        fresh = LoginSessionStore(store_path, clock=wall_clock)

        assert fresh.username_for("x" * 43) is None
        token = fresh.open_session(ACCOUNT, remembered=False)
        assert fresh.username_for(token) == ACCOUNT

    def test_the_oldest_session_is_dropped_beyond_the_limit(self, store, wall_clock):
        """At most ``MAX_SESSIONS`` sessions are kept; the oldest goes first.

        Why: anyone who knows the password can log in repeatedly, and each login
        grows the file the board rewrites. How the regression manifests: the
        first token still signs in, or a newer one has been dropped.
        """
        tokens = []
        for login_index in range(MAX_SESSIONS + 1):
            wall_clock.now_seconds = START_SECONDS + login_index
            tokens.append(store.open_session(ACCOUNT, remembered=True))

        assert store.username_for(tokens[0]) is None
        assert [store.username_for(t) for t in tokens[1:]] == [ACCOUNT] * MAX_SESSIONS


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture(autouse=True)
def sessions(monkeypatch, store):
    """Give the web app an empty session store on the hand-moved clock, in every test."""
    monkeypatch.setattr(webapp, "_login_sessions", store)
    return store


@pytest.fixture
def accounts(monkeypatch):
    """Make ``ACCOUNT`` the only local account, with ``PASSWORD`` as its password.

    Returns ``names``, the existing accounts, which a test may shrink to delete
    one, and ``looked_up``, every name ``pwd.getpwnam`` was asked about.
    """
    existing = SimpleNamespace(names={ACCOUNT}, looked_up=[])

    def getpwnam(name):
        existing.looked_up.append(name)
        if name not in existing.names:
            raise KeyError(name)
        return SimpleNamespace(pw_passwd="x", pw_uid=1000)

    monkeypatch.setattr(webapp.pwd, "getpwnam", getpwnam)
    monkeypatch.setattr(
        webapp,
        "_password_accepted",
        lambda username, _pwd_entry, password: username == ACCOUNT and password == PASSWORD,
    )
    monkeypatch.setattr(webapp, "generate_pgn_string", lambda _game_id: PGN)
    return existing


def _login_body(**overrides):
    """The standard account's login body with ``overrides``; a field set to None is left out."""
    fields = {"username": ACCOUNT, "password": PASSWORD, "remember": True, **overrides}
    return json.dumps({name: value for name, value in fields.items() if value is not None})


def _log_in(client, password, *, username=ACCOUNT, remembered=True, headers=None):
    """Post a login. The password is required, never defaulted, so each test names it."""
    return client.post(
        "/api/auth/login",
        json={"username": username, "password": password, "remember": remembered},
        headers=headers or {},
    )


def _basic_authorization(username, password):
    encoded = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {encoded}"}


def _session_set_cookie(response):
    """The ``Set-Cookie`` header for the session cookie, or None."""
    headers = [
        h for h in response.headers.getlist("Set-Cookie") if h.startswith(SESSION_COOKIE + "=")
    ]
    assert len(headers) <= 1
    return headers[0] if headers else None


def _cookie_attributes(set_cookie):
    """The cookie's value and its attributes, names lowercased."""
    first, *attributes = [part.strip() for part in set_cookie.split(";")]
    value = first.split("=", 1)[1]
    parsed = {}
    for attribute in attributes:
        name, _, attribute_value = attribute.partition("=")
        parsed[name.lower()] = attribute_value
    return value, parsed


@pytest.mark.usefixtures("accounts")
class TestLoginRoute:
    """``POST /api/auth/login`` checks the password once and answers with a session cookie."""

    @pytest.mark.parametrize(
        ("remembered", "max_age"),
        [
            pytest.param(True, str(REMEMBERED_SESSION_SECONDS), id="remembered"),
            pytest.param(False, None, id="browser-session"),
        ],
    )
    def test_a_correct_password_opens_a_session_in_a_cookie_scripts_cannot_read(
        self, client, remembered, max_age
    ):
        """The answer names the account and sets an HttpOnly, Secure, SameSite=Strict cookie.

        Why: HttpOnly keeps the token out of page scripts, which is the point of
        the change; Secure keeps it off plain HTTP; Strict keeps other sites'
        requests from carrying it; the ``__Host-`` name forbids a Domain and
        requires Path=/. "Remember me" is the cookie's Max-Age; without it the
        cookie ends with the browser. How the regression manifests: a missing
        attribute, a Max-Age that does not match the choice, or the password in
        the answer.
        """
        response = _log_in(client, PASSWORD, remembered=remembered)

        assert response.status_code == 200
        assert response.get_json() == {"success": True, "username": ACCOUNT}
        set_cookie = _session_set_cookie(response)
        assert set_cookie is not None
        assert PASSWORD not in set_cookie
        token, attributes = _cookie_attributes(set_cookie)
        assert token
        assert {"httponly", "secure", "samesite", "path"} <= attributes.keys()
        assert attributes["samesite"] == "Strict"
        assert attributes["path"] == "/"
        assert "domain" not in attributes
        assert attributes.get("max-age") == max_age
        assert ("expires" in attributes) == (max_age is not None)

    @pytest.mark.parametrize(
        ("username", "password"),
        [
            pytest.param(ACCOUNT, WRONG_PASSWORD, id="wrong-password"),
            pytest.param(OTHER_ACCOUNT, PASSWORD, id="no-such-account"),
        ],
    )
    def test_a_refused_login_opens_no_session(self, client, username, password):
        """A wrong password or an unknown account is a 401 with no cookie.

        Why: the dialog shows the refusal instead of storing what was typed.
        Both refusals read the same, so the answer does not reveal which
        accounts exist. How the regression manifests: a 200, a cookie, or
        different bodies for the two cases.
        """
        response = _log_in(client, password, username=username)

        assert response.status_code == 401
        assert response.get_json() == {"success": False, "error": "Invalid username or password"}
        assert _session_set_cookie(response) is None

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("{", id="malformed"),
            pytest.param("[]", id="not-an-object"),
            pytest.param(_login_body(username=[ACCOUNT]), id="username-not-a-string"),
            pytest.param(_login_body(password=5), id="password-not-a-string"),
            pytest.param(_login_body(remember="yes"), id="remember-not-a-boolean"),
            pytest.param(_login_body(remember=None), id="remember-missing"),
        ],
    )
    def test_a_request_that_is_not_a_login_is_a_400(self, client, accounts, body):
        """A body that does not have the login's shape is refused before any account lookup.

        Why: a list where a name belongs reached ``pwd.getpwnam`` as a TypeError,
        a server error. How the regression manifests: a 500, a 401, or a lookup.
        """
        response = client.post(
            "/api/auth/login", data=body, headers={"Content-Type": "application/json"}
        )

        assert response.status_code == 400
        assert response.get_json() == {"success": False, "error": "Invalid login request"}
        assert accounts.looked_up == []

    @pytest.mark.parametrize(
        ("username", "password"),
        [
            pytest.param("", PASSWORD, id="empty-username"),
            pytest.param(ACCOUNT, "", id="empty-password"),
            pytest.param("test\x00er", PASSWORD, id="nul-in-username"),
            pytest.param(ACCOUNT, "pass\x00word", id="nul-in-password"),
        ],
    )
    def test_credentials_that_cannot_be_a_login_are_refused_without_a_lookup(
        self, client, accounts, username, password
    ):
        """Empty fields and NUL bytes are refusals by the same rules as Basic credentials.

        Why: ``pwd.getpwnam`` and PAM raise ValueError on a NUL, so letting one
        through answered a login with a server error. How the regression
        manifests: a 500, a lookup, or a cookie.
        """
        response = _log_in(client, password, username=username)

        assert response.status_code == 401
        assert accounts.looked_up == []
        assert _session_set_cookie(response) is None


@pytest.mark.usefixtures("accounts")
class TestSessionCookieSignsIn:
    """A protected route accepts the session cookie, and stops when the session ends."""

    def test_the_session_cookie_signs_in_a_protected_read(self, client):
        """The read refused before the login succeeds after it, with no Authorization header.

        Why: the page no longer holds credentials to send, so the cookie is the
        only thing that can sign it in. How the regression manifests: a 401
        after the login.
        """
        assert client.get(PROTECTED_READ).status_code == 401

        _log_in(client, PASSWORD)
        response = client.get(PROTECTED_READ)

        assert response.status_code == 200
        assert response.get_data(as_text=True) == PGN

    def test_logging_out_ends_the_session_even_for_a_kept_copy_of_the_cookie(self, client):
        """Logout clears the cookie and the board forgets the token.

        Why: clearing only the cookie would leave a copied token working until
        it expired. How the regression manifests: the cookie is not cleared, or
        the old token still reads the game.
        """
        token, _ = _cookie_attributes(_session_set_cookie(_log_in(client, PASSWORD)))

        response = client.post("/api/auth/logout")

        assert response.status_code == 200
        assert response.get_json() == {"success": True}
        _, attributes = _cookie_attributes(_session_set_cookie(response))
        assert attributes["max-age"] == "0"
        client.set_cookie(SESSION_COOKIE, token, domain=BOARD_HOST)
        assert client.get(PROTECTED_READ).status_code == 401

    def test_the_session_route_reports_who_is_signed_in(self, client):
        """``GET /api/auth/session`` names the signed-in account, or says nobody is.

        Why: the page can no longer read its credentials to know whether it is
        signed in, so the login dialog asks the board, to offer Log out and fill
        in the account name. How the regression manifests: a 401, or a body
        that does not follow the login and logout.
        """
        signed_out = {"authenticated": False, "username": None}
        assert client.get("/api/auth/session").get_json() == signed_out

        _log_in(client, PASSWORD)
        assert client.get("/api/auth/session").get_json() == {
            "authenticated": True,
            "username": ACCOUNT,
        }

        client.post("/api/auth/logout")
        assert client.get("/api/auth/session").get_json() == signed_out

    def test_basic_credentials_do_not_sign_in_the_web_app_routes(self, client):
        """A correct Authorization header is a 401 on a route behind requires_auth.

        Why: a browser that was given the WebDAV password at its own prompt
        attaches it to every request to the board, including ones another site
        starts. Only the session the page opened signs in the web app's routes.
        How the regression manifests: a 200.
        """
        response = client.get(PROTECTED_READ, headers=_basic_authorization(ACCOUNT, PASSWORD))

        assert response.status_code == 401

    def test_basic_credentials_still_sign_in_the_webdav_share(self, client):
        """The share refuses a download without credentials and accepts the correct ones.

        Why: Finder, Explorer and Cyberduck speak only HTTP Basic. The file does
        not exist, so an accepted request is a 404. How the regression
        manifests: a 401 with the credentials.
        """
        without = client.get(WEBDAV_GAME_FILE)
        with_credentials = client.get(
            WEBDAV_GAME_FILE, headers=_basic_authorization(ACCOUNT, PASSWORD)
        )

        assert without.status_code == 401
        assert without.headers["WWW-Authenticate"] == 'Basic realm="WebDAV"'
        assert with_credentials.status_code == 404

    def test_a_session_ends_with_its_account(self, client, accounts):
        """Deleting the account signs its sessions out at once.

        Why: the account is looked up on every request for Basic credentials,
        and a session must not outlive what it signs in to. How the regression
        manifests: the deleted account still reads the game.
        """
        _log_in(client, PASSWORD)
        accounts.names.discard(ACCOUNT)

        assert client.get(PROTECTED_READ).status_code == 401


@pytest.mark.usefixtures("accounts")
class TestCrossSiteWritesAreRefused:
    """A state-changing request a browser sends for another site is refused."""

    @pytest.mark.parametrize(
        "origin",
        [
            pytest.param("https://evil.example", id="other-site"),
            pytest.param(f"https://{BOARD_HOST}.evil.example", id="board-name-as-prefix"),
            pytest.param("null", id="opaque-origin"),
        ],
    )
    def test_a_write_from_another_origin_is_refused_and_changes_nothing(self, client, origin):
        """Logout and login sent from another site's page are 403s and do nothing.

        Why: the browser attaches the session cookie, or a password typed into
        its own prompt, to a form another site posts; the Origin header is what
        tells them apart. A sandboxed frame or a redirect sends ``null``. How
        the regression manifests: the session ends, or the login sets a cookie.
        """
        _log_in(client, PASSWORD)

        logout = client.post("/api/auth/logout", headers={"Origin": origin})
        login = _log_in(client, PASSWORD, headers={"Origin": origin})

        refusal = {"success": False, "error": "Cross-site request refused"}
        assert (logout.status_code, logout.get_json()) == (403, refusal)
        assert (login.status_code, login.get_json()) == (403, refusal)
        assert _session_set_cookie(login) is None
        assert client.get(PROTECTED_READ).status_code == 200

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param({"Origin": f"https://{BOARD_HOST}"}, id="the-board-over-https"),
            pytest.param({"Origin": f"http://{BOARD_HOST}"}, id="the-board-over-http"),
            pytest.param({}, id="no-origin"),
        ],
    )
    def test_a_write_from_the_board_or_a_non_browser_client_is_accepted(self, client, headers):
        """The board's own pages, and clients that send no Origin, write as before.

        Why: the web app is served from the board, and WebDAV clients and
        scripts are not browsers, so they send no Origin and no site can make
        them send a request. How the regression manifests: a 403.
        """
        _log_in(client, PASSWORD)

        response = client.post("/api/auth/logout", headers=headers)

        assert response.status_code == 200
        assert client.get(PROTECTED_READ).status_code == 401


@pytest.mark.usefixtures("accounts")
class TestPasswordChangeWithASession:
    """A session holds no password, so the change checks the typed one itself."""

    def _change_password(self, client, current_password):
        return client.post(
            "/api/system/change-password",
            json={"current_password": current_password, "new_password": NEW_PASSWORD},
            headers={"X-Forwarded-Proto": "https"},
        )

    def test_a_correct_current_password_changes_it_and_signs_out_the_other_sessions(
        self, client, sessions
    ):
        """chpasswd sets the new password; this browser stays signed in, the others do not.

        Why: the route compared the typed password with the one in the
        Authorization header, which a session request does not have. A session
        opened with the old password is ended because the user changing it may
        be locking out whoever learned it. How the regression manifests: a 401
        or 400, chpasswd not run, this browser signed out, or the other session
        still reading the game.
        """
        other_browser = sessions.open_session(ACCOUNT, remembered=True)
        _log_in(client, PASSWORD)
        completed = MagicMock(returncode=0, stderr="")

        with patch("universalchess.web.app.subprocess.run", return_value=completed) as run:
            response = self._change_password(client, PASSWORD)

        assert response.status_code == 200
        assert response.get_json() == {"success": True}
        run.assert_called_once()
        assert run.call_args.kwargs["input"] == f"{ACCOUNT}:{NEW_PASSWORD}"
        assert client.get(PROTECTED_READ).status_code == 200
        assert sessions.username_for(other_browser) is None

    def test_a_wrong_current_password_changes_nothing(self, client, sessions):
        """A session alone cannot set a new password.

        Why: anyone at a signed-in browser could otherwise lock the owner out.
        400, not 403, because the Settings page shows a 403 as "HTTPS
        required". How the regression manifests: chpasswd runs, or the other
        session is ended.
        """
        other_browser = sessions.open_session(ACCOUNT, remembered=True)
        _log_in(client, PASSWORD)

        with patch("universalchess.web.app.subprocess.run") as run:
            response = self._change_password(client, WRONG_PASSWORD)

        assert response.status_code == 400
        assert response.get_json() == {"error": "Current password is incorrect"}
        run.assert_not_called()
        assert sessions.username_for(other_browser) == ACCOUNT
