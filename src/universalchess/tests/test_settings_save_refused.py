"""Tests for the web endpoints that save settings when the write is refused.

Why these tests exist
---------------------
``Settings.write_config`` reports whether ``centaur.ini`` reached the disk, but
``save_all_settings`` dropped that result. Every endpoint built on it answered
``{"success": true}`` for a write a full or read-only card refused, so the page
showed the change as saved, the board and the other tabs were told to reload
settings that had not changed, and the change was gone at the next read.

A refused write is produced the way the board meets one: ``centaur.ini`` lives
in a directory that does not exist, which ``write_config`` refuses.
"""

import importlib
import json
import sys

import pytest

from universalchess.tests.webapp_fixture import configure_for_testing

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")
pytest.importorskip("chess")

from PIL import Image

# The app module opens a packaged logo at import time, which a checkout does not have.
_orig_image_open = Image.open
Image.open = lambda *_a, **_k: Image.new("RGBA", (8, 8))
try:
    if "universalchess.web.app" in sys.modules:
        webapp = importlib.reload(sys.modules["universalchess.web.app"])
    else:
        import universalchess.web.app as webapp
finally:
    Image.open = _orig_image_open

from universalchess.board.settings import Settings  # noqa: E402
from universalchess.services import game_broadcast  # noqa: E402

SAVE_REFUSED = {"success": False, "error": "Could not save the setting."}
# Sent before every page request to keep the board awake; it applies no setting.
KEEP_AWAKE_COMMAND = "reset_inactivity"


@pytest.fixture
def notifications(monkeypatch, tmp_path):
    """Point centaur.ini into a missing directory and record every notification sent.

    Returns the SSE event types, main-process notifications and board commands
    sent, so a test can assert that a refused save told nobody anything changed.
    """

    monkeypatch.setattr(Settings, "configfile", str(tmp_path / "missing" / "centaur.ini"))
    recorded = {"sse_events": [], "main_notifications": 0, "board_commands": []}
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

    monkeypatch.setattr(game_broadcast, "notify_main_process_settings_changed", _fake_notify)
    monkeypatch.setattr(game_broadcast, "send_board_command", _record_board_command)
    return recorded


@pytest.fixture
def client(monkeypatch):
    """A test client past HTTP Basic Auth, on a board whose panel is a UC8151D."""
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))
    monkeypatch.setattr(webapp, "_active_waveform_controller", lambda: "uc8151d")
    return webapp.app.test_client()


def test_save_all_settings_reports_a_refused_write_and_notifies_nobody(notifications):
    """A refused write returns False and sends no settings_changed anywhere.

    Why this test exists: the open tabs and the board reload settings when told
    they changed; telling them after a refused write reloads the old values and
    hides the failure. How the regression manifests: a True or None return, or
    a settings_changed event or main-process notification is recorded.
    """
    assert webapp.save_all_settings({"game": {"notation": "figurine"}}) is False
    assert notifications == {"sse_events": [], "main_notifications": 0, "board_commands": []}


@pytest.mark.parametrize(
    ("endpoint", "body"),
    [
        pytest.param("/api/settings", {"game": {"notation": "figurine"}}, id="settings"),
        pytest.param("/api/system/debug-serial", {"enabled": True}, id="debug-serial"),
        pytest.param("/api/system/centaur-mode", {"direct_mode": True}, id="centaur-mode"),
        pytest.param("/api/system/centaur-engine", {}, id="centaur-engine"),
        pytest.param("/api/system/display-tuning", {"batch_updates": False}, id="display-tuning"),
    ],
)
def test_an_endpoint_whose_save_is_refused_answers_500_and_changes_nothing_live(
    client, notifications, endpoint, body
):
    """Each saving endpoint reports a refused write as a failure.

    Why this test exists: the web page treats any 2xx as saved, so the endpoint
    must answer with an error status for the page to say the save failed.
    How the regression manifests: a 200 with success true, or a notification
    or live board command (display-tuning applies its change live) is recorded
    for a change that is not on disk.
    """
    resp = client.post(endpoint, data=json.dumps(body), content_type="application/json")

    assert resp.status_code == 500
    assert resp.get_json() == SAVE_REFUSED
    assert notifications == {"sse_events": [], "main_notifications": 0, "board_commands": []}
