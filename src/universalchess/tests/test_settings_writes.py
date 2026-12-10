# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Saving settings to centaur.ini, and reporting a save that did not happen.

A save that cannot reach the disk raises ``SettingsWriteError``. It used to
return False, and 17 of the 33 places that wrote settings dropped that answer,
so a save the card refused was reported as done -- an account deletion among
them, leaving the Lichess token on disk. A value containing ``%`` could not
be saved at all: configparser's interpolation rejected it, and a catch-all
turned that into a silent False.
"""

import errno
import logging
import os

import pytest

from universalchess.board import settings as settings_module
from universalchess.board.settings import Settings, SettingsWriteError
from universalchess.players import root_moves_stats
from universalchess.services import game_broadcast
from universalchess.utils.session_state import SESSION_STATE_SECTION, SessionSnapshot
from universalchess.utils.settings_persistence import (
    MenuContext,
    clear_section,
    load_str,
    save_setting,
)

SECTION = "game"
KEY = "player_name"
PERCENT_VALUE = "100% Bobby"
PERCENT_MENU = "Strength 50%"
READ_ONLY_DIRECTORY_MODE = 0o500
WRITABLE_DIRECTORY_MODE = 0o700
_NULL_CORRUPTION = b"\x00" * 151


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """Point Settings at a live config in a writable directory with no defaults file."""
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(Settings, "configfile", str(directory / "centaur.ini"))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))
    return directory


def test_a_value_with_a_percent_sign_is_saved_and_read_back(config_dir):
    """A setting containing % is saved and read back unchanged.

    Why: configparser's interpolation rejected % on write, and save_setting
    turned the ValueError into False, so a player name like this was never
    saved. How the regression manifests: save_setting raises, or the value
    read back differs.
    """
    del config_dir

    save_setting(SECTION, KEY, PERCENT_VALUE, broadcast=False)
    assert load_str(SECTION, KEY) == PERCENT_VALUE


def test_a_menu_position_with_a_percent_sign_is_restored(config_dir):
    """A menu path through an entry named with % is saved and restored.

    Why: the menu position is saved on every navigation through save_setting,
    so a % in a menu name lost the position the next launch restores. How the
    regression manifests: the loaded path is empty or differs.
    """
    del config_dir
    MenuContext().push(PERCENT_MENU)

    restored = MenuContext.load()

    assert restored.path_stack == [PERCENT_MENU]


def _remove_directory(directory, _monkeypatch):
    directory.rmdir()


def _make_read_only(directory, _monkeypatch):
    directory.chmod(READ_ONLY_DIRECTORY_MODE)


def _refuse_replace(_directory, monkeypatch):
    def refuse(_source, _target):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(settings_module.os, "replace", refuse)


def _refuse_temporary_file(_directory, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(settings_module.tempfile, "mkstemp", refuse)


@pytest.fixture
def break_writes(config_dir, monkeypatch, request):
    """Make writes to the config fail as ``request.param`` says, and undo it after."""
    if request.param is _make_read_only and os.geteuid() == 0:
        pytest.skip("root writes to a read-only directory")
    yield lambda: request.param(config_dir, monkeypatch)
    if config_dir.exists():
        config_dir.chmod(WRITABLE_DIRECTORY_MODE)


# How each refusal reaches the writer: a missing directory is found before any
# write is attempted, so it has no OSError behind it.
REFUSALS = [
    pytest.param(_remove_directory, type(None), id="missing"),
    pytest.param(_make_read_only, OSError, id="read-only"),
    pytest.param(_refuse_replace, OSError, id="replace-refused"),
    pytest.param(_refuse_temporary_file, OSError, id="temporary-file-refused"),
]


def _files_beside_the_config(config_dir):
    return sorted(p.name for p in config_dir.iterdir()) if config_dir.exists() else []


@pytest.mark.parametrize(("break_writes", "cause"), REFUSALS, indirect=["break_writes"])
@pytest.mark.parametrize(
    "save",
    [
        pytest.param(
            lambda: save_setting(SECTION, KEY, "Bobby", broadcast=False), id="save_setting"
        ),
        pytest.param(lambda: Settings.write(SECTION, KEY, "Bobby"), id="Settings.write"),
    ],
)
def test_a_save_that_cannot_reach_the_disk_raises(config_dir, break_writes, cause, save):
    """A save the filesystem refuses raises SettingsWriteError and leaves nothing behind.

    Why: the refusal was a False return that most callers dropped, so the
    save was reported as done. How the regression manifests: no exception, a
    different exception, the OSError missing as the cause, the value on disk,
    or a temporary file left in the config directory.
    """
    break_writes()

    with pytest.raises(SettingsWriteError) as refused:
        save()

    assert isinstance(refused.value.__cause__, cause)
    assert load_str(SECTION, KEY) == ""
    assert _files_beside_the_config(config_dir) == []


@pytest.mark.parametrize(
    "break_writes",
    [_make_read_only, _refuse_replace],
    ids=["read-only", "replace-refused"],
    indirect=True,
)
def test_a_clear_that_cannot_reach_the_disk_raises(break_writes):
    """Clearing a saved section whose config cannot be written raises and keeps the value.

    Why: clear_section reported the refusal as False, which its caller had
    to remember to check. How the regression manifests: no exception, or the
    saved value is gone from the file.
    """
    save_setting(SECTION, KEY, "Bobby", broadcast=False)
    break_writes()

    with pytest.raises(SettingsWriteError):
        clear_section(SECTION)
    assert load_str(SECTION, KEY) == "Bobby"


def test_clearing_a_section_of_a_corrupt_config_recovers_it(config_dir):
    """Clearing a section of a corrupt config restores the file and clears the section.

    Why: clear_section parsed the file itself, without the recovery every
    other settings read uses, so a corrupt file raised and was reported as a
    failed clear. How the regression manifests: the clear raises, or the file
    is left unparseable.
    """
    (config_dir / "centaur.ini").write_bytes(_NULL_CORRUPTION)

    clear_section(SECTION)
    assert Settings.get_config().has_option(SECTION, KEY) is False


@pytest.mark.parametrize(
    "break_writes",
    [_remove_directory, _refuse_replace],
    ids=["missing", "replace-refused"],
    indirect=True,
)
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda: MenuContext().push("Settings"), id="menu-position"),
        pytest.param(lambda: SessionSnapshot().save(), id="session-snapshot"),
        pytest.param(
            lambda: root_moves_stats.record("stockfish", success=True),
            id="hand-brain-statistics",
        ),
    ],
)
def test_a_best_effort_write_that_is_refused_is_logged_and_does_not_raise(
    break_writes, caplog, write
):
    """The menu position, session snapshot and Hand+Brain statistics survive a refused write.

    Why: each is bookkeeping written from the main loop or the engine thread,
    where a SettingsWriteError would end the app or abandon a hint. How the
    regression manifests: the error escapes, or the refusal is logged other
    than once at warning.
    """
    break_writes()

    with caplog.at_level(logging.WARNING):
        write()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1, [r.getMessage() for r in caplog.records]


@pytest.mark.parametrize(
    ("write", "section", "keys"),
    [
        pytest.param(
            lambda: MenuContext().push("Settings"),
            "MenuState",
            ["path", "rows"],
            id="menu-position",
        ),
        pytest.param(
            lambda: SessionSnapshot().save(),
            SESSION_STATE_SECTION,
            ["analysis_selection", "app_view", "game_db_id", "restore_attempts"],
            id="session-snapshot",
        ),
    ],
)
def test_bookkeeping_is_saved_in_one_write_and_announced_to_nobody(
    config_dir, monkeypatch, write, section, keys
):
    """The menu position and session snapshot replace the file once and broadcast nothing.

    Why: the menu position is saved on every menu step, and it broadcast
    settings_changed once per key, so every open web page refetched all its
    settings twice each time the board's cursor moved, for a value no page
    shows. Each key was also its own fsync'd replace of the file, so a refusal
    between two of them left the keys out of step. How the regression
    manifests: more than one replace, a broadcast recorded, or a key missing.
    """
    del config_dir
    real_replace = settings_module.os.replace
    replaced, broadcasts = [], []

    def recorded_replace(source, target):
        replaced.append(target)
        real_replace(source, target)

    monkeypatch.setattr(settings_module.os, "replace", recorded_replace)
    monkeypatch.setattr(
        game_broadcast, "broadcast_settings_changed", lambda: broadcasts.append(section)
    )

    write()

    assert replaced == [Settings.configfile]
    assert broadcasts == []
    assert sorted(Settings.get_config().options(section)) == keys
