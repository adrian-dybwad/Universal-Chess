# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the password change API endpoint.

Guards that:
  - Password change requires HTTPS (rejects HTTP via X-Forwarded-Proto)
  - Password change requires authentication
  - Input validation (empty, too short, missing fields)
  - chpasswd is called correctly on success
"""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from universalchess.tests.webapp_fixture import make_test_client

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


@pytest.fixture
def client():
    return make_test_client(webapp)


# Shared dummy credentials. Named rather than repeated inline so the assertions
# below reference the same values as the requests that produce them: a test that
# hardcoded "testuser:newpassword" in an assertion would keep passing if the
# helper's defaults changed, asserting against a stale expectation.
TEST_USERNAME = "testuser"
CURRENT_PASSWORD = "oldpass"
NEW_PASSWORD = "newpassword"


@pytest.fixture
def authed(monkeypatch):
    """Sign the request in as ``TEST_USERNAME``, whose password is ``CURRENT_PASSWORD``."""
    monkeypatch.setattr(webapp, "signed_in_username", lambda: TEST_USERNAME)
    monkeypatch.setattr(
        webapp.pwd, "getpwnam", lambda _name: SimpleNamespace(pw_passwd="x", pw_uid=1000)
    )
    monkeypatch.setattr(
        webapp,
        "_password_accepted",
        lambda username, _pwd_entry, password: (
            (username, password) == (TEST_USERNAME, CURRENT_PASSWORD)
        ),
    )


def _change_password_request(
    client, current_password=CURRENT_PASSWORD, new_password=NEW_PASSWORD, extra_headers=None
):
    headers = {
        "X-Forwarded-Proto": "https",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    return client.post(
        "/api/system/change-password",
        json={"current_password": current_password, "new_password": new_password},
        headers=headers,
    )


class TestHttpsEnforcement:
    """Password change must only work over HTTPS."""

    @pytest.mark.usefixtures("authed")
    def test_rejects_http(self, client):
        """Plain HTTP requests must be rejected with 403.
        Regression: allowing HTTP would send passwords in cleartext.
        """
        resp = client.post(
            "/api/system/change-password",
            json={"current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD},
            headers={"X-Forwarded-Proto": "http"},
        )
        assert resp.status_code == 403
        assert b"HTTPS" in resp.data

    @pytest.mark.usefixtures("authed")
    def test_rejects_missing_proto_header(self, client):
        """When X-Forwarded-Proto is absent (direct access), default is HTTP.
        Regression: missing header bypass would expose passwords.
        """
        resp = client.post(
            "/api/system/change-password",
            json={"current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD},
        )
        assert resp.status_code == 403


class TestAuthentication:
    """Password change requires valid authentication."""

    def test_rejects_unauthenticated(self, client):
        """Unauthenticated requests must return 401.
        Regression: unauthenticated password change is a critical vulnerability.
        """
        resp = client.post(
            "/api/system/change-password",
            json={"current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert resp.status_code == 401


class TestInputValidation:
    """Password change validates input before calling chpasswd."""

    @pytest.mark.usefixtures("authed")
    def test_rejects_empty_current_password(self, client):
        """Empty current password must be rejected.
        Regression: empty current_password could bypass verification.
        """
        resp = _change_password_request(client, current_password="")
        assert resp.status_code == 400
        assert b"Current password" in resp.data

    @pytest.mark.usefixtures("authed")
    def test_rejects_empty_new_password(self, client):
        """Empty new password must be rejected.
        Regression: empty password would lock the user out.
        """
        resp = _change_password_request(client, new_password="")
        assert resp.status_code == 400
        assert b"New password" in resp.data

    @pytest.mark.usefixtures("authed")
    def test_rejects_too_short_password(self, client):
        """Passwords below minimum length must be rejected.
        Regression: very short passwords are easily guessable.
        """
        resp = _change_password_request(client, new_password="ab")
        assert resp.status_code == 400
        assert b"at least" in resp.data

    @pytest.mark.usefixtures("authed")
    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("{", id="malformed"),
            pytest.param("[]", id="array"),
            pytest.param('"newpassword"', id="string"),
            pytest.param("null", id="null"),
        ],
    )
    def test_rejects_a_body_that_is_not_a_json_object(self, client, body):
        """A body that is not a JSON object is a 400 and never reaches chpasswd.

        Why: valid JSON that is not an object (an array, a string, null) made
        ``data.get`` raise AttributeError, answered as a server error. How the
        regression manifests: a 500 or an exception instead of 400.
        """
        headers = {
            "X-Forwarded-Proto": "https",
            "Content-Type": "application/json",
        }
        with patch("universalchess.web.app.subprocess.run") as mock_run:
            resp = client.post("/api/system/change-password", data=body, headers=headers)
        assert resp.status_code == 400
        assert resp.get_json() == {"error": "Invalid JSON body"}
        mock_run.assert_not_called()


class TestChpasswdRecordInjection:
    """Reject inputs that could break out of the single chpasswd stdin record."""

    @pytest.mark.usefixtures("authed")
    @pytest.mark.parametrize(
        "payload",
        [
            f"{NEW_PASSWORD}\nroot:pwned",  # newline = chpasswd record separator
            f"{NEW_PASSWORD}\rroot:pwned",  # CR is also treated as a line break
            f"{NEW_PASSWORD}\x00root:pwned",  # NUL can truncate/confuse parsing
        ],
    )
    def test_rejects_record_separator_in_new_password(self, client, payload):
        """A newline/CR/NUL in new_password must be rejected before chpasswd runs.

        Why: chpasswd reads newline-delimited "user:password" records from stdin
        and offers no escaping. Interpolating new_password lets an authenticated
        caller append a second record (e.g. "root:pwned") and change another
        account's password - privilege escalation.
        How a regression shows: without the guard the request reaches chpasswd
        (mock_run called) and returns 200 instead of 400.
        """
        with patch("universalchess.web.app.subprocess.run") as mock_run:
            resp = _change_password_request(client, new_password=payload)
            assert resp.status_code == 400
            mock_run.assert_not_called()

    @pytest.mark.usefixtures("authed")
    def test_rejects_record_separator_in_username(self, client, monkeypatch):
        """A newline in the signed-in username must also be rejected.

        Why: the username is interpolated into the same chpasswd record, so a
        newline in it is the same injection vector even with a clean password.
        The route takes the username from the session, so the session is what
        names the crafted account here. How a regression shows: without the
        guard chpasswd is invoked with a two-line payload and the endpoint
        returns 200 instead of 401.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: f"{TEST_USERNAME}\nroot")
        with patch("universalchess.web.app.subprocess.run") as mock_run:
            resp = _change_password_request(client)
            assert resp.status_code == 401
            mock_run.assert_not_called()


