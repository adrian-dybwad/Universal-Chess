# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the engine manager handles a failing install, uninstall or progress listener.

An install reports failure through ``get_install_error`` and its False result;
a defect anywhere in it is logged with its traceback. An uninstall that cannot
remove the engine reports failure and keeps its install record. A defect in a
progress listener is logged with its traceback and the other listeners still
hear the event.

These enter through the public EngineManager methods on a temp engines dir.
The network (``requests.get``), the build-memory helper (a sudo call) and the
removal of specific files are faked at their boundaries.
"""

import contextlib
import pathlib
import shutil
from types import SimpleNamespace

import pytest

from universalchess.managers import engine_manager as engine_manager_module
from universalchess.managers.engine_manager import (
    PREBUILT_ARCHIVE_NAME_TEMPLATE,
    EngineManager,
)
from universalchess.services import event_log
from universalchess.services.engine_install_record import EngineInstallRecordStore
from universalchess.services.github_tag_cache import GitHubTagCacheStore
from universalchess.tests.log_records import records_carrying
from universalchess.utils.signed_manifest import (
    CHECKSUMS_ASSET_NAME,
    CHECKSUMS_SIGNATURE_ASSET_NAME,
)

BUNDLED_ENGINE = "worstfish"
PREBUILT_ENGINE = "arasan"
SUBDIRECTORY_ENGINE = "maia"
SUBDIRECTORY_BINARY = "lc0"
NNUE_FILE = "arasan-v25.nnue"
ARCH = "arm64"
# A CPU the prebuilts run on, whatever host the tests run on.
CPU = "aarch64"
HTTP_OK = 200


class EngineManagerDefectError(Exception):
    """A defect in code the engine manager calls."""


@pytest.fixture(autouse=True)
def temp_event_log(tmp_path, monkeypatch):
    """Keep install and uninstall events out of the board's event log."""
    monkeypatch.setenv("UC_EVENT_LOG_PATH", str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(event_log, "_loggers", {})


@pytest.fixture
def record_store(tmp_path):
    return EngineInstallRecordStore(path=tmp_path / "record.json")


@pytest.fixture
def source_builds():
    """Each source build the install started, recorded at the build-memory step."""
    return []


@pytest.fixture
def manager(tmp_path, monkeypatch, record_store, source_builds):
    """An EngineManager on temp dirs, forced arm64, whose source builds stop before compiling."""
    monkeypatch.setattr(engine_manager_module.platform, "machine", lambda: CPU)
    built = EngineManager(
        engines_dir=str(tmp_path / "engines"),
        record_store=record_store,
        tag_cache=GitHubTagCacheStore(path=tmp_path / "cache.json"),
    )
    built.build_tmp = tmp_path / "build"
    monkeypatch.setattr(built, "_get_arch", lambda: ARCH)

    @contextlib.contextmanager
    def fake_build_memory(*_args, **_kwargs):
        source_builds.append(True)
        yield False

    monkeypatch.setattr(engine_manager_module, "build_memory", fake_build_memory)
    return built


def _raising(error, *, on_message_prefix=""):
    """A progress listener that raises ``error`` for messages starting with the prefix."""

    def progress(message):
        if message.startswith(on_message_prefix):
            raise error

    return progress


def _fail_removal_of(monkeypatch, target):
    """Make removing ``target`` (unlink or rmtree) raise an OSError naming it."""
    real_unlink = pathlib.Path.unlink
    real_rmtree = shutil.rmtree
    error = PermissionError(13, "Permission denied", str(target))

    def unlink(path, *args, **kwargs):
        if pathlib.Path(path) == target:
            raise error
        return real_unlink(path, *args, **kwargs)

    def rmtree(path, *args, **kwargs):
        if pathlib.Path(path) == target:
            raise error
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    monkeypatch.setattr(shutil, "rmtree", rmtree)
    return error


def _write_executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o700)


def _records_at(caplog, level):
    return [r for r in caplog.records if r.levelname == level]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(EngineManagerDefectError("defect in the progress listener"), id="defect"),
        pytest.param(OSError(28, "No space left on device"), id="os-error"),
    ],
)
def test_a_failed_install_is_logged_with_its_traceback_and_reported(manager, caplog, error):
    """An install that raises is reported failed, and logged once with its traceback.

    Why: the install logged one line per failure, a defect's traceback only as
    text inside a second error line, and an OSError without it. How the
    regression manifests: no record carries the exception, the install reports
    success, or the error shown to the user lacks the cause.
    """
    assert manager.install_engine(BUNDLED_ENGINE, progress_callback=_raising(error)) is False

    assert len(records_carrying(caplog, error)) == 1
    assert str(error) in manager.get_install_error()
    assert manager.is_installed(BUNDLED_ENGINE) is False


