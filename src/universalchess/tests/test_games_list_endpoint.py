# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for GET /api/games (full game summary list for the Games side-nav).

The Games page groups games by month in a side-nav, so it needs every game's
summary in one response, newest first. These tests guard that contract: all
games are returned (not a 10-row page), ordered newest-first, with the summary
fields the client buckets and renders; and an empty database yields an empty
list rather than an error.
"""

import importlib
import sys

import pytest

from universalchess.tests.stored_time_fixture import naive_utc
from universalchess.tests.webapp_fixture import configure_for_testing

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


from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from universalchess.db import models  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    """Logged-in test client backed by a fresh in-memory DB and a factory to seed games.

    Reading stored games requires a login, and system login goes through PAM,
    which a test cannot use, so the check is replaced at that boundary.
    """
    engine = create_engine("sqlite:///:memory:")
    models.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(webapp, "get_db_session", lambda: Session())
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    configure_for_testing(webapp)

    def add_game(*, white, black, result, created_at=None, practice=None):
        session = Session()
        try:
            game = models.Game(
                white=white,
                black=black,
                result=result,
                source="test",
                created_at=created_at or naive_utc(2026, 7, 10, 1, 0, 0),
                practice=practice,
            )
            session.add(game)
            session.commit()
            return game.id
        finally:
            session.close()

    return webapp.app.test_client(), add_game


def test_returns_all_games_newest_first(client):
    # Seed more than one page (10) so a regression to paged behaviour is visible,
    # and assert descending id order. How a regression manifests: only 10 rows
    # come back, or they arrive oldest-first, breaking the sidebar's newest-first
    # month ordering. Ids must be JSON integers (GameRecord.id is a number and is
    # posted back to /api/games/delete); string ids make the order comparison fail.
    test_client, add_game = client
    ids = [add_game(white="W", black="B", result="1-0") for _ in range(12)]

    resp = test_client.get("/api/games")

    assert resp.status_code == 200
    body = resp.get_json()
    returned_ids = [g["id"] for g in body["games"]]
    assert len(returned_ids) == 12
    assert returned_ids == sorted(ids, reverse=True)


def test_includes_summary_fields(client):
    # The client buckets by created_at and renders players/result, so those
    # fields must be present with the stored values. Regression: a dropped field
    # would blank the card or make the row unbucketable.
    test_client, add_game = client
    add_game(
        white="Alice",
        black="Bob",
        result="1-0",
        created_at=naive_utc(2026, 6, 15, 12, 0, 0),
    )

    body = test_client.get("/api/games").get_json()
    game = body["games"][0]
    assert game["white"] == "Alice"
    assert game["black"] == "Bob"
    assert game["result"] == "1-0"
    # created_at is serialized as explicit-UTC ISO so the browser renders local time.
    assert game["created_at"].startswith("2026-06-15T12:00:00")


def test_empty_database_returns_empty_list(client):
    # A board with no games must yield an empty array, not a 404/500. Regression:
    # an unguarded access on empty results would error instead of returning [].
    test_client, _add_game = client
    body = test_client.get("/api/games").get_json()
    assert body == {"games": []}


def test_status_derived_from_result(client):
    # The Games screen gates its Resume action on `status`, so each game's result
    # must map to the right lifecycle: NULL -> in_progress, "*" -> abandoned, and
    # a PGN code -> finished. Regression: a mis-mapped status would either hide
    # Resume on a resumable game or offer it on a finished one. Seeded newest-last
    # so the newest-first response orders them finished, abandoned, in_progress.
    test_client, add_game = client
    add_game(white="W", black="B", result=None)  # in progress
    add_game(white="W", black="B", result="*")  # abandoned
    add_game(white="W", black="B", result="1-0")  # finished

    games = test_client.get("/api/games").get_json()["games"]
    statuses = [g["status"] for g in games]
    assert statuses == ["finished", "abandoned", "in_progress"]


def test_null_result_serialized_as_json_null(client):
    # An in-progress game has a NULL result. It must serialize as JSON null, not
    # the string "None": the client treats result as `string | null` and only
    # renders a result badge for finished games. Regression: stringifying NULL to
    # "None" (the prior bug) made every in-progress game show a bogus "None"
    # badge and be indistinguishable from a real result client-side.
    test_client, add_game = client
    add_game(white="W", black="B", result=None)

    game = test_client.get("/api/games").get_json()["games"][0]
    assert game["result"] is None
    assert game["status"] == "in_progress"


def _api_games_practice(test_client) -> dict[int, bool]:
    return {g["id"]: g["practice"] for g in test_client.get("/api/games").get_json()["games"]}


def _getgames_practice(test_client) -> dict[int, bool]:
    return {g["id"]: g["practice"] for g in test_client.get("/getgames/1").get_json().values()}


@pytest.mark.parametrize(
    "listed_practice",
    [
        pytest.param(_api_games_practice, id="api-games"),
        pytest.param(_getgames_practice, id="getgames"),
    ],
)
def test_every_game_is_listed_with_its_practice_mark(client, listed_practice):
    # Why: a practice game is a game like any other -- listed, resumable and
    # deletable from Games -- marked as practice so the page can label it. A game
    # stored before the column existed (practice NULL) is a recorded game.
    # How a regression manifests: the practice game is missing from the list,
    # the "practice" key is absent (KeyError), or a recorded or legacy game is
    # marked as practice (or the practice game is not).
    test_client, add_game = client
    legacy_id = add_game(white="W", black="B", result="1-0", practice=None)
    recorded_id = add_game(white="W", black="B", result=None, practice=False)
    practice_id = add_game(white="W", black="B", result=None, practice=True)

    assert listed_practice(test_client) == {
        practice_id: True,
        recorded_id: False,
        legacy_id: False,
    }
