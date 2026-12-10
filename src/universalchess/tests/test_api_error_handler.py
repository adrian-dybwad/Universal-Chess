# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""HTTP contract for unexpected errors in the web app's routes.

Routes do not catch ``Exception`` themselves. An unexpected error reaches Flask,
which logs the traceback; one application-wide ``InternalServerError`` handler
turns it into the generic JSON 500 for ``/api/`` paths, so no exception text
reaches the client (CWE-209). In testing mode Flask raises the error into the
test instead, so a broken fake or a programming error fails the test rather than
passing as a 500.
"""

import importlib
import logging
import sys

import pytest

from universalchess.tests.webapp_fixture import make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

from PIL import Image

_orig_image_open = Image.open
Image.open = lambda *_a, **_k: Image.new("RGBA", (8, 8))
try:
    if "universalchess.web.app" in sys.modules:
        webapp = importlib.reload(sys.modules["universalchess.web.app"])
    else:
        import universalchess.web.app as webapp
finally:
    Image.open = _orig_image_open

SECRET_DETAIL = "/var/lib/secret/centaur.db is locked"
GENERIC_BODY = {"success": False, "error": "Internal server error"}


class UnexpectedRouteError(RuntimeError):
    """Stands in for a programming error or an unanticipated failure in a route."""


def _raise_unexpected(*_args, **_kwargs):
    raise UnexpectedRouteError(SECRET_DETAIL)


def _command_failing_on(failing_command):
    """Fake send_board_command that fails only the route's own command.

    Every POST under /api/ also sends ``reset_inactivity`` after the response is
    built; failing that too would test the after-request hook, not the route.
    """

    def send(command, params=None):
        if command == failing_command:
            _raise_unexpected(params)
        return False

    return send


SEND_BOARD_COMMAND = "universalchess.services.game_broadcast.send_board_command"

# Each entry is (method, path, dotted attribute to make fail, its failing fake).
# They cover the three shapes a route takes: work done in the route itself, a
# board command sent from the route, and a board command sent through the shared
# _system_board_action helper.
FAILING_ROUTES = [
    pytest.param(
        "GET",
        "/api/settings",
        "universalchess.web.app.get_all_settings",
        _raise_unexpected,
        id="direct",
    ),
    pytest.param(
        "POST",
        "/api/board/abort-game",
        SEND_BOARD_COMMAND,
        _command_failing_on("abort_game"),
        id="board-command",
    ),
    pytest.param(
        "POST",
        "/api/system/reset",
        SEND_BOARD_COMMAND,
        _command_failing_on("reset_settings"),
        id="system-action-helper",
    ),
]


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture
def authed(monkeypatch):
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")


@pytest.fixture
def production_errors(monkeypatch):
    """Convert unhandled errors into responses, as the deployed app does."""
    monkeypatch.setitem(webapp.app.config, "PROPAGATE_EXCEPTIONS", False)


@pytest.mark.usefixtures("authed")
@pytest.mark.parametrize(("method", "path", "target", "failing"), FAILING_ROUTES)
def test_unexpected_route_error_reaches_the_test(
    client, monkeypatch, method, path, target, failing
):
    """An unexpected error in a route must not be turned into a response by the route.

    Why: a per-route ``except Exception`` converted every error, including a fake
    called with the wrong arguments, into a 500 that a test asserting on the
    failure path accepted as correct. How the regression manifests: the request
    returns a 500 response, so ``pytest.raises`` reports that nothing was raised.
    """
    monkeypatch.setattr(target, failing)

    with pytest.raises(UnexpectedRouteError):
        client.open(path, method=method)


@pytest.mark.usefixtures("authed", "production_errors")
@pytest.mark.parametrize(("method", "path", "target", "failing"), FAILING_ROUTES)
def test_unexpected_api_error_is_a_generic_json_500_with_the_traceback_logged(
    client, monkeypatch, caplog, method, path, target, failing
):
    """In production an unexpected API error is the fixed JSON 500, logged in full.

    Why: the browser must never see the exception text (CWE-209), and the
    operator must still get the traceback. How the regression manifests: the
    body is Flask's HTML error page or contains the secret detail, or no ERROR
    record with exception info names the request path.
    """
    monkeypatch.setattr(target, failing)

    with caplog.at_level(logging.ERROR, logger=webapp.app.logger.name):
        resp = client.open(path, method=method)

    assert resp.status_code == 500
    assert resp.get_json() == GENERIC_BODY
    assert SECRET_DETAIL not in resp.get_data(as_text=True)
    logged = [r for r in caplog.records if r.exc_info and r.exc_info[0] is UnexpectedRouteError]
    assert len(logged) == 1
    assert logged[0].levelno == logging.ERROR
    assert path in logged[0].getMessage()


@pytest.mark.usefixtures("authed", "production_errors")
def test_http_error_raised_inside_an_api_route_keeps_its_status(client):
    """A client error raised by Flask inside a route is not rewritten as a 500.

    Why: ``request.get_json()`` raises 415 Unsupported Media Type for a body that
    is not JSON; a route-wide ``except Exception`` caught that and answered 500,
    blaming the server for a malformed request. How the regression manifests:
    the status is 500 instead of 415.
    """
    resp = client.post("/api/settings", data="not json", content_type="text/plain")

    assert resp.status_code == 415


@pytest.mark.usefixtures("production_errors")
def test_unexpected_page_error_keeps_flasks_default_500(client, monkeypatch):
    """Only ``/api/`` paths answer with JSON; other routes keep Flask's error page.

    Why: the JSON body is the API's contract, and a page route answering JSON
    would be shown to the user as raw text. How the regression manifests: the
    response parses as the generic JSON body instead of being HTML.
    """
    monkeypatch.setattr(webapp, "get_current_placement", _raise_unexpected)

    resp = client.get("/fen")

    assert resp.status_code == 500
    assert resp.mimetype == "text/html"
    assert SECRET_DETAIL not in resp.get_data(as_text=True)
