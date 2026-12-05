"""Start an engine-backed player on a given engine handle, for tests.

The engine players acquire their engine from the registry passed to their
constructor, so a test hands them a fake registry instead of loading a UCI
binary. The configured ``engine_path`` must exist, because a player checks it
before acquiring.
"""

import time
from collections.abc import Callable
from pathlib import Path

from universalchess.players.base import PlayerState
from universalchess.players.engine import EnginePlayer, EnginePlayerConfig

# Long enough that a loaded machine still reaches the condition, short enough
# that a genuine regression fails the run rather than hanging it. The waits below
# return as soon as the condition holds, so raising this costs a failing run only.
WAIT_TIMEOUT_SECONDS = 10.0
_POLL_INTERVAL_SECONDS = 0.005
# Not an engine this repository ships, so seeding a UCI config for it finds no
# binary to probe and the player starts at the engine's defaults.
MOCK_ENGINE_NAME = "mock_engine"


def wait_until(predicate: Callable[[], bool], timeout: float = WAIT_TIMEOUT_SECONDS) -> bool:
    """Poll until predicate holds or the deadline passes; report whether it held.

    The engine search runs on a daemon thread, so a test that instead slept for a
    fixed interval passed only while the runner happened to schedule that thread
    inside the chosen window. On a loaded CI runner the reverse-mode
    recalculation landed 310 ms after a 300 ms sleep, and the test read the
    pending move before the thread had set it and reported that no move existed.
    Waiting on the condition removes the dependency on scheduling latency while
    still failing when the condition never holds.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(_POLL_INTERVAL_SECONDS)
    return predicate()


class FakeEngineRegistry:
    """Hands out one engine handle at once and records what is released."""

    def __init__(self, handle: object) -> None:
        self.handle = handle
        self.released: list = []

    def acquire_async(self, _path: str, on_ready, on_error) -> None:  # noqa: ARG002
        on_ready(self.handle)

    def acquire_dedicated(self, _path: str) -> object:
        return self.handle

    def release(self, handle: object) -> None:
        self.released.append(handle)


def engine_binary(directory: Path) -> Path:
    """An empty file standing in for the engine executable the player looks for."""
    path = directory / MOCK_ENGINE_NAME
    path.touch()
    return path


def start_engine_player(
    handle: object,
    directory: Path,
    *,
    registry: FakeEngineRegistry | None = None,
    **config_fields,
) -> EnginePlayer:
    """An ``EnginePlayer`` started on ``handle``, with its binary stand-in in ``directory``."""
    config = EnginePlayerConfig(
        engine_name=MOCK_ENGINE_NAME,
        engine_path=str(engine_binary(directory)),
        **config_fields,
    )
    player = EnginePlayer(config, engine_registry=registry or FakeEngineRegistry(handle))
    assert player.start()
    assert wait_until(lambda: player.state == PlayerState.READY)
    return player
