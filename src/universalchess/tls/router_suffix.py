# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The optional router DNS suffix the owner adds to the board's certificate.

Some routers register DHCP clients in their own DNS, so devices reach the
board as ``<hostname>.<suffix>`` (``chess.lan``, ``chess.fritz.box``). The
leaf covers that name only when the owner configures the suffix: nothing is
added from the network on its own, because every name in the leaf is one a
stolen key can impersonate on each device that installed it, and a name taken
from DHCP would change the pinned certificate whenever the network did.

The suffix reaches the root TLS oneshot in a request the unprivileged config
owner writes, and is read back from ``ssl/`` on every run, so it is parsed by
the same rules at both points: a DNS suffix outside the mDNS ``.local``
domain, short enough that the full name stays within the DNS limit.
"""

import logging
import os
from pathlib import Path

from .leaf import is_ip_address, is_valid_dns_name

logger = logging.getLogger(__name__)

ROUTER_SUFFIX_FILENAME = "router-suffix"
_MDNS_DOMAIN = "local"
_MAX_SUFFIX_FILE_BYTES = 512
_RESOLV_DOMAIN_KEYWORDS = frozenset({"search", "domain"})


class InvalidRouterSuffixError(ValueError):
    """The value is not a DNS suffix the certificate may carry."""


def parse_router_suffix(raw: str, hostname: str) -> str:
    """Return ``raw`` as a stored suffix: lower-case, without surrounding dots or spaces.

    An empty or blank value returns ``""``, which clears the setting. Raises
    :class:`InvalidRouterSuffixError` for an IP address, a name in the
    ``.local`` domain (mDNS already covers it), or anything that does not
    form a valid DNS name of at most 253 characters as ``<hostname>.<suffix>``.
    """
    suffix = _normalized(raw)
    reason = _refusal_reason(suffix, hostname)
    if reason is not None:
        msg = f"{reason}: {raw!r}"
        raise InvalidRouterSuffixError(msg)
    return suffix


def suggested_router_suffix(resolv_conf: str, hostname: str) -> str:
    """Return the first ``search``/``domain`` entry in ``resolv_conf`` the setting accepts.

    NetworkManager writes the domain the router hands out over DHCP there.
    Returns ``""`` when there is none, so the caller offers no suggestion.
    """
    for line in resolv_conf.splitlines():
        keyword, *candidates = line.split() or [""]
        if keyword not in _RESOLV_DOMAIN_KEYWORDS:
            continue
        for candidate in map(_normalized, candidates):
            if candidate and _refusal_reason(candidate, hostname) is None:
                return candidate
    return ""


def _normalized(raw: str) -> str:
    return raw.strip().strip(".").lower()


def _refusal_reason(suffix: str, hostname: str) -> str | None:
    """Say why the normalized ``suffix`` cannot be used, or None when it can (``""`` can)."""
    if not suffix:
        return None
    if is_ip_address(suffix):
        return "an IP address is not a DNS suffix"
    if suffix == _MDNS_DOMAIN or suffix.endswith(f".{_MDNS_DOMAIN}"):
        return "the .local domain is already covered"
    if not is_valid_dns_name(f"{hostname}.{suffix}"):
        return f"not a DNS suffix for {hostname!r}"
    return None


def load_router_suffix(ssl_dir: Path, hostname: str) -> str:
    """Return the saved suffix, or ``""`` when none is saved or the saved one is refused.

    A refused value is logged and ignored rather than raised: it is read on
    every oneshot run, and an exception there would stop certificate issuance
    and leave nginx on a stale link.
    """
    path = Path(ssl_dir) / ROUTER_SUFFIX_FILENAME
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("TLS: ignored router suffix %s: %s", path, exc)
        return ""
    with os.fdopen(fd, "rb") as handle:
        raw = handle.read(_MAX_SUFFIX_FILE_BYTES)
    try:
        return parse_router_suffix(raw.decode("ascii"), hostname)
    except (UnicodeDecodeError, InvalidRouterSuffixError) as exc:
        logger.warning("TLS: ignored router suffix %s: %s", path, exc)
        return ""


def save_router_suffix(ssl_dir: Path, suffix: str) -> None:
    """Save ``suffix`` (already parsed) world-readable, or remove the file for ``""``.

    World-readable so the web process can list the certificate's names.
    """
    path = Path(ssl_dir) / ROUTER_SUFFIX_FILENAME
    if not suffix:
        path.unlink(missing_ok=True)
        return
    staged = path.with_name(f".{ROUTER_SUFFIX_FILENAME}.tmp")
    staged.write_text(suffix)
    staged.chmod(0o644)
    staged.replace(path)
