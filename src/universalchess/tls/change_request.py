"""Changes the web process asks the root TLS oneshot to make.

The TLS state lives in root-owned ``ssl/``; the web process runs as the config
owner and cannot write it. The web writes one request file in the config
directory, ``universal-chess-tls.path`` starts the oneshot while the file
exists, and the oneshot applies and deletes it.

The file is writable by an unprivileged user and read by root, so reading it
never follows a symlink, never opens anything but a regular file, reads a
bounded number of bytes, and accepts only the actions in :class:`TlsChange`.
Anything else is discarded without effect.
"""

from __future__ import annotations

import enum
import json
import logging
import os
import stat
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

TLS_REQUEST_FILENAME = "tls-request.json"
_MAX_REQUEST_BYTES = 4096


class TlsChange(enum.Enum):
    """An action the owner can request; the value is what the file stores."""

    END_BRIDGE = "end_bridge"
    RESUME_BRIDGE = "resume_bridge"
    DISMISS_NOTICE = "dismiss_notice"


def request_tls_change(config_dir: Path, change: TlsChange) -> None:
    """Queue ``change`` for the oneshot, replacing any request not yet applied.

    Written to a temporary file and renamed into place, so the path unit never
    starts the oneshot on a partly written file.
    """
    config_dir = Path(config_dir)
    fd, tmp_name = tempfile.mkstemp(dir=config_dir, prefix=".tls-request-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump({"action": change.value}, handle)
        os.replace(tmp_name, config_dir / TLS_REQUEST_FILENAME)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def take_tls_change(config_dir: Path) -> TlsChange | None:
    """Remove the pending request and return it, or None when absent or invalid."""
    path = Path(config_dir) / TLS_REQUEST_FILENAME
    if not os.path.lexists(path):
        return None
    try:
        raw = _read_regular_file(path)
    finally:
        path.unlink(missing_ok=True)
    if raw is None:
        logger.warning("TLS: discarded request %s: not a regular file", path)
        return None
    try:
        data = json.loads(raw)
        return TlsChange(data["action"])
    except (ValueError, TypeError, KeyError):
        logger.warning("TLS: discarded malformed request %s", path)
        return None


def _read_regular_file(path: Path) -> bytes | None:
    """Read ``path`` without following a symlink; None unless it is a regular file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        return handle.read(_MAX_REQUEST_BYTES)
