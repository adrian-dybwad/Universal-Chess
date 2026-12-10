# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the update service fails: an unreachable or malformed release list, a
release published without notes, a listener that raises, and a state file that
cannot be read.

Each of these went through a handler that caught every exception. A defect was
logged as one line without its traceback, and a release GitHub describes with a
null field failed the whole check, so the board said it could not check for
updates.
"""

import json
import logging
import subprocess
from types import SimpleNamespace

import pytest

import universalchess.services.update_service as us
from universalchess.i18n import t
from universalchess.menus import update_menu
from universalchess.services.update_service import (
    UpdateCheckError,
    UpdateEvent,
    UpdateService,
    UpdateState,
)
from universalchess.tests.log_records import records_carrying

INSTALLED_VERSION = "1.0.0"
NEWER_VERSION = "9.9.9"


def _release_entry(tag=f"v{NEWER_VERSION}", **fields):
    """One entry of GitHub's release list, with ``fields`` overriding the defaults."""
    entry = {
        "tag_name": tag,
        "name": tag,
        "prerelease": False,
        "published_at": "2026-12-01T00:00:00Z",
        "body": "Release notes",
        "assets": [],
    }
    entry.update(fields)
    return entry


def _records_with_traceback(caplog, error_type: type[BaseException]) -> list[BaseException]:
    """The exceptions of ``error_type`` that were logged with their traceback."""
    return [
        r.exc_info[1]
        for r in caplog.records
        if r.exc_info and isinstance(r.exc_info[1], error_type)
    ]


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    """Redirect every on-disk update path into tmp_path. Returns the state file."""
    monkeypatch.setattr(us, "STATE_FILE", tmp_path / "update-state.json")
    monkeypatch.setattr(us, "VERSION_FILE", tmp_path / "VERSION")
    monkeypatch.setattr(us, "PENDING_DEB_DIR", tmp_path / "pending-updates")
    (tmp_path / "VERSION").write_text(INSTALLED_VERSION)
    return us.STATE_FILE


@pytest.fixture
def curl(monkeypatch):
    """Answer the release-list request with ``curl["stdout"]``, or raise ``curl["error"]``."""
    reply = {"stdout": "[]", "error": None}

    def run(argv, *_args, **_kwargs):
        if reply["error"] is not None:
            raise reply["error"]
        return subprocess.CompletedProcess(argv, 0, stdout=reply["stdout"], stderr="")

    monkeypatch.setattr(us.subprocess, "run", run)
    return reply


@pytest.fixture
def service(state_file, curl):
    """An UpdateService on a board running INSTALLED_VERSION."""
    del state_file, curl
    return UpdateService()


def test_a_listener_defect_is_logged_with_its_traceback_and_others_still_hear(
    service, curl, caplog
):
    """A listener that raises must not hide the event from the others, or its defect.

    Why: listeners are application code (the e-paper update status). Their
    failure was logged as one line with no traceback, so the defect could not be
    found from the log.

    How a regression manifests: no record carries the listener's error, or the
    second listener misses events because the first one raised.
    """
    error = RuntimeError("listener defect")
    heard = []

    def broken_listener(_event, _message):
        raise error

    service.add_listener(broken_listener)
    service.add_listener(lambda event, _message: heard.append(event))
    curl["stdout"] = "[]"

    with caplog.at_level(logging.ERROR), pytest.raises(UpdateCheckError):
        service.check_for_updates()

    assert heard == [UpdateEvent.CHECKING, UpdateEvent.ERROR]
    assert _records_with_traceback(caplog, RuntimeError) == [error] * len(heard)


def test_a_listener_removing_itself_does_not_hide_the_event_from_the_next(service, curl):
    """A listener that unsubscribes on an event leaves the others hearing it.

    Why: the e-paper update status removes its listener when it stops, which
    can happen in response to an event. How a regression manifests: dispatch
    iterating the live list shifts the next listener into the removed slot, so
    it misses CHECKING and heard starts at ERROR.
    """
    heard = []

    def self_removing(_event, _message):
        service.remove_listener(self_removing)

    service.add_listener(self_removing)
    service.add_listener(lambda event, _message: heard.append(event))
    curl["stdout"] = "[]"

    with pytest.raises(UpdateCheckError):
        service.check_for_updates()

    assert heard == [UpdateEvent.CHECKING, UpdateEvent.ERROR]


@pytest.mark.parametrize(
    ("stdout", "error"),
    [
        pytest.param("", FileNotFoundError("curl"), id="curl-missing"),
        pytest.param("", subprocess.TimeoutExpired("curl", 30), id="curl-timed-out"),
        pytest.param("<html>captive portal</html>", None, id="not-json"),
        pytest.param(json.dumps({"releases": []}), None, id="not-a-list"),
    ],
)
def test_an_unreadable_release_list_fails_the_check_with_a_warning(
    service, curl, caplog, stdout, error
):
    """A network or payload problem leaves availability unknown, and is a warning.

    Why: these are the conditions of a board with no or filtered internet. They
    were logged as errors, and a JSON object that is not GitHub's error message
    raised a TypeError that went through the same path as the network failures.

    How a regression manifests: an error-level record appears, or the check
    returns instead of raising, which reads as "up to date".
    """
    curl["stdout"] = stdout
    curl["error"] = error

    with caplog.at_level(logging.WARNING), pytest.raises(UpdateCheckError):
        service.check_for_updates()

    levels = [record.levelno for record in caplog.records]
    assert logging.WARNING in levels
    assert max(levels) == logging.WARNING