class TestCurrentPasswordIsChecked:
    """The current password typed into the form must be the signed-in password."""

    @pytest.mark.usefixtures("authed")
    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param("wrong-password", id="different"),
            pytest.param(CURRENT_PASSWORD + " ", id="trailing-space"),
            pytest.param(CURRENT_PASSWORD[:-1], id="prefix"),
        ],
    )
    def test_wrong_current_password_is_refused(self, client, typed):
        """A current password that is not the account's leaves the password alone.

        Why: the field was required but never compared, so anyone at a browser
        holding stored credentials could set a new password without knowing the
        old one. The answer is 400, not 403, because the Settings page shows a
        403 as "HTTPS required". How the regression manifests: chpasswd runs and
        the response is 200.
        """
        with patch("universalchess.web.app.subprocess.run") as mock_run:
            resp = _change_password_request(client, current_password=typed)
        assert resp.status_code == 400
        assert resp.get_json() == {"error": "Current password is incorrect"}
        mock_run.assert_not_called()

    @pytest.mark.usefixtures("authed")
    @pytest.mark.parametrize(
        ("current_password", "new_password"),
        [
            pytest.param(CURRENT_PASSWORD, [NEW_PASSWORD], id="new-is-a-list"),
            pytest.param(CURRENT_PASSWORD, 12345678, id="new-is-a-number"),
            pytest.param([CURRENT_PASSWORD], NEW_PASSWORD, id="current-is-a-list"),
        ],
    )
    def test_a_password_that_is_not_a_string_is_refused(
        self, client, current_password, new_password
    ):
        """Each password field must be a JSON string.

        Why: a list passed the length and character checks and was formatted
        into the chpasswd record as its repr, setting a password the user never
        typed (``['newpassword']``); a number raised TypeError. How the
        regression manifests: chpasswd runs, or the response is a 500.
        """
        with patch("universalchess.web.app.subprocess.run") as mock_run:
            resp = _change_password_request(
                client, current_password=current_password, new_password=new_password
            )
        assert resp.status_code == 400
        assert resp.get_json() == {"error": "Passwords must be strings"}
        mock_run.assert_not_called()


class TestPasswordChange:
    """Successful password change calls chpasswd correctly."""

    @pytest.mark.usefixtures("authed")
    def test_calls_chpasswd_with_correct_input(self, client):
        """chpasswd must receive 'username:newpassword' on stdin.
        Regression: wrong format would silently fail to change the password.
        """
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""

        with patch("universalchess.web.app.subprocess.run", return_value=mock_result) as mock_run:
            resp = _change_password_request(client)

            assert resp.status_code == 200
            assert resp.get_json()["success"] is True

            mock_run.assert_called_once()
            call_kwargs = mock_run.call_args
            assert call_kwargs[1]["input"] == f"{TEST_USERNAME}:{NEW_PASSWORD}"
            assert "chpasswd" in call_kwargs[0][0]

    @pytest.mark.usefixtures("authed")
    def test_returns_500_on_chpasswd_failure(self, client):
        """If chpasswd fails, return 500 with error message.
        Regression: silent failure would leave the user thinking the
        password was changed when it wasn't.
        """
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "PAM: Authentication failure"

        with patch("universalchess.web.app.subprocess.run", return_value=mock_result):
            resp = _change_password_request(client)
            assert resp.status_code == 500
            assert b"Failed" in resp.data
