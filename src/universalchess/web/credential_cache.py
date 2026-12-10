# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Remembers, for a short window, which account passwords were just verified.

HTTP Basic auth sends the password with every request, and checking a password
can start a process: ``su``, or PAM's ``unix_chkpwd`` helper when the service is
not root. Remembering a success for a short window lets a WebDAV client's run
of requests skip that work.

Only successes are remembered, so every wrong guess still reaches the real
check. The password itself is not kept: the cache holds an HMAC-SHA256 of it
under a key generated per process. A remembered password stays accepted until
its window ends even if the account's password is changed by other means;
``forget`` ends it at once for changes the caller makes.
"""

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable


class VerifiedCredentialCache:
    """Thread-safe record of recent successful password checks, one per account."""

    def __init__(self, ttl_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        """Remember each success for ``ttl_seconds`` as measured by ``clock``."""
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        # Account name -> (password digest, clock reading at which it expires).
        self._entries: dict[str, tuple[bytes, float]] = {}
        # Advanced by every forget, so a check that was running across one is
        # not recorded: it may have verified the password just replaced.
        self._forget_generation = 0

    def is_accepted(self, username: str, password: str, check: Callable[[], object]) -> bool:
        """Return whether ``password`` signs in to ``username``.

        Answers from a remembered success when one matches and has not expired;
        otherwise calls ``check`` and remembers a truthy answer. ``check`` runs
        without the lock held, since it can take seconds.
        """
        digest = hmac.new(self._key, password.encode(), hashlib.sha256).digest()
        with self._lock:
            entry = self._entries.get(username)
            generation = self._forget_generation
        if entry is not None:
            remembered_digest, expires_at = entry
            if self._clock() < expires_at and hmac.compare_digest(remembered_digest, digest):
                return True

        if not check():
            return False

        now = self._clock()
        with self._lock:
            if generation == self._forget_generation:
                self._entries = {
                    name: kept for name, kept in self._entries.items() if kept[1] > now
                }
                self._entries[username] = (digest, now + self._ttl_seconds)
        return True

    def forget(self, username: str) -> None:
        """Drop the remembered success for ``username``; checks already running are not recorded."""
        with self._lock:
            self._entries.pop(username, None)
            self._forget_generation += 1
