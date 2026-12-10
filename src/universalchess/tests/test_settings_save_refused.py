# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the web endpoints that save settings when the write is refused.

Why these tests exist
---------------------
A refused write to ``centaur.ini`` was a False return, and most of the code
that saved settings dropped it. Endpoints answered success for a write a full
or read-only card refused: the page showed the change as saved, the board and
the other tabs were told to reload settings that had not changed, a deleted
account kept its Lichess token on disk, a cleared coach key stayed stored, and
a new timezone was applied to the OS clock without being saved.

A refused write now raises ``SettingsWriteError``, which the app answers with
one fixed 500. It is produced here the way the board meets one: the config is
readable but replacing it fails, as on a card that has gone read-only.
"""

import errno
import json
from types import SimpleNamespace

import pytest

from universalchess.board import settings as settings_module
from universalchess.board.settings import Settings, SettingsWriteError
from universalchess.managers.game import coach_settings
from universalchess.services import game_broadcast, timezone_service
from universalchess.tests.webapp_fixture import configure_for_testing, load_webapp

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")
pytest.importorskip("chess")

webapp = load_webapp()

SAVE_REFUSED = {"success": False, "error": "Could not save the setting."}
# Sent before every page request to keep the board awake; it applies no setting.
KEEP_AWAKE_COMMAND = "reset_inactivity"
COACH_AGENT = "openai"
COACH_KEY = coach_settings.namespaced_key(coach_settings.API_KEY_BASE, COACH_AGENT)
SAVED_ACCOUNT = ("lichess", "alice")
SEEDED_CONFIG = (
    f"[account:{SAVED_ACCOUNT[0]}:{SAVED_ACCOUNT[1]}]\n"
    "api_token = lip_saved\n"
    "\n"
    "[game]\n"
    f"{COACH_KEY} = sk-saved\n"
)
# A credential from before accounts, with its username cached, so listing the
# accounts migrates it without asking Lichess who it belongs to.
LEGACY_LICHESS_CONFIG = "[lichess]\napi_token = lip_legacy\nusername = bob\n"


def _refuse_replace(_source, _target):
    raise OSError(errno.EROFS, "Read-only file system")


@pytest.fixture
def seed_unwritable_config(monkeypatch, tmp_path):
    """Return a function that writes centaur.ini and makes every later save of it fail."""

    def seed(contents):
        config = tmp_path / "centaur.ini"
        config.write_text(contents, encoding="utf-8")
        monkeypatch.setattr(Settings, "configfile", str(config))
        monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))
        monkeypatch.setattr(settings_module.os, "replace", _refuse_replace)
        return config

    return seed


@pytest.fixture
def notifications(monkeypatch):
    """Record every notification, board command and OS command sent.

    Lets a test assert that a refused save told nobody anything changed and
    applied nothing.
    """
    recorded = {"sse_events": [], "main_notifications": 0, "board_commands": [], "os_commands": []}
    monkeypatch.setattr(
        webapp,
        "broadcast_sse_event",
        lambda event_type, _data=None: recorded["sse_events"].append(event_type),
    )

    def _fake_notify():
        recorded["main_notifications"] += 1
        return True

    def _record_board_command(command, _params=None):
        if command != KEEP_AWAKE_COMMAND:
            recorded["board_commands"].append(command)
        return True

    def _record_os_command(args, **_kwargs):
        recorded["os_commands"].append(list(args))
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(game_broadcast, "notify_main_process_settings_changed", _fake_notify)
    monkeypatch.setattr(game_broadcast, "send_board_command", _record_board_command)
    monkeypatch.setattr(timezone_service.subprocess, "run", _record_os_command)
    return recorded


NOTHING_SENT = {"sse_events": [], "main_notifications": 0, "board_commands": [], "os_commands": []}


@pytest.fixture
def client(monkeypatch):
    """A test client past HTTP Basic Auth, on a board whose panel is a UC8151D."""
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    monkeypatch.setattr(webapp, "_active_waveform_controller", lambda: "uc8151d")
    return webapp.app.test_client()


def test_save_all_settings_raises_for_a_refused_write_and_notifies_nobody(
    seed_unwritable_config, notifications
):
    """A refused write raises and sends no settings_changed anywhere.

    Why this test exists: the open tabs and the board reload settings when told
    they changed; telling them after a refused write reloads the old values and
    hides the failure. How the regression manifests: no SettingsWriteError, or
    a settings_changed event or main-process notification is recorded.
    """
    config = seed_unwritable_config(SEEDED_CONFIG)

    with pytest.raises(SettingsWriteError):
        webapp.save_all_settings({"game": {"notation": "figurine"}})

    assert notifications == NOTHING_SENT
    assert config.read_text(encoding="utf-8") == SEEDED_CONFIG


@pytest.mark.parametrize(
    ("endpoint", "body"),
    [
        pytest.param("/api/settings", {"game": {"notation": "figurine"}}, id="settings"),
        pytest.param("/api/system/debug-serial", {"enabled": True}, id="debug-serial"),
        pytest.param("/api/system/centaur-mode", {"direct_mode": True}, id="centaur-mode"),
        pytest.param("/api/system/centaur-engine", {}, id="centaur-engine"),
        pytest.param("/api/system/display-tuning", {"batch_updates": False}, id="display-tuning"),
        pytest.param("/api/syzygy", {"action": "enable"}, id="syzygy"),
        pytest.param("/api/engine-defaults", {"threads": 2}, id="engine-defaults"),
        pytest.param(
            f"/api/accounts/{SAVED_ACCOUNT[0]}/{SAVED_ACCOUNT[1]}/delete", {}, id="delete-account"
        ),
        pytest.param(f"/api/agents/{COACH_AGENT}/clear-key", {}, id="clear-coach-key"),
        pytest.param("/api/system/language", {"language": "de"}, id="language"),
        pytest.param("/api/system/timezone", {"timezone": "Europe/Oslo"}, id="timezone"),
        pytest.param(
            "/api/connectivity/chromecast/source", {"useLiveBoard": False}, id="chromecast-source"
        ),
    ],
)
def test_an_endpoint_whose_save_is_refused_answers_500_and_changes_nothing(
    seed_unwritable_config, client, notifications, endpoint, body
):
    """Each saving endpoint reports a refused write as a failure and applies nothing.

    Why this test exists: the web page treats any 2xx as saved, so the endpoint
    must answer with an error status for the page to say the save failed.
    Deleting an account or a coach key must not report success while the
    secret stays on disk. How the regression manifests: a 2xx, a different
    body, centaur.ini changed, or a notification, live board command or OS
    command (the timezone apply) recorded for a change that is not on disk.
    """
    config = seed_unwritable_config(SEEDED_CONFIG)

    resp = client.post(endpoint, data=json.dumps(body), content_type="application/json")

    assert resp.status_code == 500
    assert resp.get_json() == SAVE_REFUSED
    assert notifications == NOTHING_SENT
    assert config.read_text(encoding="utf-8") == SEEDED_CONFIG


def test_listing_accounts_still_answers_when_the_lichess_migration_cannot_be_saved(
    seed_unwritable_config, client, notifications
):
    """A refused migration write leaves the legacy credential in place and lists the accounts.

    Why this test exists: listing the accounts migrates a pre-accounts Lichess
    credential as a side effect. A card that refuses writes must not turn a
    read into a 500, and the legacy credential must survive so the migration
    runs again once the card is writable. How the regression manifests: a 500,
    or centaur.ini changed.
    """
    config = seed_unwritable_config(LEGACY_LICHESS_CONFIG)

    resp = client.get("/api/accounts")

    assert resp.status_code == 200
    assert notifications == NOTHING_SENT
    assert config.read_text(encoding="utf-8") == LEGACY_LICHESS_CONFIG
