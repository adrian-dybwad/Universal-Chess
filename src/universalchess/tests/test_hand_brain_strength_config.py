# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Hand+Brain generates its engine's strength settings on first use.

The engine player generates an engine's strength file (``<engine>.uci``) the
first time it plays one. The Hand+Brain player only read an existing file, so
on a fresh install, where the packaged Stockfish is never installed through the
app, a Hand+Brain game started before anything else had generated it ran the
brain with no options at all: not the Default strength, and not the shared
Hash, Threads and Syzygy settings that the file's options are merged with.
"""

import chess
import pytest
from chess.engine import Option

from universalchess.players.hand_brain import HandBrainConfig
from universalchess.services import uci_schema
from universalchess.tests.engine_fixture import engine_binary
from universalchess.tests.hand_brain_fixture import start_on

ENGINE = "eng"


class _RecordingHandle:
    """An engine handle that records the options it is configured with."""

    path = "fake-engine"

    def __init__(self):
        self.configured: list[dict] = []

    def configure(self, options):
        self.configured.append(dict(options))


@pytest.fixture
def fresh_install(monkeypatch, tmp_path):
    """An installed engine whose strength file has not been generated yet.

    Returns the path the strength file is generated at. The config directory is
    a temp directory, the engine lookup finds a stand-in binary, and the probe
    reports a strength cap instead of launching a process.
    """
    binary = engine_binary(tmp_path)
    monkeypatch.setattr(uci_schema, "CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(uci_schema, "get_engine_path", lambda _name: str(binary))
    monkeypatch.setattr(
        uci_schema,
        "probe_options",
        lambda _path: [
            Option(
                name="UCI_LimitStrength", type="check", default=False, min=None, max=None, var=[]
            ),
            Option(name="UCI_Elo", type="spin", default=1500, min=1400, max=1800, var=[]),
        ],
    )
    return tmp_path / "config" / "engines" / f"{ENGINE}.uci", binary


def test_a_first_game_generates_and_applies_the_default_strength(fresh_install):
    """The first Hand+Brain game generates the strength file and plays at Default.

    Why: on a fresh install the brain's engine ran with no options at all. How
    the regression manifests: no strength file is written and the engine is
    never configured, so ``configured`` is empty.
    """
    strength_file, binary = fresh_install
    handle = _RecordingHandle()

    start_on(
        handle,
        HandBrainConfig(color=chess.WHITE, engine_name=ENGINE, engine_path=str(binary)),
    )

    assert strength_file.exists()
    assert len(handle.configured) == 1
    assert handle.configured[0]["UCI_LimitStrength"] == "false"
