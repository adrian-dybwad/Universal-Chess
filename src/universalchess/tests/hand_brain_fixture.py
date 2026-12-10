# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Start a ``HandBrainPlayer`` on a given engine handle, for tests.

The player acquires its engine from the registry passed to its constructor, so
a test hands it a fake registry instead of loading a UCI binary. The configured
``engine_path`` must exist, because the player checks it before acquiring.
"""

from universalchess.players.base import PlayerState
from universalchess.players.hand_brain import HandBrainConfig, HandBrainPlayer
from universalchess.tests.engine_fixture import FakeEngineRegistry


def start_on(handle: object, config: HandBrainConfig) -> HandBrainPlayer:
    """A player started on ``handle``; ``config.engine_path`` must exist."""
    player = HandBrainPlayer(config, engine_registry=FakeEngineRegistry(handle))
    assert player.start()
    assert player.state == PlayerState.READY
    return player
