# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for what the verified-credential cache records while a check is running.

The web app's own behaviour (repeat requests, expiry, refusals, a password
change) is tested through ``verify_webdav_authentication`` in
test_web_auth_hardening.py. What can only be arranged here is a ``forget``
landing while a slow check is still running, which is how a WebDAV client's
requests race a password change.
"""

from universalchess.web.credential_cache import VerifiedCredentialCache

ACCOUNT = "tester"
OLD_PASSWORD = "correct horse"
TTL_SECONDS = 60.0


class _CountingCheck:
    """A password check that accepts, counts its calls, and can run code mid-check."""

    def __init__(self, during=None):
        self.calls = 0
        self._during = during

    def __call__(self):
        self.calls += 1
        if self._during is not None:
            self._during()
        return True


def test_a_check_overtaken_by_forget_is_not_remembered():
    """A success that started before a ``forget`` is returned but not recorded.

    Why: the browser keeps polling with the old password while a change is in
    flight. A check of the old password that started before ``chpasswd`` and
    finished after the route's ``forget`` would otherwise re-remember the
    password just replaced, and it would sign in for the rest of the window.
    How the regression manifests: the second call is answered from the cache,
    so the check runs once instead of twice.
    """
    cache = VerifiedCredentialCache(TTL_SECONDS, clock=lambda: 0.0)
    check = _CountingCheck(during=lambda: cache.forget(ACCOUNT))

    assert cache.is_accepted(ACCOUNT, OLD_PASSWORD, check) is True
    assert cache.is_accepted(ACCOUNT, OLD_PASSWORD, check) is True
    assert check.calls == 2


def test_a_check_that_returns_none_is_a_refusal():
    """A check answering None is refused and not remembered.

    Why: the login backends answer None when they cannot judge; that must
    never count as a remembered success. How the regression manifests: None
    is returned as-is (falsy but not False), or the next call skips the check.
    """
    cache = VerifiedCredentialCache(TTL_SECONDS, clock=lambda: 0.0)
    calls = []

    def undecided():
        calls.append(True)

    assert cache.is_accepted(ACCOUNT, OLD_PASSWORD, undecided) is False
    assert cache.is_accepted(ACCOUNT, OLD_PASSWORD, undecided) is False
    assert len(calls) == 2
