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

import pytest

from universalchess.db import models, uri

IN_MEMORY_URI = "sqlite:///:memory:"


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
