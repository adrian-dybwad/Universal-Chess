# This file contains functions needed
# for the network adapter to connect to wifi
# using WPS.
#
# (c)2021 wormstein
#
# This file is part of the DGTCentaur Mods open source software
# ( https://github.com/EdNekebno/DGTCentaur )
#
# DGTCentaur Mods is free software: you can redistribute
# it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either
# version 3 of the License, or (at your option) any later version.
#
# DGTCentaur Mods is distributed in the hope that it will
# be useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this file.  If not, see
#
# https://github.com/EdNekebno/DGTCentaur/blob/master/LICENSE.md
#
# This and any other notices must remain intact and unaltered in any
# distribution, modification, variant, or derivative of this software.


import socket

import psutil

WIFI_INTERFACE = "wlan0"


def check_network():
    """Return the board's IPv4 address on wlan0, or False when it has none.

    Uses ``psutil`` (a package dependency) instead of ``ifconfig``, which comes
    from ``net-tools`` and is not installed by the package.
    """
    for address in psutil.net_if_addrs().get(WIFI_INTERFACE, ()):
        if address.family == socket.AF_INET:
            return address.address
    return False
