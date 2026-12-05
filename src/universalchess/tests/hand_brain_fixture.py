"""Start a ``HandBrainPlayer`` on a given engine handle, for tests.

The player acquires its engine from the registry passed to its constructor, so
a test hands it a fake registry instead of loading a UCI binary. The configured
``engine_path`` must exist, because the player checks it before acquiring.
"""

import time
from collections.abc import Callable
from pathlib import Path

from universalchess.players.base import PlayerState
from universalchess.players.hand_brain import HandBrainConfig, HandBrainPlayer

# Long enough that a loaded machine still reaches the condition, short enough
# that a genuine regression fails the run rather than hanging it. The waits below
# return as soon as the condition holds, so raising this costs a failing run only.
WAIT_TIMEOUT_SECONDS = 10.0
_POLL_INTERVAL_SECONDS = 0.005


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

    def release(self, handle: object) -> None:
        self.released.append(handle)


def engine_binary(directory: Path) -> Path:
    """An empty file standing in for the engine executable the player looks for."""
    path = directory / "mock_engine"
    path.touch()
    return path


def start_on(handle: object, config: HandBrainConfig) -> HandBrainPlayer:
    """A player started on ``handle``; ``config.engine_path`` must exist."""
    player = HandBrainPlayer(config, engine_registry=FakeEngineRegistry(handle))
    assert player.start()
    assert player.state == PlayerState.READY
    return player
