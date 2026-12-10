# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""HTTP contract for app-wide engine defaults.

Why these tests exist
---------------------
The Engines page edits Hash/Threads/Move Overhead through
``GET/POST /api/engine-defaults``, and each engine's Use shared toggle through
``POST /api/engines/<name>/defaults``. An unauthenticated POST would let anyone
on the LAN change RAM budget; GET must stay open so the card can load.

How a regression manifests
--------------------------
- POST without auth returns 200.
- GET requires auth, so the card never loads.
- Per-engine Use shared off does not persist.
"""

import json

import pytest

from universalchess.services import engine_defaults as ed
from universalchess.tests.webapp_fixture import configure_for_testing, load_webapp

pytest.importorskip("flask")

webapp = load_webapp()


@pytest.fixture
def client(monkeypatch):
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    return webapp.app.test_client()


def test_get_engine_defaults_is_unauthenticated(monkeypatch):
    """The status poll must work without login, like engine-install status.

    Why: the Engines card fetches this on load. How a regression manifests:
    GET returns 401.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    resp = webapp.app.test_client().get("/api/engine-defaults")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["hash"] == 16
    assert body["threads"] == 1
    assert "hash_max_mb" in body
    assert body["threads_max"] == 8
    assert body["move_overhead_max"] == 1000


def test_post_engine_defaults_requires_auth(monkeypatch):
    """Changing Hash must require authentication.

    Why: Hash size is RAM budget. How a regression manifests: POST returns 200.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    resp = webapp.app.test_client().post(
        "/api/engine-defaults",
        data=json.dumps({"hash": 32}),
        content_type="application/json",
    )
    assert resp.status_code == 401


def test_post_engine_defaults_persists_hash(client, monkeypatch):
    """A Hash edit must survive the next GET.

    Why: the card auto-saves. How a regression manifests: GET still reports 16.
    """
    stored = {}

    def fake_save(section, key, value, **_kwargs):
        if section == ed.SETTING_SECTION:
            stored[key] = value
        return True

    monkeypatch.setattr("universalchess.utils.settings_persistence.save_setting", fake_save)
    monkeypatch.setattr(ed, "save_setting", fake_save)
    resp = client.post(
        "/api/engine-defaults",
        data=json.dumps({"hash": 32, "threads": 2}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert stored.get("hash") == 32
    assert stored.get("threads") == 2


def test_post_engine_defaults_rejects_a_value_that_is_not_a_number_and_saves_nothing(
    client, monkeypatch
):
    """A non-numeric knob is a 400 and the rest of the payload is not saved.

    Why: an unparseable value was skipped while the other keys were saved, and
    the endpoint answered 500 "Could not save the setting." -- a write failure
    -- for bad input, after half of the change had been written. How a
    regression manifests: a status other than 400, or Threads stored.
    """
    stored = {}

    def fake_save(section, key, value, **_kwargs):
        stored[(section, key)] = value

    monkeypatch.setattr(ed, "save_setting", fake_save)
    resp = client.post(
        "/api/engine-defaults",
        data=json.dumps({"hash": "lots", "threads": 2}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "error": "Every value must be a whole number."}
    assert stored == {}
