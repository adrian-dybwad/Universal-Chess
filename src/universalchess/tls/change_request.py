# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Changes the web process asks the root TLS oneshot to make.

The TLS state lives in root-owned ``ssl/``; the web process runs as the config
owner and cannot write it. The web writes one request file in the config
directory, ``universal-chess-tls.path`` starts the oneshot while the file
exists, and the oneshot applies and deletes it.

The file is writable by an unprivileged user and read by root, so reading it
never follows a symlink, never opens anything but a regular file, reads a
bounded number of bytes, and accepts only the actions in :class:`TlsChange`.
Anything else is discarded without effect. A router suffix is only checked to
be a string here; the manager parses it, because the rules need the hostname.
"""

import enum
import json
import logging
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

TLS_REQUEST_FILENAME = "tls-request.json"
_MAX_REQUEST_BYTES = 4096


class TlsChange(enum.Enum):
    """An action the owner can request; the value is what the file stores."""

    END_BRIDGE = "end_bridge"
    RESUME_BRIDGE = "resume_bridge"
    SET_ROUTER_SUFFIX = "set_router_suffix"
    # A new key and a new leaf for the same names.
    REISSUE = "reissue"


@dataclass(frozen=True)
class TlsRequest:
    """A request read back from the file.

    ``router_suffix`` is unparsed, and set only for SET_ROUTER_SUFFIX.
    """

    change: TlsChange
    router_suffix: str = ""


def request_tls_change(config_dir: Path, change: TlsChange) -> None:
    """Queue ``change`` for the oneshot, replacing any request not yet applied."""
    _write_request(Path(config_dir), {"action": change.value})


def request_router_suffix(config_dir: Path, router_suffix: str) -> None:
    """Queue setting the router DNS suffix (``""`` clears it), replacing any pending request."""
    _write_request(
        Path(config_dir),
        {"action": TlsChange.SET_ROUTER_SUFFIX.value, "router_suffix": router_suffix},
    )


def take_tls_change(config_dir: Path) -> TlsRequest | None:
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
        return _parse_request(json.loads(raw))
    except (ValueError, TypeError, KeyError):
        logger.warning("TLS: discarded malformed request %s", path)
        return None


def _parse_request(data: dict) -> TlsRequest:
    change = TlsChange(data["action"])
    if change is not TlsChange.SET_ROUTER_SUFFIX:
        return TlsRequest(change)
    router_suffix = data["router_suffix"]
    if not isinstance(router_suffix, str):
        msg = "router_suffix must be a string"
        raise TypeError(msg)
    return TlsRequest(change, router_suffix)


def _write_request(config_dir: Path, payload: dict[str, str]) -> None:
    """Write ``payload`` as the request file.

    Written to a temporary file and renamed into place, so the path unit never
    starts the oneshot on a partly written file.
    """
    fd, tmp_name = tempfile.mkstemp(dir=config_dir, prefix=".tls-request-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle)
        os.replace(tmp_name, config_dir / TLS_REQUEST_FILENAME)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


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
