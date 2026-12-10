# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The names a board's certificate covers, as hosts: HTTPS URLs and display order."""

import ipaddress
from collections.abc import Iterable


def in_display_order(names: Iterable[str]) -> list[str]:
    """Return ``names`` with dotted DNS names first, then bare ones, then IP addresses.

    The mDNS name (``<host>.local``) is the one a user types, so it leads.
    Names within a group sort case-insensitively.
    """

    def order(name: str) -> tuple[bool, bool, str]:
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return (False, "." not in name, name.lower())
        return (True, False, name)

    return sorted(names, key=order)


def covered_https_url(host: str, names: Iterable[str], *, port: int, path: str) -> str | None:
    """Return ``https://<name>:<port><path>`` when ``host`` is one of ``names``.

    ``host`` is the HTTP ``Host`` header (optional ``:port``, IPv6 in
    brackets). Returns None when a certificate holding ``names`` would not
    cover it: a fetch to that URL would fail on the name, and the caller would
    read the failure as "not trusted". DNS names compare case-insensitively
    (mkcert-era hostnames were often upper-case); the certificate's spelling
    is used in the URL.
    """
    hostname = host.strip()
    if hostname.startswith("["):
        end = hostname.find("]")
        if end == -1:
            return None
        hostname = hostname[1:end]
    elif hostname.count(":") == 1:
        hostname = hostname.rsplit(":", 1)[0]
    matched = next((n for n in names if n.lower() == hostname.lower()), None)
    if matched is None:
        return None
    display = f"[{matched}]" if ":" in matched else matched
    return f"https://{display}:{port}{path}"
