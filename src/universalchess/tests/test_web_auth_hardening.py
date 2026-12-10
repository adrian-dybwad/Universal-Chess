# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for web authentication and WebDAV privilege hardening.

Root cause these guard
----------------------
Three separate weaknesses in the request path, all inherited or accreted:

1. **WebDAV ``/777.txt``** -- a DGT Centaur legacy feature where uploading a file
   named ``777.txt`` made the server ``chmod 0o777`` every path listed inside it.
   Nothing in Universal-Chess uses it, and it exists only to make files
   world-writable, so it is removed rather than narrowed.

2. **Non-constant-time hash comparison** -- the crypt fallback compared the
   computed hash to the stored hash with ``==``, which short-circuits on the first
   differing byte and leaks a timing signal about the hash.

3. **A 4-character password minimum** -- this is the Linux account password, which
   grants SSH access and passwordless sudo to the root helper scripts. It is only
   ever set through the web UI (never typed on the board), so a longer minimum
   costs no board-side convenience.
"""

import base64
import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

from universalchess.tests.webapp_fixture import load_webapp, make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")


webapp = load_webapp()


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture
def webdav_authed(monkeypatch):
    """Accept the request's Basic credentials, as the WebDAV share would."""
    monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))


@pytest.fixture
def authed(monkeypatch):
    """Sign the request in, as a login session would."""
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")


