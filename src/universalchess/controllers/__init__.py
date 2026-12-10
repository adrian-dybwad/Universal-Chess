# Copyright (C) 2025 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Controllers module.

Manages how games are controlled - whether from local players or external apps.
"""

from .base import GameController
from .local import LocalController
from .manager import ControllerManager
from .remote import (
    CLIENT_CHESSNUT,
    CLIENT_MILLENNIUM,
    CLIENT_PEGASUS,
    CLIENT_UNKNOWN,
    RemoteController,
)

__all__ = [
    "CLIENT_CHESSNUT",
    "CLIENT_MILLENNIUM",
    "CLIENT_PEGASUS",
    "CLIENT_UNKNOWN",
    "ControllerManager",
    "GameController",
    "LocalController",
    "RemoteController",
]
