# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which account each browser's login session signs in to the web app.

A login checks the account password once and hands the browser a random token
in an ``HttpOnly`` cookie, so no script in the page can read a credential. This
store maps each token to its account until the session expires or is closed.

Only a SHA-256 digest of each token is kept, in memory and in a JSON file only
the service account may read, so the file signs in nobody. A token carries 256
random bits, so the digest needs no salt to resist a search for the token.

Sessions are saved so that "Remember me" survives the restart every update
makes. A missing or damaged file starts with no sessions: everyone logs in
again, where reading a damaged entry could sign in the wrong account. A failed
save raises, because a closed session that was not saved would sign in again
after the next restart.
"""

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from universalchess.paths import CONFIG_DIR

log = logging.getLogger(__name__)

DEFAULT_SESSIONS_PATH = f"{CONFIG_DIR}/web_login_sessions.json"

# A remembered session is the cookie's Max-Age, so the browser keeps it across
# restarts. An unremembered cookie ends with the browser, but a browser left open
# would keep it indefinitely, so the board ends it after a day's use.
REMEMBERED_SESSION_SECONDS = 30 * 24 * 60 * 60
BROWSER_SESSION_SECONDS = 12 * 60 * 60

# Anyone who knows the password can log in repeatedly; each login grows the file
# the board rewrites, so the oldest sessions are dropped beyond this many.
MAX_SESSIONS = 64

_TOKEN_BYTES = 32
_FILE_MODE = 0o600


@dataclass(frozen=True)
class _Session:
    username: str
    opened_at: float
    expires_at: float


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _parse_sessions(data: object) -> dict[str, _Session] | None:
    """Return the sessions in a loaded file, or None when any part is not a session."""
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
        return None
    sessions = {}
    for entry in data["sessions"]:
        if not isinstance(entry, dict):
            return None
        digest = entry.get("token_sha256")
        username = entry.get("username")
        opened_at = entry.get("opened_at")
        expires_at = entry.get("expires_at")
        if not isinstance(digest, str) or not isinstance(username, str):
            return None
        if not isinstance(opened_at, int | float) or not isinstance(expires_at, int | float):
            return None
        sessions[digest] = _Session(username, float(opened_at), float(expires_at))
    return sessions


class LoginSessionStore:
    """Thread-safe store of open login sessions, persisted to one JSON file.

    ``clock`` is wall-clock seconds, since expiry times outlive the process.
    Construction does no I/O; the file is read on first use.
    """

    def __init__(
        self, path: str | Path = DEFAULT_SESSIONS_PATH, clock: Callable[[], float] = time.time
    ) -> None:
        """Keep sessions in the file at ``path``, timed by ``clock``."""
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.Lock()
        # Token digest -> session; None until the file has been read.
        self._sessions: dict[str, _Session] | None = None

    def open_session(self, username: str, *, remembered: bool) -> str:
        """Open a session for ``username`` and return its token, for the cookie only."""
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        now = self._clock()
        lifetime = REMEMBERED_SESSION_SECONDS if remembered else BROWSER_SESSION_SECONDS
        with self._lock:
            sessions = {
                digest: session
                for digest, session in self._loaded_locked().items()
                if session.expires_at > now
            }
            sessions[_digest(token)] = _Session(username, now, now + lifetime)
            newest = sorted(sessions.items(), key=lambda item: item[1].opened_at)[-MAX_SESSIONS:]
            self._sessions = dict(newest)
            self._save_locked()
        return token

    def username_for(self, token: str) -> str | None:
        """Return the account ``token`` signs in to, or None when it signs in nobody."""
        if not token:
            return None
        with self._lock:
            session = self._loaded_locked().get(_digest(token))
        if session is None or self._clock() >= session.expires_at:
            return None
        return session.username

    def close_session(self, token: str) -> None:
        """End the session ``token`` opened; a token that signs in nobody is ignored."""
        if not token:
            return
        with self._lock:
            if self._loaded_locked().pop(_digest(token), None) is not None:
                self._save_locked()

    def close_other_sessions(self, username: str, keep_token: str) -> None:
        """End every session of ``username`` except the one ``keep_token`` opened."""
        kept_digest = _digest(keep_token) if keep_token else None
        with self._lock:
            sessions = self._loaded_locked()
            remaining = {
                digest: session
                for digest, session in sessions.items()
                if session.username != username or digest == kept_digest
            }
            if len(remaining) != len(sessions):
                self._sessions = remaining
                self._save_locked()

    def _loaded_locked(self) -> dict[str, _Session]:
        if self._sessions is None:
            self._sessions = self._read_file()
        return self._sessions

    def _read_file(self) -> dict[str, _Session]:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as e:
            log.warning(
                "Login sessions file %s is unreadable, starting with none: %s", self._path, e
            )
            return {}
        try:
            sessions = _parse_sessions(json.loads(text))
        except ValueError:
            sessions = None
        if sessions is None:
            log.warning("Login sessions file %s is damaged, starting with none", self._path)
            return {}
        return sessions

    def _save_locked(self) -> None:
        payload = {
            "sessions": [
                {
                    "token_sha256": digest,
                    "username": session.username,
                    "opened_at": session.opened_at,
                    "expires_at": session.expires_at,
                }
                for digest, session in (self._sessions or {}).items()
            ]
        }
        temporary_path = self._path.with_suffix(self._path.suffix + ".tmp")
        descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
        # O_CREAT applies the mode only to a new file; a leftover one keeps its own.
        os.fchmod(descriptor, _FILE_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(payload, file)
        temporary_path.replace(self._path)
