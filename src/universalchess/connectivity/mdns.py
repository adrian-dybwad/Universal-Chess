# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The board's names on the local network: hostname, mDNS name and web URL.

Kept apart from :mod:`universalchess.tls`, which needs the same names for the
certificate it issues but imports ``cryptography`` to do so. The board process
names its URL on screen (the Wi-Fi status readout, catalog help copy) and must
not load the certificate stack to format a host name on a RAM-starved board.
"""

import socket

MDNS_SUFFIX = ".local"


def short_hostname() -> str:
    """Return the device's short hostname (first label of ``gethostname``)."""
    raw = (socket.gethostname() or "").strip()
    short = raw.split(".")[0] if raw else ""
    return short or "localhost"


def current_mdns_name() -> str:
    """Return the device's primary mDNS name (``<short-hostname>.local``)."""
    return f"{short_hostname()}{MDNS_SUFFIX}"


def mdns_web_url(mdns_name: str) -> str:
    """Return the web UI's address on ``mdns_name`` as ``http://<name>``, lowercased.

    The one spelling of the board's URL wherever the board names it (catalog
    help copy, the Wi-Fi status readout), so they cannot disagree. Lowercased
    because host names are case-insensitive and ``gethostname`` may return
    them in any case.
    """
    return f"http://{mdns_name.lower()}"
