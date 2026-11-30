"""Controllers module.

Manages how games are controlled - whether from local players or external apps.
"""

from .base import GameController
from .local import LocalController
from .remote import (
    RemoteController,
    CLIENT_UNKNOWN,
    CLIENT_MILLENNIUM,
    CLIENT_PEGASUS,
    CLIENT_CHESSNUT,
)
from .manager import ControllerManager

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
