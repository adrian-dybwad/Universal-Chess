# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fixtures shared by the Lichess player tests."""

import pytest

from universalchess.board.settings import Settings


@pytest.fixture
def config_files(tmp_path, monkeypatch):
    """Empty settings and defaults files in ``tmp_path``, so accounts saved by a test stay there."""
    cfg = tmp_path / "centaur.ini"
    defcfg = tmp_path / "defaults.ini"
    defcfg.write_text("")
    monkeypatch.setattr(Settings, "configfile", str(cfg))
    monkeypatch.setattr(Settings, "defconfigfile", str(defcfg))
    return cfg, defcfg
