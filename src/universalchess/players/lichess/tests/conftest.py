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
