# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How a lost settings file or a save the filesystem refused is logged.

Why these tests exist
---------------------
Each failure below loses the user's settings or leaves the board without its
shipped defaults while a read carries on, so the log is the only place it is
reported. Each was logged as one error line carrying the exception's message
and no traceback, so the log did not say which call failed -- creating the
directory, opening the defaults, writing the restored file -- or where the
parser stopped. Each is now logged at error with its traceback. A save that
cannot be written raises instead, and is covered by test_settings_writes.
"""

import errno
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from universalchess.board import settings as settings_module
from universalchess.board.settings import CORRUPT_CONFIG_ERRORS, Settings, SettingsWriteError

VALID_DEFAULTS = "[sound]\nsound = on\n"
# A live config with a section but none of the keys the scenarios read, so a
# read falls through to the defaults file.
VALID_LIVE_WITHOUT_KEY = "[system]\n"
# The corruption observed on hardware after an unclean shutdown.
NULL_CORRUPTION = b"\x00" * 151


@dataclass(frozen=True)
class _Paths:
    live: Path
    defaults: Path


def _refuse(error_number: int) -> Callable[..., None]:
    def refuse(*_args, **_kwargs) -> None:
        raise OSError(error_number, "refused by the test")

    return refuse


def _corrupt_config_restored(paths: _Paths, _monkeypatch) -> None:
    paths.live.write_bytes(NULL_CORRUPTION)
    Settings.get_config()


def _corrupt_config_and_defaults(paths: _Paths, _monkeypatch) -> None:
    paths.live.write_bytes(NULL_CORRUPTION)
    paths.defaults.write_bytes(NULL_CORRUPTION)
    Settings.get_config()


def _corrupt_defaults_read(paths: _Paths, _monkeypatch) -> None:
    paths.live.write_text(VALID_LIVE_WITHOUT_KEY, encoding="utf-8")
    paths.defaults.write_bytes(NULL_CORRUPTION)
    Settings.read("sound", "sound", "fallback")


def _defaults_unreadable(paths: _Paths, _monkeypatch) -> None:
    paths.live.write_bytes(NULL_CORRUPTION)
    paths.defaults.unlink()
    paths.defaults.mkdir()
    Settings.get_config()


def _config_directory_refused(paths: _Paths, monkeypatch) -> None:
    paths.live.write_bytes(NULL_CORRUPTION)
    monkeypatch.setattr(settings_module.os, "makedirs", _refuse(errno.EACCES))
    Settings.get_config()


def _restore_write_refused(paths: _Paths, monkeypatch) -> None:
    paths.live.write_bytes(NULL_CORRUPTION)
    monkeypatch.setattr(settings_module.os, "replace", _refuse(errno.EIO))
    Settings.get_config()


# Each scenario, and the exception each error record must carry, in order.
SCENARIOS = [
    pytest.param(_corrupt_config_restored, [CORRUPT_CONFIG_ERRORS], id="config-restored"),
    # The restore copies the corrupt defaults, so the re-read fails too.
    pytest.param(
        _corrupt_config_and_defaults,
        [CORRUPT_CONFIG_ERRORS, CORRUPT_CONFIG_ERRORS],
        id="config-and-defaults-corrupt",
    ),
    pytest.param(_corrupt_defaults_read, [CORRUPT_CONFIG_ERRORS], id="defaults-corrupt"),
    pytest.param(_defaults_unreadable, [CORRUPT_CONFIG_ERRORS, OSError], id="defaults-unreadable"),
    # Nothing is restored, so the re-read meets the same corruption.
    pytest.param(
        _config_directory_refused,
        [CORRUPT_CONFIG_ERRORS, OSError, CORRUPT_CONFIG_ERRORS],
        id="directory-refused",
    ),
    # A read must not raise, so the refused restore is logged and the re-read
    # meets the same corruption.
    pytest.param(
        _restore_write_refused,
        [CORRUPT_CONFIG_ERRORS, SettingsWriteError, CORRUPT_CONFIG_ERRORS],
        id="restore-write-refused",
    ),
]


@pytest.fixture
def paths(tmp_path, monkeypatch) -> _Paths:
    """Point Settings at a live config and a valid defaults file under ``tmp_path``.

    Each test gets its own defaults path, so the parsed-defaults cache, which
    is keyed by path, never answers from another test's file.
    """
    live = tmp_path / "config" / "centaur.ini"
    live.parent.mkdir()
    defaults = tmp_path / "defaults" / "centaur.ini"
    defaults.parent.mkdir()
    defaults.write_text(VALID_DEFAULTS, encoding="utf-8")
    monkeypatch.setattr(Settings, "configfile", str(live))
    monkeypatch.setattr(Settings, "defconfigfile", str(defaults))
    return _Paths(live=live, defaults=defaults)


@pytest.mark.parametrize(("scenario", "expected_errors"), SCENARIOS)
def test_a_lost_settings_file_or_refused_save_is_logged_with_its_traceback(
    paths, monkeypatch, caplog, scenario, expected_errors
):
    """Every error record carries the exception that caused it.

    How a regression manifests: an error record has no exception attached
    (one line, no traceback), carries the wrong exception, or a failure is
    logged more or fewer times than once.
    """
    scenario(paths, monkeypatch)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == len(expected_errors)
    for record, error_types in zip(errors, expected_errors, strict=True):
        assert record.exc_info is not None, record.getMessage()
        assert isinstance(record.exc_info[1], error_types), record.getMessage()
