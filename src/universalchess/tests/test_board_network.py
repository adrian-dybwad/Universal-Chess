# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``check_network`` reports wlan0's IPv4 address, or False when it has none.

Why these tests exist: the Chromecast stream URL is built from this address.
It used to come from parsing ``ifconfig wlan0`` through a command-string
runner, which needs ``net-tools`` (not a package dependency) and returned -1 on
any stderr, so ``.decode`` raised instead of reporting "no network". The
address now comes from ``psutil.net_if_addrs()``.

How a regression manifests: an IPv6 or another interface's address is
returned, or a missing interface raises instead of returning False.
"""

import socket
from types import SimpleNamespace

import pytest

from universalchess.board import network

WLAN_IPV4 = "192.168.1.42"


def _addr(family, address):
    return SimpleNamespace(family=family, address=address)


@pytest.mark.parametrize(
    "interfaces,expected",
    [
        pytest.param(
            {"wlan0": [_addr(socket.AF_INET6, "fe80::1"), _addr(socket.AF_INET, WLAN_IPV4)]},
            WLAN_IPV4,
            id="ipv4-after-ipv6",
        ),
        pytest.param(
            {
                "eth0": [_addr(socket.AF_INET, "10.0.0.5")],
                "wlan0": [_addr(socket.AF_INET6, "fe80::1")],
            },
            False,
            id="wlan0-without-ipv4",
        ),
        pytest.param({"eth0": [_addr(socket.AF_INET, "10.0.0.5")]}, False, id="no-wlan0"),
        pytest.param({}, False, id="no-interfaces"),
    ],
)
def test_check_network_reports_only_wlan0_ipv4(monkeypatch, interfaces, expected):
    """Only an IPv4 address on wlan0 counts.

    Regression: the eth0 address or the IPv6 link-local address is returned,
    or a missing wlan0 raises KeyError.
    """
    monkeypatch.setattr(network.psutil, "net_if_addrs", lambda: interfaces)

    assert network.check_network() == expected
