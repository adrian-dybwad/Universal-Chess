# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Reading and saving the board's sound settings in centaur.ini.

The settings layer resolves a missing file or key to the caller's default,
restores a corrupt file from the bundled defaults, and reports a save that did
not reach the disk by returning False. The sound settings caught every
exception around each read and save, which covered none of those cases and
hid defects as "sound on"; and a refused save was reported as saved, because
the result of the write was ignored.
"""

from types import SimpleNamespace

import pytest

from universalchess.board.settings import Settings, SettingsWriteError
from universalchess.epaper import sound_settings

SECTION = "sound"


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """Point Settings at a live config in ``tmp_path/config``, with no defaults file."""
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(Settings, "configfile", str(directory / "centaur.ini"))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))
    return directory


def _write_sound(config_dir, **values: str) -> None:
    lines = "".join(f"{key} = {value}\n" for key, value in values.items())
    (config_dir / "centaur.ini").write_text(f"[{SECTION}]\n{lines}", encoding="utf-8")


BEEP_CASES = [
    SimpleNamespace(written={}, event="key_press", expected=True),
    SimpleNamespace(written={}, event="piece_event", expected=False),
    SimpleNamespace(written={"sound": "off", "key_press": "on"}, event="key_press", expected=False),
    SimpleNamespace(written={"sound": "on", "error": "off"}, event="error", expected=False),
    SimpleNamespace(written={"sound": "ON", "game_event": "On"}, event="game_event", expected=True),
]


@pytest.mark.parametrize(
    "case",
    BEEP_CASES,
    ids=["default-on", "default-off", "master-off", "event-off", "any-case"],
)
def test_a_beep_follows_the_master_switch_and_its_event_setting(config_dir, case):
    """A beep plays only when the master switch and its event's setting are on.

    Why: each read sat behind a catch-all that appeared to cover a missing or
    unreadable setting; the settings layer answers those itself. How the
    regression manifests: a disabled sound beeps, or a missing key raises.
    """
    _write_sound(config_dir, **case.written)

    assert sound_settings.should_beep_for(case.event) is case.expected


def test_a_saved_sound_setting_is_read_back(config_dir):
    """A saved setting reports success and is what the next read returns.

    How the regression manifests: the save reports failure, or the old value
    is read back.
    """
    del config_dir

    assert sound_settings.set_sound_setting("piece_event", enabled=True) is True
    assert sound_settings.get_sound_setting("piece_event") is True


def test_a_sound_setting_the_filesystem_refuses_raises(config_dir):
    """A save that cannot reach the disk raises and leaves the setting unchanged.

    Why: the board's sound menu ignored the False this returned, so a refused
    save showed the toggle as changed. How the regression manifests: no
    SettingsWriteError, or the new value is read back.
    """
    config_dir.rmdir()

    with pytest.raises(SettingsWriteError):
        sound_settings.set_sound_setting("piece_event", enabled=True)
    assert sound_settings.get_sound_setting("piece_event") is False
