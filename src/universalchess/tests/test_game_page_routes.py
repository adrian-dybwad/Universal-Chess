# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the legacy game routes answer bad ids and a failing database.

``/getgames/<page>`` and ``/getgif/<id>`` take a number in the URL. A segment
that is not a number is a request for something that does not exist (404); a
database that fails is the server's problem (500) and must not read as "no
such game".
"""

import pytest
from sqlalchemy.exc import OperationalError

from universalchess.tests.webapp_fixture import load_webapp, make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

webapp = load_webapp()


@pytest.fixture
def client(monkeypatch):
    """A client whose requests are logged in, as reading a stored game requires.

    System login goes through PAM, which a test cannot use, so the check is
    replaced at that boundary.
    """
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    return make_test_client(webapp)


class _FailingSession:
    """A database session whose queries fail, as a locked or corrupt database does."""

    def execute(self, *_args, **_kwargs):
        raise OperationalError("SELECT", {}, Exception("database is locked"))

    def close(self):
        pass


@pytest.mark.parametrize("path", ["/getgames/abc", "/getgames/1.5", "/getgif/abc"])
def test_a_non_numeric_id_is_not_found(client, path):
    """A URL segment that is not a whole number is 404.

    Why: ``int(page)`` raised ValueError for /getgames, which became a server
    error. How the regression manifests: an exception or 500 instead of 404.
    """
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("path", ["/getgames/1", "/getgif/7"])
def test_a_database_failure_is_a_server_error(client, monkeypatch, path):
    """A failing database is a 500, not an empty page or a missing game.

    Why: /getgif swallowed every exception as 404, so a locked database looked
    like a deleted game. How the regression manifests: a 404 response instead
    of a server error.
    """
    monkeypatch.setattr(webapp, "get_db_session", _FailingSession)
    monkeypatch.setitem(webapp.app.config, "PROPAGATE_EXCEPTIONS", False)

    assert client.get(path).status_code == 500
