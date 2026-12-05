"""Saving settings to centaur.ini, and reporting a save that did not happen.

``save_setting`` and ``clear_section`` return whether the change reached the
disk, and callers act on that answer. They caught every exception and returned
False, while the write path below them logged a failed write and returned
nothing, so a save that never reached the disk was reported as done. A value
containing ``%`` could not be saved at all: configparser's interpolation
rejected it, and the catch-all turned that into a silent False.
"""

import errno
import os

import pytest

from universalchess.board import settings as settings_module
from universalchess.board.settings import Settings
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
    saved. How the regression manifests: save_setting returns False, or the
    value read back differs.
    """
    del config_dir

    assert save_setting(SECTION, KEY, PERCENT_VALUE, broadcast=False) is True
    assert load_str(SECTION, KEY) == PERCENT_VALUE


def test_a_menu_position_with_a_percent_sign_is_restored(config_dir):
    """A menu path through an entry named with % is saved and restored.

    Why: the menu position is saved on every navigation through save_setting,
    so a % in a menu name lost the position the next launch restores. How the
    regression manifests: the loaded path is empty or differs.
    """
    del config_dir
    MenuContext().push(PERCENT_MENU, 2)

    restored = MenuContext.load()

    assert restored.path_stack == [PERCENT_MENU]
    assert restored.index_stack == [2]


def _remove_directory(directory, _monkeypatch):
    directory.rmdir()


def _make_read_only(directory, _monkeypatch):
    directory.chmod(READ_ONLY_DIRECTORY_MODE)


def _refuse_replace(_directory, monkeypatch):
    def refuse(_source, _target):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(settings_module.os, "replace", refuse)


@pytest.fixture
def break_writes(config_dir, monkeypatch, request):
    """Make writes to the config fail as ``request.param`` says, and undo it after."""
    if request.param is _make_read_only and os.geteuid() == 0:
        pytest.skip("root writes to a read-only directory")
    yield lambda: request.param(config_dir, monkeypatch)
    if config_dir.exists():
        config_dir.chmod(WRITABLE_DIRECTORY_MODE)


@pytest.mark.parametrize(
    "break_writes",
    [_remove_directory, _make_read_only, _refuse_replace],
    ids=["missing", "read-only", "replace-refused"],
    indirect=True,
)
def test_a_save_that_cannot_reach_the_disk_is_reported(break_writes, caplog):
    """A save the filesystem refuses returns False and logs an error.

    Why: a missing directory and a refused replace were logged while
    save_setting still returned True, and the temporary-file creation sat
    outside the write's error handling. How the regression manifests: True is
    returned, an error escapes, or no error is logged.
    """
    break_writes()

    assert save_setting(SECTION, KEY, "Bobby", broadcast=False) is False
    assert Settings.write(SECTION, KEY, "Bobby") is False
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize(
    "break_writes",
    [_make_read_only, _refuse_replace],
    ids=["read-only", "replace-refused"],
    indirect=True,
)
def test_a_clear_that_cannot_reach_the_disk_is_reported(break_writes):
    """Clearing a saved section whose config cannot be written returns False.

    Why: clear_section ignored the write's outcome and returned True. How the
    regression manifests: True is returned, or an error escapes.
    """
    assert save_setting(SECTION, KEY, "Bobby", broadcast=False) is True
    break_writes()

    assert clear_section(SECTION) is False


def test_clearing_a_section_of_a_corrupt_config_recovers_it(config_dir):
    """Clearing a section of a corrupt config restores the file and clears the section.

    Why: clear_section parsed the file itself, without the recovery every
    other settings read uses, so a corrupt file raised and was reported as a
    failed clear. How the regression manifests: False is returned, or the
    file is left unparseable.
    """
    (config_dir / "centaur.ini").write_bytes(_NULL_CORRUPTION)

    assert clear_section(SECTION) is True
    assert Settings.get_config().has_option(SECTION, KEY) is False
