# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``UC_DATABASE_URI`` selects the database ahead of the settings file.

Why these tests exist:
    ``db.models`` builds a process-wide engine from ``get_database_uri()`` the
    first time it is imported. The test run chooses the in-memory database by
    setting ``UC_DATABASE_URI`` in ``conftest.py`` before any application
    import; before that, each test module replaced the function itself, and a
    test file run on its own opened the board's database under ``/opt``.

How a regression manifests:
    - The variable is ignored: the URI is the settings file's or the default
      under ``/opt``, not the one set.
    - An empty variable is returned as the URI and SQLAlchemy cannot parse it.
    - ``models.engine`` is not the in-memory database, so tests share or fail to
      open a file depending on which ran first.
"""

import sys
import types

import pytest

from universalchess.db import models, uri
from universalchess.paths import DB_DIR, DEFAULT_DB_FILE

IN_MEMORY_URI = "sqlite:///:memory:"
SETTINGS_MODULE = "universalchess.board.settings"


class _SettingsDefectError(Exception):
    """A failure ``Settings.read`` does not expect, standing in for a defect."""


def _use_settings_read(monkeypatch, read):
    """Clear the environment override and make ``Settings.read`` answer through ``read``."""
    monkeypatch.delenv(uri.DATABASE_URI_ENV)
    settings = types.SimpleNamespace(Settings=types.SimpleNamespace(read=read))
    monkeypatch.setitem(sys.modules, SETTINGS_MODULE, settings)


@pytest.mark.parametrize(
    "configured",
    ["sqlite:////tmp/universalchess-elsewhere.db", "postgresql://board@db.local/universalchess"],
)
def test_the_environment_variable_is_the_uri(monkeypatch, configured):
    monkeypatch.setenv(uri.DATABASE_URI_ENV, configured)

    assert uri.get_database_uri() == configured


def test_an_empty_environment_variable_is_ignored(monkeypatch):
    monkeypatch.delenv(uri.DATABASE_URI_ENV)
    unset = uri.get_database_uri()
    monkeypatch.setenv(uri.DATABASE_URI_ENV, "")

    assert uri.get_database_uri() == unset
    assert unset != ""


def test_the_shared_engine_is_the_in_memory_database():
    assert models.engine.url.render_as_string() == IN_MEMORY_URI


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        pytest.param("postgresql://board@db.local/uc", "postgresql://board@db.local/uc", id="uri"),
        pytest.param("games.db", f"sqlite:///{DB_DIR}/games.db", id="relative"),
        pytest.param("  ", f"sqlite:///{DEFAULT_DB_FILE}", id="blank"),
    ],
)
def test_the_settings_value_selects_the_database(monkeypatch, configured, expected):
    """With no environment override, the settings value decides the URI.

    Why: guards the settings path once nothing catches around it.

    How a regression manifests: a configured URI or relative file is ignored,
    or a blank value is used as a file name instead of the default database.
    """
    _use_settings_read(monkeypatch, lambda *_args: configured)

    assert uri.get_database_uri() == expected


def test_a_defect_reading_the_settings_raises_instead_of_choosing_the_default(monkeypatch):
    """A defect reading the settings is not taken to mean "use the default database".

    Why: every exception around ``Settings.read`` -- which already recovers
    from a corrupt or missing file itself -- fell back to the default SQLite
    file, so a board configured for another database silently wrote its games
    to the wrong one.

    How a regression manifests: the call returns the default ``sqlite:///``
    URI instead of raising.
    """

    def read(*_args):
        raise _SettingsDefectError

    _use_settings_read(monkeypatch, read)

    with pytest.raises(_SettingsDefectError):
        uri.get_database_uri()