class _Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self):
        self.now_seconds = 1000.0

    def __call__(self):
        return self.now_seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Give each test an empty credential cache on a hand-moved clock.

    The cache is module state, and these tests share one account and password,
    so an acceptance remembered by one test would answer the next.
    """
    fake = _Clock()
    monkeypatch.setattr(
        webapp,
        "_verified_credentials",
        webapp.VerifiedCredentialCache(webapp._VERIFIED_CREDENTIAL_TTL_SECONDS, clock=fake),
    )
    return fake


class TestWebdavChmodFeatureRemoved:
    """Uploading 777.txt must never change file permissions."""

    @pytest.mark.usefixtures("webdav_authed")
    def test_put_777_does_not_widen_permissions(self, client, monkeypatch, tmp_path):
        """A 777.txt upload listing a file must leave that file's mode untouched.

        How the regression manifests: restoring the feature makes the listed file
        world-writable (0o777), so the mode assertion changes from 0o600 to 0o777.
        A world-writable file in the service user's home is a persistence foothold
        for anyone who gains even brief write access.
        """
        monkeypatch.setattr(webapp, "WEBDAV_BASE_PATH", str(tmp_path))
        victim = tmp_path / "victim.txt"
        victim.write_text("secret")
        victim.chmod(0o600)

        resp = client.put("/777.txt", data=b"/victim.txt\n")

        assert resp.status_code in (201, 204)
        assert stat.S_IMODE(os.stat(victim).st_mode) == 0o600

    @pytest.mark.usefixtures("webdav_authed")
    def test_chmod_is_never_called_during_a_put(self, client, monkeypatch, tmp_path):
        """No WebDAV PUT may invoke chmod at all.

        Broader than the mode check: catches a reintroduced chmod that targets a
        different path (or fails silently on the listed one) and so would leave the
        victim's mode coincidentally correct while still being exploitable.
        """
        monkeypatch.setattr(webapp, "WEBDAV_BASE_PATH", str(tmp_path))
        calls = []
        monkeypatch.setattr(webapp.os, "chmod", lambda *a, **_k: calls.append(a))

        client.put("/777.txt", data=b"/anything.txt\n")

        assert calls == []

    @pytest.mark.usefixtures("webdav_authed")
    def test_upload_is_still_stored(self, client, monkeypatch, tmp_path):
        """Removing the chmod behaviour must not break ordinary WebDAV writes.

        How the regression manifests: an over-broad removal that dropped the PUT
        handler would silently stop file uploads, which is the feature users
        actually rely on (PGN access over a network drive).
        """
        monkeypatch.setattr(webapp, "WEBDAV_BASE_PATH", str(tmp_path))

        resp = client.put("/notes.txt", data=b"hello")

        assert resp.status_code in (201, 204)
        assert (tmp_path / "notes.txt").read_bytes() == b"hello"


def _fake_crypt(password, salt):
    """A deterministic stand-in for crypt(3).

    The real ``crypt`` module was removed from the standard library in Python 3.13,
    so it is absent both here and on the board's Python. Injecting a fake keeps the
    comparison logic (salt extraction, constant-time compare, rejection of unusable
    hashes) directly testable on any interpreter, instead of skipping these tests on
    the very platforms that run this code.

    Reproduces the contract the implementation depends on: the ``salt`` argument may
    be either a bare salt or a complete hash, because callers verify a password by
    re-hashing it with the stored hash as the salt. libcrypt parses the salt out of
    that prefix, so ``crypt(pw, full_hash) == full_hash`` when ``pw`` is correct --
    a fake that naively appended to its input would never match and would make a
    correct implementation look broken.
    """
    import hashlib

    if salt.startswith("$"):
        # "$<id>$<salt>[$<hash>]" -> keep the id and salt fields, drop any hash.
        fields = salt.split("$")
        prefix = f"${fields[1]}${fields[2]}"
    else:
        # Traditional DES: the salt is the first two characters.
        prefix = salt[:2]

    digest = hashlib.sha256((prefix + password).encode()).hexdigest()
    return f"{prefix}${digest}"


class TestCryptHashComparison:
    """The crypt fallback must compare hashes in constant time and stay correct."""

    def test_matching_password_is_accepted(self):
        """A correct password must still verify.

        Guards the hardening from breaking authentication outright: swapping in a
        constant-time compare is only safe if the accept/reject result is unchanged.
        """
        stored = _fake_crypt("correct horse", "$6$abcdefghij")

        assert webapp._crypt_hash_matches("correct horse", stored, crypt_fn=_fake_crypt) is True

    def test_wrong_password_is_rejected(self):
        """An incorrect password must not verify.

        How the regression manifests: a compare that returns True on length match,
        or that swallows an exception into success, would accept any password -- a
        total authentication bypass.
        """
        stored = _fake_crypt("correct horse", "$6$abcdefghij")

        assert webapp._crypt_hash_matches("wrong horse", stored, crypt_fn=_fake_crypt) is False

    def test_uses_constant_time_comparison(self, monkeypatch):
        """The comparison must go through hmac.compare_digest.

        Timing cannot be asserted reliably in a unit test, so this pins the
        mechanism instead. How the regression manifests: reverting to ``==`` means
        compare_digest is never called and this records no invocation.
        """
        stored = _fake_crypt("correct horse", "$6$abcdefghij")
        calls = []
        real = webapp.hmac.compare_digest

        def recording(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(webapp.hmac, "compare_digest", recording)

        webapp._crypt_hash_matches("correct horse", stored, crypt_fn=_fake_crypt)

        assert len(calls) == 1

    @pytest.mark.parametrize("bad_hash", ["", None, "*", "!", "x"])
    def test_unusable_hashes_are_rejected(self, bad_hash):
        """Locked, empty and shadow-sentinel hashes must never authenticate.

        ``*`` and ``!`` mark a disabled account, ``x`` means the real hash lives in
        /etc/shadow, and an empty hash means no password is set. How the regression
        manifests: treating any of these as a comparable hash could authenticate a
        disabled system account, potentially with an empty password.
        """
        assert webapp._crypt_hash_matches("anything", bad_hash, crypt_fn=_fake_crypt) is False

    def test_traditional_des_salt_is_two_characters(self):
        """A non-``$`` hash must be re-hashed with its 2-character DES salt.

        Old Pi images may still carry 13-character DES hashes. How the regression
        manifests: passing the whole hash as the salt (the modern path) produces a
        different digest, so a correct password stops verifying and the user is
        locked out of an older board.
        """
        stored = _fake_crypt("oldpass", "ab")
        seen = {}

        def recording_crypt(password, salt):
            seen["salt"] = salt
            return _fake_crypt(password, salt)

        assert webapp._crypt_hash_matches("oldpass", stored, crypt_fn=recording_crypt) is True
        assert seen["salt"] == "ab"

    def test_crypt_failure_is_not_success(self):
        """A raising hash function must yield False, never an exception or True.

        How the regression manifests: an unguarded call would 500 the auth path, and
        a bare ``except: pass`` around a pre-set ``True`` would authenticate anyone.
        """

        def boom(_password, _salt):
            raise ValueError("unsupported salt")

        stored = _fake_crypt("pw", "$6$salt")

        assert webapp._crypt_hash_matches("pw", stored, crypt_fn=boom) is False

    def test_missing_crypt_module_denies(self):
        """With no crypt implementation available the check must deny.

        On Python 3.13+ the module is gone, so this is the real code path on the
        board. How the regression manifests: returning True (or None treated as
        truthy by a caller) when hashing is unavailable would bypass the password
        check entirely.
        """
        assert webapp._crypt_hash_matches("pw", "$6$salt$hash", crypt_fn=None) is False


class TestPasswordPolicy:
    """The system password minimum must protect a sudo-capable account."""

    def test_minimum_is_at_least_six(self):
        """The configured minimum must not regress below six characters.

        How the regression manifests: dropping back to 4 allows a trivially
        brute-forced password on an account with SSH access and passwordless sudo
        to the root helpers.
        """
        assert webapp._MIN_PASSWORD_LENGTH >= 6

    @pytest.mark.usefixtures("authed")
    def test_short_password_is_rejected(self, client):
        """A password under the minimum must be refused with a clear error.

        How the regression manifests: accepting a 5-character password would let
        the UI set a credential weaker than the stated policy.
        """
        resp = client.post(
            "/api/system/change-password",
            json={"current_password": "oldpass", "new_password": "a" * 5},
            headers={"X-Forwarded-Proto": "https"},
        )

        assert resp.status_code == 400
        assert "at least" in resp.get_json()["error"]


ACCOUNT = "tester"
PASSWORD = "correct horse"


def _basic(raw: bytes) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


def _verify(headers: dict):
    with webapp.app.test_request_context("/api/settings", method="POST", headers=headers):
        return webapp.verify_webdav_authentication()


@pytest.fixture
def account_lookups(monkeypatch):
    """Record account lookups; every name is an account whose hash is in shadow."""
    looked_up = []

    def getpwnam(name):
        looked_up.append(name)
        return SimpleNamespace(pw_passwd="x")

    monkeypatch.setattr(webapp.pwd, "getpwnam", getpwnam)
    return looked_up


class TestBasicCredentialDecoding:
    """Credentials that cannot be a local login are refused before any account lookup."""

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param({}, id="no-header"),
            pytest.param({"Authorization": "Bearer abc"}, id="not-basic"),
            pytest.param({"Authorization": "Basic !!!not-base64"}, id="not-base64"),
            pytest.param(_basic(b"\xff\xfe:" + PASSWORD.encode()), id="not-utf8"),
            pytest.param(_basic(ACCOUNT.encode()), id="no-separator"),
            pytest.param(_basic(b":" + PASSWORD.encode()), id="empty-username"),
            pytest.param(_basic(ACCOUNT.encode() + b":"), id="empty-password"),
            pytest.param(_basic(b"No User:" + PASSWORD.encode()), id="finder-placeholder"),
            pytest.param(_basic(b"test\x00er:" + PASSWORD.encode()), id="nul-in-username"),
            pytest.param(_basic(ACCOUNT.encode() + b":pass\x00word"), id="nul-in-password"),
        ],
    )
    def test_unusable_credentials_are_refused_without_an_account_lookup(
        self, account_lookups, headers
    ):
        """Each malformed header is a plain refusal, never a lookup or an error.

        Why: the header is attacker-controlled. A NUL byte made ``pwd.getpwnam``
        raise ValueError, so the request failed as a server error instead of a
        401, and a NUL in the password reached PAM, which raises on it too. How
        the regression manifests: the call raises, or the account lookup runs.
        """
        assert _verify(headers) == (False, None)
        assert account_lookups == []

    @pytest.mark.parametrize(
        "password",
        [
            pytest.param(" " + PASSWORD, id="leading-space"),
            pytest.param(PASSWORD + " ", id="trailing-space"),
            pytest.param("   ", id="only-spaces"),
        ],
    )
    def test_the_password_is_checked_exactly_as_sent(self, backends, password):
        """Whitespace around the password is part of it.

        Why: the password was stripped before checking, while the change-password
        route stores it as typed, so a password set through the web with a
        trailing space could never sign in again. How the regression manifests:
        PAM is asked about the stripped password, or about none at all.
        """
        backends.pam_verdict = True

        assert _verify(_basic(f"{ACCOUNT}:{password}".encode())) == (True, ACCOUNT)
        assert backends.pam_checked == [(ACCOUNT, password)]


def test_webdav_refusal_grants_no_cross_origin_access(client):
    """A WebDAV 401 carries no CORS headers.

    Why: the refusal sent ``Access-Control-Allow-Origin: *`` with the allowed
    methods and headers, inviting any site's script to drive the share from a
    visitor's browser. No response that succeeds carries CORS headers, and the
    web app is served from the same origin, so they granted nothing that was
    needed. How the regression manifests: an ``Access-Control-Allow-*`` header
    on the 401.
    """
    resp = client.open("/", method="PROPFIND")

    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == 'Basic realm="WebDAV"'
    assert [name for name in resp.headers.keys() if name.startswith("Access-Control-")] == []


SERVICE_UID = 1000
OTHER_UID = 1001
ROOT_UID = 0
READABLE_HASH = "$6$salt$readable"


class _Backends:
    """Scripted login backends for one process and one account.

    ``pam_verdict`` is what PAM answers (None: libpam could not run).
    ``shadow_hash`` is the readable /etc/shadow hash (None: shadow unreadable).
    ``crypt_matches`` is whether that hash matches (None: no crypt module).
    """

    def __init__(self):
        self.process_uid = SERVICE_UID
        self.account_uid = SERVICE_UID
        self.pam_verdict = False
        self.shadow_hash = None
        self.crypt_matches = None
        self.pam_checked = []
        self.su = _FakeSu("accepted")

    def authenticate(self, username, password):
        self.pam_checked.append((username, password))
        if self.pam_verdict is None:
            raise OSError("libpam.so.0: cannot open shared object file")
        return self.pam_verdict

    def getspnam(self, _username):
        if self.shadow_hash is None:
            raise PermissionError(13, "Permission denied", "/etc/shadow")
        return SimpleNamespace(sp_pwd=self.shadow_hash)

    def crypt(self, _password, salt):
        return salt if self.crypt_matches else "$6$salt$other"


@pytest.fixture
def backends(monkeypatch):
    """Install ``_Backends`` in place of pwd, PAM, shadow, crypt, su and the euid."""
    fake = _Backends()
    monkeypatch.setattr(webapp.os, "geteuid", lambda: fake.process_uid)
    monkeypatch.setattr(
        webapp.pwd,
        "getpwnam",
        lambda _name: SimpleNamespace(pw_passwd="x", pw_uid=fake.account_uid),
    )
    monkeypatch.setattr(webapp, "HAS_PAM", True)
    monkeypatch.setattr(webapp, "pam", SimpleNamespace(pam=lambda: fake), raising=False)
    monkeypatch.setattr(webapp, "HAS_SPWD", True)
    monkeypatch.setattr(webapp, "spwd", fake, raising=False)
    monkeypatch.setattr(webapp, "HAS_CRYPT", True)
    monkeypatch.setattr(webapp, "crypt", fake, raising=False)
    monkeypatch.setattr(webapp.subprocess, "Popen", fake.su)
    return fake


class TestBackendOrder:
    """The first backend able to judge the account decides; ``su`` is the last resort."""

    @pytest.mark.parametrize(
        ("state", "expected", "su_runs"),
        [
            pytest.param({"pam_verdict": True}, (True, ACCOUNT), False, id="pam-accepts"),
            pytest.param(
                {"pam_verdict": False},
                (False, None),
                False,
                id="pam-refuses-the-service-account",
            ),
            pytest.param(
                {"pam_verdict": False, "account_uid": OTHER_UID},
                (True, ACCOUNT),
                True,
                id="pam-cannot-judge-another-account-so-su-does",
            ),
            pytest.param(
                {"pam_verdict": None},
                (True, ACCOUNT),
                True,
                id="pam-unavailable-so-su-decides",
            ),
            pytest.param(
                {"pam_verdict": False, "process_uid": ROOT_UID, "account_uid": OTHER_UID},
                (False, None),
                False,
                id="pam-refuses-as-root",
            ),
            pytest.param(
                {
                    "pam_verdict": None,
                    "account_uid": OTHER_UID,
                    "shadow_hash": READABLE_HASH,
                    "crypt_matches": False,
                },
                (False, None),
                False,
                id="crypt-mismatch",
            ),
            pytest.param(
                {
                    "pam_verdict": None,
                    "account_uid": OTHER_UID,
                    "shadow_hash": READABLE_HASH,
                    "crypt_matches": True,
                },
                (True, ACCOUNT),
                False,
                id="crypt-match",
            ),
            pytest.param(
                {"pam_verdict": None, "process_uid": ROOT_UID, "shadow_hash": READABLE_HASH},
                (False, None),
                False,
                id="root-without-pam-or-crypt",
            ),
            pytest.param(
                {"pam_verdict": None, "process_uid": ROOT_UID},
                (False, None),
                False,
                id="root-without-any-backend",
            ),
        ],
    )
    def test_backend_that_decides(self, backends, monkeypatch, state, expected, su_runs):
        """Each scripted environment has exactly one deciding backend.

        Why: a PAM refusal fell through to crypt and then to ``su``, so every
        failed login spawned an ``su`` for up to two seconds even when PAM had
        judged the account. ``pam_unix`` checks a password through
        ``unix_chkpwd``, which for a non-root caller only judges the caller's own
        account, so only then is a refusal final; as root it judges every
        account. ``su`` started by root asks for no password, so the fake ``su``
        here accepts, and running it as root signs in with any password. How the
        regression manifests: ``su`` runs where it must not (the root cases
        then authenticate), or the result is wrong.
        """
        for name, value in state.items():
            setattr(backends, name, value)
        monkeypatch.setattr(webapp, "HAS_CRYPT", backends.crypt_matches is not None)

        assert _verify(_basic(f"{ACCOUNT}:{PASSWORD}".encode())) == expected
        assert backends.su.reaped is su_runs


class _FakeSu:
    """Stands in for ``subprocess.Popen`` running ``su``, with a scripted outcome.

    Models the parts of Popen a caller can use to finish with a process, so the
    test checks that it was stopped and reaped, not which calls did it.
    """

    def __init__(self, outcome):
        self.outcome = outcome
        self.launches = 0
        self.returncode = None
        self.input = None
        self.stopped = False
        self.reaped = False
        self.stdin = self.stdout = self.stderr = None

    def __call__(self, argv, **_kwargs):
        self.launches += 1
        self.returncode = None
        if self.outcome == "missing":
            raise FileNotFoundError(2, "No such file or directory", "su")
        self.argv = argv
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.wait()

    def communicate(self, input=None, timeout=None):  # noqa: A002 - mirrors Popen.communicate
        if input is not None:
            self.input = input
        if self.outcome == "timeout" and not self.stopped:
            raise subprocess.TimeoutExpired("su", timeout)
        self.returncode = 0 if self.outcome == "accepted" else 1
        self.reaped = True
        if self.outcome == "accepted":
            return "SUCCESS\n", ""
        return "", "su: Authentication failure\n"

    def poll(self):
        return self.returncode

    def terminate(self):
        self.stopped = True

    def kill(self):
        self.stopped = True

    def wait(self, timeout=None):  # noqa: ARG002 - mirrors Popen.wait
        if self.returncode is None:
            self.returncode = -9
        self.reaped = True
        return self.returncode


@pytest.mark.usefixtures("account_lookups")
class TestSuFallback:
    """Without PAM or crypt, ``su`` decides, and its failures are refusals."""

    @pytest.fixture
    def su(self, monkeypatch, request):
        monkeypatch.setattr(webapp, "HAS_PAM", False)
        monkeypatch.setattr(webapp, "HAS_SPWD", False)
        monkeypatch.setattr(webapp, "HAS_CRYPT", False)
        fake = _FakeSu(request.param)
        monkeypatch.setattr(webapp.subprocess, "Popen", fake)
        return fake

    @pytest.mark.parametrize(
        ("su", "expected"),
        [
            pytest.param("accepted", (True, ACCOUNT), id="accepted"),
            pytest.param("rejected", (False, None), id="rejected"),
            pytest.param("timeout", (False, None), id="timeout"),
            pytest.param("missing", (False, None), id="su-missing"),
        ],
        indirect=["su"],
    )
    def test_su_outcome_decides_and_the_process_is_reaped(self, su, expected):
        """Only a zero exit printing SUCCESS authenticates; nothing is left running.

        Why: this probe spawns a process per login attempt, so a timed-out ``su``
        must be killed and reaped, and a missing ``su`` must refuse rather than
        error. How the regression manifests: the wrong result, a raised
        exception, or a timed-out process that was never stopped or reaped.
        """
        assert _verify(_basic(f"{ACCOUNT}:{PASSWORD}".encode())) == expected

        if su.outcome == "missing":
            return
        assert su.argv == ["su", ACCOUNT, "-c", "echo SUCCESS"]
        assert su.input == PASSWORD + "\n"
        assert su.reaped is True
        assert su.stopped is (su.outcome == "timeout")


OTHER_ACCOUNT = "visitor"
WRONG_PASSWORD = "wrong horse"
NEW_PASSWORD = "battery staple"


def _credentials(username, password) -> dict:
    return _basic(f"{username}:{password}".encode())


@pytest.fixture
def su_decides(backends):
    """An account only ``su`` can judge: PAM cannot run and shadow is unreadable."""
    backends.pam_verdict = None
    backends.account_uid = OTHER_UID
    return backends


class TestVerifiedCredentialsAreRemembered:
    """A WebDAV client's repeated requests do not each start a password check.

    Basic auth sends the password with every request, and checking it can start
    a process (``su``, or PAM's ``unix_chkpwd``). Every request a file manager
    made for an account other than the service's own ran ``su``.
    """

    def test_a_repeated_request_asks_no_backend(self, su_decides):
        """The second request inside the window is answered without PAM or ``su``.

        Why: this is the cost the cache removes. How the regression manifests:
        ``su`` launches, or PAM is asked, once per request instead of once.
        """
        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (True, ACCOUNT)
        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (True, ACCOUNT)

        assert su_decides.su.launches == 1
        assert su_decides.pam_checked == [(ACCOUNT, PASSWORD)]

    @pytest.mark.parametrize(
        ("elapsed_seconds", "launches"),
        [
            pytest.param(webapp._VERIFIED_CREDENTIAL_TTL_SECONDS - 0.001, 1, id="inside-window"),
            pytest.param(webapp._VERIFIED_CREDENTIAL_TTL_SECONDS, 2, id="window-ended"),
        ],
    )
    def test_a_remembered_password_expires(self, su_decides, clock, elapsed_seconds, launches):
        """After the window the password is checked again.

        Why: the window bounds how long a password changed outside the web app,
        or an account locked, keeps signing in. How the regression manifests:
        one launch at the window's end (never expires), or two inside it.
        """
        _verify(_credentials(ACCOUNT, PASSWORD))
        clock.now_seconds += elapsed_seconds

        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (True, ACCOUNT)
        assert su_decides.su.launches == launches

    def test_a_refusal_is_not_remembered(self, su_decides):
        """Every wrong guess reaches the real check.

        Why: remembering refusals would make guessing cheaper than signing in,
        and would keep refusing a password just set. How the regression
        manifests: one launch for two attempts.
        """
        su_decides.su.outcome = "rejected"

        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (False, None)
        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (False, None)
        assert su_decides.su.launches == 2

    def test_a_wrong_password_neither_matches_nor_evicts_the_remembered_one(self, su_decides):
        """A different password for a remembered account is checked, and refused.

        Why: the cache answers only for the exact password that was verified;
        and a stranger's wrong guesses must not cost the signed-in user a fresh
        ``su`` on their next request. How the regression manifests: the wrong
        password signs in, or a third launch for the correct password.
        """
        _verify(_credentials(ACCOUNT, PASSWORD))
        su_decides.su.outcome = "rejected"

        assert _verify(_credentials(ACCOUNT, WRONG_PASSWORD)) == (False, None)
        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (True, ACCOUNT)
        assert su_decides.su.launches == 2

    def test_a_remembered_password_belongs_to_its_account(self, su_decides):
        """The same password for another account is checked against that account.

        Why: two accounts can share a password text but not a verification.
        How the regression manifests: one launch for the two accounts.
        """
        _verify(_credentials(ACCOUNT, PASSWORD))
        su_decides.su.outcome = "rejected"

        assert _verify(_credentials(OTHER_ACCOUNT, PASSWORD)) == (False, None)
        assert su_decides.su.launches == 2

    @pytest.mark.usefixtures("su_decides")
    def test_a_removed_account_is_refused_while_remembered(self, monkeypatch):
        """Deleting the account ends its sign-in at once.

        Why: the account lookup runs before the cache, so the window does not
        outlive the account. How the regression manifests: the removed account
        still signs in.
        """
        _verify(_credentials(ACCOUNT, PASSWORD))

        def no_such_account(name):
            raise KeyError(name)

        monkeypatch.setattr(webapp.pwd, "getpwnam", no_such_account)

        assert _verify(_credentials(ACCOUNT, PASSWORD)) == (False, None)

    def test_changing_the_password_forgets_the_old_one(self, su_decides, client, monkeypatch):
        """After a web password change the old password is checked again.

        Why: without forgetting, the old password would keep signing in for the
        rest of the window after the user replaced it. How the regression
        manifests: the request after the change launches no ``su``.
        """
        monkeypatch.setattr(
            webapp.subprocess,
            "run",
            lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
        )
        monkeypatch.setattr(webapp, "signed_in_username", lambda: ACCOUNT)
        _verify(_credentials(ACCOUNT, PASSWORD))

        response = client.post(
            "/api/system/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers={"X-Forwarded-Proto": "https"},
        )

        assert response.status_code == 200
        assert su_decides.su.launches == 1  # the current-password check was remembered
        _verify(_credentials(ACCOUNT, PASSWORD))
        assert su_decides.su.launches == 2