def test_a_defect_in_the_prebuilt_install_fails_the_install_without_a_source_build(
    manager, monkeypatch, caplog, source_builds
):
    """A defect while installing the prebuilt is not mistaken for a missing prebuilt.

    Why: the prebuilt step caught every exception with a one-line warning and
    returned "no prebuilt", so a defect started an hour-long source build and
    left no traceback. How the regression manifests: a source build starts, or
    no record carries the exception.
    """
    archive_name = PREBUILT_ARCHIVE_NAME_TEMPLATE.format(arch=ARCH)
    releases = [
        {
            "assets": [
                {"name": name, "browser_download_url": f"https://example.invalid/{name}"}
                for name in (archive_name, CHECKSUMS_ASSET_NAME, CHECKSUMS_SIGNATURE_ASSET_NAME)
            ]
        }
    ]
    monkeypatch.setattr(
        engine_manager_module.requests,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(status_code=HTTP_OK, json=lambda: releases),
    )
    error = EngineManagerDefectError("defect reporting download progress")

    installed = manager.install_engine(
        PREBUILT_ENGINE, progress_callback=_raising(error, on_message_prefix="Downloading")
    )

    assert installed is False
    assert source_builds == []
    assert len(records_carrying(caplog, error)) == 1


def test_a_defect_in_a_progress_listener_is_logged_and_the_others_still_hear(manager, caplog):
    """A listener that raises is logged with its traceback; later listeners still run.

    Why: the failure was logged as one line without the traceback. How the
    regression manifests: no record carries the exception, or the second
    listener misses the event.
    """
    error = EngineManagerDefectError("defect in a status-bar listener")
    heard = []
    manager.add_progress_listener(lambda *_event: (_ for _ in ()).throw(error))
    manager.add_progress_listener(lambda *event: heard.append(event))

    manager.notify_install_activity(BUNDLED_ENGINE, "installing", "Starting installation...")

    assert len(records_carrying(caplog, error)) == 1
    assert heard == [(BUNDLED_ENGINE, "installing", "Starting installation...")]


def test_a_progress_listener_removing_itself_does_not_hide_the_event_from_the_next(manager):
    """A listener that unsubscribes on an event leaves the others hearing it.

    Why: the status-bar install indicator removes its listener when it stops.
    How the regression manifests: dispatch iterating the live list shifts the
    next listener into the removed slot, so heard stays empty.
    """
    heard = []

    def self_removing(*_event):
        manager.remove_progress_listener(self_removing)

    manager.add_progress_listener(self_removing)
    manager.add_progress_listener(lambda *event: heard.append(event))

    manager.notify_install_activity(BUNDLED_ENGINE, "installing", "Starting installation...")

    assert heard == [(BUNDLED_ENGINE, "installing", "Starting installation...")]


def test_an_uninstall_that_cannot_remove_the_binary_reports_failure(
    manager, record_store, monkeypatch, caplog, tmp_path
):
    """A binary that cannot be removed fails the uninstall and keeps the record.

    Why: the uninstall logged the failure, cleared the install record and
    reported success, so the web page said "uninstalled" while the engine stayed
    installed with no recorded ref. How the regression manifests: the uninstall
    returns True, the recorded ref is cleared, or the error lacks the path.
    """
    assert manager.install_engine(BUNDLED_ENGINE) is True
    recorded_ref = record_store.installed_ref(BUNDLED_ENGINE)
    binary = tmp_path / "engines" / BUNDLED_ENGINE
    error = _fail_removal_of(monkeypatch, binary)
    caplog.clear()

    assert manager.uninstall_engine(BUNDLED_ENGINE) is False

    assert manager.is_installed(BUNDLED_ENGINE) is True
    assert recorded_ref is not None
    assert record_store.installed_ref(BUNDLED_ENGINE) == recorded_ref
    errors = _records_at(caplog, "ERROR")
    assert len(errors) == 1
    assert str(error) in errors[0].getMessage()


def test_an_uninstall_that_cannot_remove_the_install_directory_reports_failure(
    manager, monkeypatch, caplog, tmp_path
):
    """An engine directory that cannot be removed fails the uninstall.

    Why: the uninstall logged the failure and reported success. How the
    regression manifests: the uninstall returns True, or the error is not
    logged once.
    """
    install_dir = tmp_path / "engines" / SUBDIRECTORY_ENGINE
    _write_executable(install_dir / SUBDIRECTORY_BINARY)
    error = _fail_removal_of(monkeypatch, install_dir)

    assert manager.uninstall_engine(SUBDIRECTORY_ENGINE) is False

    assert manager.is_installed(SUBDIRECTORY_ENGINE) is True
    errors = _records_at(caplog, "ERROR")
    assert len(errors) == 1
    assert str(error) in errors[0].getMessage()


def test_an_extra_file_that_cannot_be_removed_is_a_warning(manager, monkeypatch, caplog, tmp_path):
    """A leftover extra file is a warning; the engine itself is uninstalled.

    Why: it was logged as an error although the engine was removed. How the
    regression manifests: the uninstall fails, the binary remains, or an error
    is logged instead of one warning naming the file.
    """
    engines_dir = tmp_path / "engines"
    _write_executable(engines_dir / PREBUILT_ENGINE)
    (engines_dir / NNUE_FILE).write_bytes(b"network")
    error = _fail_removal_of(monkeypatch, engines_dir / NNUE_FILE)

    assert manager.uninstall_engine(PREBUILT_ENGINE) is True

    assert manager.is_installed(PREBUILT_ENGINE) is False
    warnings = _records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert _records_at(caplog, "ERROR") == []
