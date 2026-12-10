# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the router DNS suffix rules (universalchess.tls.router_suffix).

The suffix adds ``<hostname>.<suffix>`` to the board's certificate. Every name
in the certificate is one the board's key can impersonate on each device that
installed it, and the value reaches the root TLS oneshot from a file the
unprivileged config owner writes, so only a well-formed DNS suffix may pass.
"""

import pytest

from universalchess.tls.router_suffix import (
    InvalidRouterSuffixError,
    parse_router_suffix,
    suggested_router_suffix,
)

HOSTNAME = "dgtcentaur"
# One label short of the 253-character DNS name limit once "dgtcentaur." is prefixed.
_LONGEST_SUFFIX = ".".join(["a" * 60] * 4)[: 253 - len(HOSTNAME) - 1].rstrip(".")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("lan", "lan"),
        ("fritz.box", "fritz.box"),
        ("home.arpa", "home.arpa"),
        ("  LAN  ", "lan"),
        (".fritz.box", "fritz.box"),
        ("home.arpa.", "home.arpa"),
        ("", ""),
        ("   ", ""),
        (_LONGEST_SUFFIX, _LONGEST_SUFFIX),
    ],
    ids=[
        "single-label",
        "two-labels",
        "rfc8375",
        "case-and-space",
        "leading-dot",
        "trailing-dot",
        "empty-clears",
        "blank-clears",
        "longest-allowed",
    ],
)
def test_a_router_suffix_is_normalized(raw, expected):
    """Accepted suffixes come back lower-case with surrounding dots and spaces removed.

    Why: users type what the router shows (``.fritz.box``, ``LAN``), and the
    certificate must hold one spelling so an unchanged suffix does not reissue
    it. An empty value clears the setting. The longest case makes the full name
    exactly 253 characters. Failure: a dot or capital reaches the certificate,
    a blank is rejected, or a valid long suffix is refused.
    """
    assert parse_router_suffix(raw, HOSTNAME) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "local",
        "LOCAL",
        "home.local",
        "192.168.1.1",
        "::1",
        "a..b",
        "-lan",
        "lan-",
        "lan_box",
        "my lan",
        "lan/x",
        _LONGEST_SUFFIX + "a",
    ],
    ids=[
        "mdns-domain",
        "mdns-domain-upper",
        "under-mdns-domain",
        "ipv4",
        "ipv6",
        "empty-label",
        "leading-hyphen",
        "trailing-hyphen",
        "underscore",
        "space",
        "slash",
        "full-name-too-long",
    ],
)
def test_a_malformed_router_suffix_is_refused(raw):
    """Anything that is not a DNS suffix outside ``.local`` raises InvalidRouterSuffixError.

    Why: ``.local`` belongs to mDNS and is already in the certificate; an IP
    address or a malformed label would make the leaf invalid or let the key
    claim a name that is not the board's router name. The last case pushes
    the full name to 254 characters. Failure: the value is returned, so the
    oneshot would put it in the certificate or fail while building it.
    """
    with pytest.raises(InvalidRouterSuffixError):
        parse_router_suffix(raw, HOSTNAME)


@pytest.mark.parametrize(
    ("resolv_conf", "expected"),
    [
        ("nameserver 192.168.1.1\nsearch lan\n", "lan"),
        ("domain fritz.box\nnameserver 192.168.178.1\n", "fritz.box"),
        ("search local home.arpa\n", "home.arpa"),
        ("# search lan\nnameserver 10.0.0.1\n", ""),
        ("search bad_name\n", ""),
        ("nameserver 1.1.1.1\n", ""),
        ("", ""),
    ],
    ids=[
        "search-line",
        "domain-line",
        "skips-mdns-domain",
        "comment-ignored",
        "invalid-skipped",
        "no-domain",
        "empty-file",
    ],
)
def test_the_router_suffix_suggestion_comes_from_the_dhcp_search_domain(resolv_conf, expected):
    """The suggestion is the first usable ``search``/``domain`` entry in resolv.conf.

    Why: the router hands its DNS suffix out over DHCP and NetworkManager
    writes it there, so the settings page can offer it instead of making the
    user find it. A candidate the setting would refuse is skipped, and none
    gives an empty suggestion. Failure: a commented or invalid entry is
    suggested, ``local`` is offered, or a real search domain is missed.
    """
    assert suggested_router_suffix(resolv_conf, HOSTNAME) == expected
