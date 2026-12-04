"""How the WebDAV share reports operations that fail.

A WebDAV client (Finder, Windows Explorer, Cyberduck) trusts the status code: a
2xx tells it the file was deleted, moved or written. Failures are therefore
answered with a status that says so -- 404 for a missing target, 409 when the
filesystem refuses, 500 when the disk or database fails -- and never with
success.
"""

import pytest
from sqlalchemy.exc import OperationalError

from universalchess.tests.webapp_fixture import load_webapp, make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

webapp = load_webapp()

NOT_FOUND = 404
CONFLICT = 409
FORBIDDEN = 403
SERVER_ERROR = 500


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture(autouse=True)
def authed(monkeypatch):
    monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))


@pytest.fixture
def root(monkeypatch, tmp_path):
    """The WebDAV share's root directory."""
    monkeypatch.setattr(webapp, "WEBDAV_BASE_PATH", str(tmp_path))
    return tmp_path


@pytest.fixture
def production_errors(monkeypatch):
    """Convert unhandled errors into responses, as the deployed app does."""
    monkeypatch.setitem(webapp.app.config, "PROPAGATE_EXCEPTIONS", False)


def _move(client, source, destination):
    return client.open(source, method="MOVE", headers={"Destination": destination})


class TestDelete:
    def test_missing_target_is_not_found(self, client, root):
        """Deleting a path that does not exist is 404, not success.

        Why: the client removes the item from its view on a 2xx, hiding that the
        path was wrong. How the regression manifests: 200 instead of 404.
        """
        assert client.delete("/absent.txt").status_code == NOT_FOUND
        assert list(root.iterdir()) == []

    def test_refused_delete_is_a_conflict_and_leaves_the_directory(self, client, root):
        """A directory rmdir refuses (not empty) is 409 and stays on disk.

        Why: the error was swallowed and 200 returned, so the client showed the
        folder as deleted while it was still there. How the regression
        manifests: 200 instead of 409.
        """
        (root / "games").mkdir()
        (root / "games" / "keep.pgn").write_text("1. e4")

        assert client.delete("/games").status_code == CONFLICT
        assert (root / "games" / "keep.pgn").read_text() == "1. e4"

    def test_existing_file_is_deleted(self, client, root):
        """A plain delete still succeeds and removes the file.

        Guards the success path against the new failure handling. How the
        regression manifests: a non-2xx status, or the file still exists.
        """
        (root / "old.txt").write_text("x")

        assert client.delete("/old.txt").status_code == 200
        assert not (root / "old.txt").exists()


class TestMove:
    def test_missing_source_is_not_found(self, client, root):
        """Moving a path that does not exist is 404, not success.

        How the regression manifests: 200 although nothing moved.
        """
        assert _move(client, "/absent.txt", "/renamed.txt").status_code == NOT_FOUND
        assert list(root.iterdir()) == []

    def test_refused_move_is_a_conflict_and_leaves_the_source(self, client, root):
        """A rename the filesystem refuses (missing destination folder) is 409.

        Why: RFC 4918 answers a MOVE into a missing parent collection with 409;
        the error was swallowed and 200 returned, so the client showed the file
        under its new name. How the regression manifests: 200 instead of 409.
        """
        (root / "game.pgn").write_text("1. d4")

        response = _move(client, "/game.pgn", "/no-such-folder/game.pgn")

        assert response.status_code == CONFLICT
        assert (root / "game.pgn").read_text() == "1. d4"

    def test_existing_file_is_moved(self, client, root):
        """A plain move still succeeds and renames the file.

        How the regression manifests: a non-2xx status, or the file is not at
        its new name.
        """
        (root / "a.txt").write_text("a")

        assert _move(client, "/a.txt", "/b.txt").status_code == 200
        assert (root / "b.txt").read_text() == "a"
        assert not (root / "a.txt").exists()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        pytest.param("PUT", "/blocker/new.txt", id="put-under-a-file"),
        pytest.param("MKCOL", "/blocker/sub", id="mkcol-under-a-file"),
    ],
)
def test_write_the_filesystem_refuses_is_a_server_error(client, root, method, path):
    """A write that fails on disk is 500 and creates nothing.

    Why: guards the narrowed handlers -- the OSError raised when a parent path
    is a file must still be answered, not escape the request. How the
    regression manifests: an exception, or a 2xx.
    """
    (root / "blocker").write_text("a file, not a folder")

    assert client.open(path, method=method, data=b"body").status_code == SERVER_ERROR
    assert (root / "blocker").read_text() == "a file, not a folder"


@pytest.mark.parametrize("method", ["PUT", "MKCOL", "DELETE"])
def test_encoded_nul_in_the_path_is_forbidden(client, root, method):
    """A ``%00`` in the path is refused like any other unusable path.

    Why: the decoded NUL made os.path.realpath raise ValueError inside the
    path guard. How the regression manifests: an exception instead of 403.
    """
    assert client.open("/evil%00.txt", method=method, data=b"x").status_code == FORBIDDEN
    assert list(root.iterdir()) == []


class _FailingSession:
    """A database session whose queries fail, as a locked or corrupt database does."""

    def execute(self, *_args, **_kwargs):
        raise OperationalError("SELECT", {}, Exception("database is locked"))

    def close(self):
        pass


@pytest.mark.usefixtures("root", "production_errors")
@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        pytest.param("PROPFIND", "/PGNs", {"Depth": "1"}, id="list-games"),
        pytest.param("PROPFIND", "/PGNs/7_game.pgn", {}, id="game-properties"),
        pytest.param("GET", "/PGNs/7_game.pgn", {}, id="download-game"),
    ],
)
def test_database_failure_in_the_pgn_folder_is_a_server_error(
    client, monkeypatch, method, path, headers
):
    """A failing database is a 500, not an empty folder or a missing game.

    Why: the handlers swallowed every exception, so a locked database showed
    the PGN folder as empty and every game as 404 -- the client reported the
    games gone. How the regression manifests: 207 with no games, or 404.
    """
    monkeypatch.setattr(webapp, "get_db_session", _FailingSession)

    assert client.open(path, method=method, headers=headers).status_code == SERVER_ERROR