def test_a_malformed_release_entry_is_logged_with_its_traceback(service, curl, caplog):
    """An entry the parser cannot read fails the check, with the traceback logged.

    Why: the fetch caught every exception and logged one line, so a parser
    defect looked like a network failure.

    How a regression manifests: no record carries an AttributeError traceback,
    or the check reports "up to date" instead of raising.
    """
    curl["stdout"] = json.dumps([42])

    with caplog.at_level(logging.ERROR), pytest.raises(UpdateCheckError):
        service.check_for_updates()

    assert [type(e) for e in _records_with_traceback(caplog, AttributeError)] == [AttributeError]


def test_a_release_without_notes_or_title_is_offered(service, curl):
    """GitHub sends a release with no notes or title as ``null``, which is still a release.

    Why: ``item.get("body", "")`` returns None for a key that is present with a
    null value, and slicing None raised a TypeError. One such release among the
    last 20 failed every update check.

    How a regression manifests: the check raises UpdateCheckError instead of
    offering the release.
    """
    curl["stdout"] = json.dumps([_release_entry(body=None, name=None)])

    release = service.check_for_updates()

    assert release is not None
    assert (release.version, release.name, release.body) == (NEWER_VERSION, f"v{NEWER_VERSION}", "")


def test_a_version_part_that_is_not_a_decimal_number_is_ignored(service, curl):
    """A version part such as "²" is ignored like any other non-numeric part.

    Why: ``str.isdigit`` accepts "²" but ``int`` rejects it, so the comparison
    raised, and the release was skipped with a warning.

    How a regression manifests: the check returns None ("up to date") although
    the release's numeric parts are newer than the installed version.
    """
    curl["stdout"] = json.dumps([_release_entry(tag="v9.9.²")])

    release = service.check_for_updates()

    assert release is not None
    assert release.version == "9.9.²"


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param(b"{not json", id="not-json"),
        pytest.param(b"\xff\xfe", id="not-utf8"),
        pytest.param(b"[1, 2]", id="not-an-object"),
    ],
)
def test_a_state_file_that_cannot_be_read_starts_fresh_with_a_warning(
    state_file, curl, caplog, contents
):
    """A corrupt state file is replaced by fresh state, not raised from startup.

    Why: the handler that caught every exception was narrowed to the errors a
    file read and a JSON parse raise; a file holding a JSON list instead of an
    object raises none of them, so it is checked separately. This guards that
    narrowing.

    How a regression manifests: constructing the service raises, which stops the
    board and web services from starting, or no warning names the problem.
    """
    del curl
    state_file.write_bytes(contents)

    with caplog.at_level(logging.WARNING):
        service = UpdateService()

    assert service.get_state() == UpdateState(current_version=INSTALLED_VERSION)
    assert [r.levelno for r in caplog.records if "state" in r.getMessage()] == [logging.WARNING]


@pytest.fixture
def menu(monkeypatch, service):
    """A board and logger for the update menu's actions, which use ``service``.

    ``splashes`` holds the message of each splash the actions show.
    """
    shown = []
    monkeypatch.setattr(
        update_menu,
        "SplashScreen",
        lambda _update, message, **_kwargs: shown.append(message),
    )
    monkeypatch.setattr(update_menu, "get_update_service", lambda: service)
    monkeypatch.setattr(update_menu.time, "sleep", lambda _seconds: None)
    display_manager = SimpleNamespace(
        clear_widgets=lambda **_kwargs: None,
        add_widget=lambda _widget: None,
        update=lambda *_args: None,
    )
    return SimpleNamespace(
        board=SimpleNamespace(display_manager=display_manager),
        log=logging.getLogger("test.update_menu"),
        splashes=shown,
    )


def test_a_failed_check_from_the_menu_is_shown_and_logged_once(menu, curl, caplog):
    """The menu shows a failed check without logging it a second time.

    Why: the menu caught every exception and logged the failure again, after
    the service had logged it, and the same handler would have hidden a defect
    in the menu itself.

    How a regression manifests: a record from the menu's logger appears, or the
    splash does not say the check failed.
    """
    curl["stdout"] = "[]"

    with caplog.at_level(logging.DEBUG, logger=menu.log.name):
        update_menu.check_for_updates_interactive(menu.board, menu.log)

    assert menu.splashes == [t("update.checking"), t("update.check_failed")]
    assert [r for r in caplog.records if r.name == menu.log.name] == []


def test_a_download_defect_leaves_the_menu_for_the_menu_action_boundary(menu, monkeypatch, caplog):
    """A defect while downloading passes through the menu to the action boundary.

    Why: the service caught every exception from the download and logged one
    line, so a defect read like a failed network transfer. The boundary around
    every menu action logs its traceback and reports it.

    How a regression manifests: the service or the menu catches it, so it does
    not raise here, a record carries it, or "Download failed" is shown.
    """
    error = RuntimeError("download defect")
    deb = {
        "name": "universal-chess_9.9.9_all.deb",
        "browser_download_url": "https://example.invalid/u.deb",
        "size": 1,
    }
    releases = json.dumps([_release_entry(assets=[deb])])

    def run(argv, *_args, **_kwargs):
        if argv[0] == "wget":
            raise error
        return subprocess.CompletedProcess(argv, 0, stdout=releases, stderr="")

    monkeypatch.setattr(us.subprocess, "run", run)

    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError) as raised:
        update_menu.download_update_interactive(menu.board, menu.log)

    assert raised.value is error
    assert menu.splashes == [t("update.downloading")]
    assert records_carrying(caplog, error) == []
