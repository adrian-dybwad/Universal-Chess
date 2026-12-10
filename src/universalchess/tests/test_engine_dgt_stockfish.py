# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for Original DGT Stockfish as a UC engine.

Background / why these tests exist
----------------------------------
The Original Centaur image carries the Stockfish build DGT shipped in 2018, at
``~/centaur/engines/stockfish``. It is the engine Centaur's own play and its
three-best-moves hint were tuned against, so it is offered as a catalog engine:
selectable for players, Hand+Brain, and the Original Centaur card.

Nothing is downloaded or built. Installing it links ``engines/dgt-stockfish``
to the imported binary, so the engine exists only once Original Centaur has
been imported, and uninstalling it removes the link and never the binary --
that file belongs to the Centaur install, which still runs it.

The binary is 32-bit ARM and links the C++ runtime, which only the Centaur
import used to provision. A board whose import predates that, or that installs
the engine by hand, got a link to a binary that could not start
(``libstdc++.so.6: cannot open shared object file``), so installing provisions
the runtime first.

These tests drive the real ``EngineManager`` against temp directories, with the
catalog entry's imported binary path pointed into the temp tree and the
root-only runtime step replaced by a recording fake.
"""

import dataclasses
import os
from pathlib import Path

import pytest

from universalchess.managers.engine_manager import (
    ARMHF_RUNTIME_FAILED_MSG,
    ENGINES,
    IMPORTED_ENGINE_DOES_NOT_START_MSG,
    EngineManager,
)
from universalchess.paths import CENTAUR_HOME
from universalchess.services.dgt_stockfish import DGT_STOCKFISH_BINARY, DGT_STOCKFISH_ENGINE_NAME
from universalchess.services.engine_install_record import EngineInstallRecordStore
from universalchess.services.engine_registry import LOAD_FAILURE_CRASHED_AT_STARTUP
from universalchess.services.uci_schema import EngineProbeError

NAME = DGT_STOCKFISH_ENGINE_NAME
# An engine that ships its own runnable binary, so needs no 32-bit runtime.
SELF_CONTAINED_ENGINE = "worstfish"


class _RuntimeProvisioner:
    """Stands in for the root-only armhf runtime step; records when it was called.

    ``link_present_at_call`` holds, per call, whether ``engines/<name>`` already
    existed -- the order the install must keep.
    """

    def __init__(self, link: Path, *, succeeds: bool = True) -> None:
        self._link = link
        self._succeeds = succeeds
        self.link_present_at_call: list[bool] = []

    def __call__(self) -> bool:
        self.link_present_at_call.append(os.path.lexists(self._link))
        return self._succeeds


class _EngineProbe:
    """Stands in for launching the engine; records each path it was asked to start.

    ``failure`` is raised when set, as the real probe does for an engine that
    exits at startup. The stand-in binary the tests import cannot run, so the
    real probe is never used here.
    """

    def __init__(self, failure: EngineProbeError | None = None) -> None:
        self._failure = failure
        self.probed_paths: list[str] = []

    def __call__(self, engine_path: str) -> list[object]:
        self.probed_paths.append(engine_path)
        if self._failure is not None:
            raise self._failure
        return []


@pytest.fixture
def imported_binary(tmp_path, monkeypatch):
    """Where the catalog entry looks for the imported binary, inside the temp tree.

    The file is not created; a test that needs an imported Centaur calls
    ``_import_binary``.
    """
    path = tmp_path / "centaur" / "engines" / "stockfish"
    monkeypatch.setitem(
        ENGINES, NAME, dataclasses.replace(ENGINES[NAME], imported_binary_path=str(path))
    )
    return path


def _import_binary(path) -> None:
    """Put an executable where Original Centaur's import leaves the DGT engine."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x7fELF stand-in")
    path.chmod(0o755)


def _link(tmp_path):
    return tmp_path / "engines" / NAME


def _manager(
    tmp_path,
    provisioner: _RuntimeProvisioner | None = None,
    probe: _EngineProbe | None = None,
) -> EngineManager:
    return EngineManager(
        engines_dir=str(tmp_path / "engines"),
        record_store=EngineInstallRecordStore(path=tmp_path / "record.json"),
        provision_armhf_runtime=provisioner or _RuntimeProvisioner(_link(tmp_path)),
        probe_engine=probe or _EngineProbe(),
    )


def test_the_catalog_entry_points_at_the_imported_centaur_engine():
    """The entry names the binary the Centaur import leaves, and nothing to fetch.

    Why this test exists: the install router keys off the entry's fields. A
    repo_url or prebuilt release would route it to a clone or download of an
    engine that has no upstream, and a system-package flag would make it
    "available" on boards that never imported Centaur.

    How a regression manifests: one of the fields below flips, and install
    takes a path that cannot produce this engine.
    """
    engine = ENGINES[NAME]

    assert engine.display_name == "Original DGT Stockfish"
    assert engine.imported_binary_path == DGT_STOCKFISH_BINARY
    assert str(Path(CENTAUR_HOME) / "engines" / "stockfish") == DGT_STOCKFISH_BINARY
    assert engine.is_system_package is False
    assert engine.is_bundled is False
    assert engine.repo_url is None
    assert engine.build_commands == []
    assert engine.binary_path == ""
    assert engine.can_uninstall is True


def test_install_links_the_imported_binary_and_makes_it_available(tmp_path, imported_binary):
    """With Centaur imported, install links to its engine and the engine is selectable.

    Why this test exists: this is the whole install. A copy instead of a link
    would leave a second, stale binary after Centaur is re-imported.

    How a regression manifests: install returns False, the path is a regular
    file or points elsewhere, or the engine is not offered.
    """
    _import_binary(imported_binary)
    manager = _manager(tmp_path)

    assert manager.install_engine(NAME) is True

    link = _link(tmp_path)
    assert link.is_symlink()
    assert link.readlink() == imported_binary
    assert manager.is_installed(NAME) is True
    assert manager.is_available(NAME) is True


def test_install_provisions_the_32_bit_runtime_before_linking(tmp_path, imported_binary):
    """Installing runs the armhf runtime step once, before the link appears.

    Why this test exists: the link is what makes the engine selectable. Made
    without the runtime, the Original Centaur card offered an engine whose
    first launch failed with ``libstdc++.so.6: cannot open shared object
    file`` and took the Centaur session down with it.

    How a regression manifests: the step is not called (``[]``), called after
    the link exists (``[True]``), or called more than once.
    """
    _import_binary(imported_binary)
    provisioner = _RuntimeProvisioner(_link(tmp_path))
    manager = _manager(tmp_path, provisioner)

    assert manager.install_engine(NAME) is True

    assert provisioner.link_present_at_call == [False]
    assert _link(tmp_path).is_symlink()


def test_install_fails_and_says_why_when_the_runtime_cannot_be_provisioned(
    tmp_path, imported_binary
):
    """A failed runtime step fails the install, makes no link, and names the remedy.

    Why this test exists: reporting success here is the original failure --
    an installed engine that cannot start. The import's own message ends with
    "try the import again", which is the wrong remedy from the engine list.

    How a regression manifests: install returns True, a link appears, the
    engine reads as installed, or the error is the import's message or none.
    """
    _import_binary(imported_binary)
    manager = _manager(tmp_path, _RuntimeProvisioner(_link(tmp_path), succeeds=False))

    assert manager.install_engine(NAME) is False

    assert not os.path.lexists(_link(tmp_path))
    assert manager.is_installed(NAME) is False
    assert manager.get_install_error() == ARMHF_RUNTIME_FAILED_MSG


def test_install_starts_the_linked_engine_once_before_reporting_success(tmp_path, imported_binary):
    """The install launches the engine through its link, once, and only then succeeds.

    Why this test exists: the post-install profile seed also launches the
    engine, but it skips the launch when a profile config already exists (a
    reinstall) and its failure does not fail the install. Neither can stand in
    for "this engine starts".

    How a regression manifests: no launch (``[]``), a launch of the imported
    path instead of the link the engine list and the proxy use, or more than one.
    """
    _import_binary(imported_binary)
    probe = _EngineProbe()
    manager = _manager(tmp_path, probe=probe)

    assert manager.install_engine(NAME) is True

    assert probe.probed_paths == [str(_link(tmp_path))]


def test_install_fails_and_removes_the_link_when_the_engine_does_not_start(
    tmp_path, imported_binary
):
    """An engine that exits at startup is not left installed, and the error says why.

    Why this test exists: on the board the engine exited with ``libstdc++.so.6:
    cannot open shared object file``, the install still reported success, and
    the failure surfaced only as Centaur's session dying. A runtime the helper
    does not cover, or a damaged import, would do the same.

    How a regression manifests: install returns True, the link survives, the
    engine reads as installed, or the error does not name the reason and the
    remedy.
    """
    _import_binary(imported_binary)
    failure = EngineProbeError(
        "engine exited", reason_code=LOAD_FAILURE_CRASHED_AT_STARTUP, detail="EngineTerminatedError"
    )
    manager = _manager(tmp_path, probe=_EngineProbe(failure))

    assert manager.install_engine(NAME) is False

    assert not os.path.lexists(_link(tmp_path))
    assert manager.is_installed(NAME) is False
    assert manager.get_install_error() == IMPORTED_ENGINE_DOES_NOT_START_MSG.format(
        display_name=ENGINES[NAME].display_name, reason=LOAD_FAILURE_CRASHED_AT_STARTUP
    )


def test_an_engine_with_its_own_runnable_binary_does_not_provision_the_runtime(tmp_path):
    """Only the 32-bit imported engine runs the root-only runtime step.

    Why this test exists: the step runs apt through sudo. Running it for every
    engine install would put a package install, and its failure modes, in
    front of engines that never need it.

    How a regression manifests: the provisioner records a call.
    """
    provisioner = _RuntimeProvisioner(tmp_path / "engines" / SELF_CONTAINED_ENGINE)
    manager = _manager(tmp_path, provisioner)

    assert manager.install_engine(SELF_CONTAINED_ENGINE) is True

    assert provisioner.link_present_at_call == []


@pytest.mark.usefixtures("imported_binary")
def test_install_is_refused_until_original_centaur_is_imported(tmp_path):
    """Without the imported binary there is nothing to install, and no link is made.

    Why this test exists: a link to a missing file would read as an install
    that failed for no stated reason. The blocked reason is what the engine
    list shows in place of an Install button.

    How a regression manifests: install returns True, a dangling link appears,
    no reason is given, or the root-only runtime step ran for an install that
    was refused.
    """
    provisioner = _RuntimeProvisioner(_link(tmp_path))
    manager = _manager(tmp_path, provisioner)

    assert manager.install_engine(NAME) is False

    assert provisioner.link_present_at_call == []
    assert not os.path.lexists(_link(tmp_path))
    assert manager.is_installed(NAME) is False
    assert "Original Centaur" in manager.install_blocked_reason(NAME)


def test_the_install_block_lifts_once_centaur_is_imported(tmp_path, imported_binary):
    """The blocked reason applies to the DGT engine only while its binary is absent.

    Why this test exists: a reason that outlived the import would keep the
    engine uninstallable after the user did what the message asked; a reason
    on another engine would block one that has no dependency on Centaur.

    How a regression manifests: a reason is returned after the import, or for
    Stockfish.
    """
    manager = _manager(tmp_path)
    _import_binary(imported_binary)

    assert manager.install_blocked_reason(NAME) is None
    assert manager.install_blocked_reason("stockfish") is None


def test_a_link_left_after_centaur_is_removed_reads_as_not_installed(tmp_path, imported_binary):
    """When the imported binary goes away, the engine stops being offered.

    Why this test exists: a factory reset or a fresh Centaur image removes the
    binary but not the link. Offering the engine then would start a game that
    fails at the first move.

    How a regression manifests: is_installed or is_available stays True.
    """
    _import_binary(imported_binary)
    manager = _manager(tmp_path)
    assert manager.install_engine(NAME) is True

    imported_binary.unlink()

    assert manager.is_installed(NAME) is False
    assert manager.is_available(NAME) is False


@pytest.mark.parametrize("binary_still_present", [True, False], ids=["imported", "dangling"])
def test_uninstall_removes_the_link_and_never_the_imported_binary(
    tmp_path, imported_binary, binary_still_present
):
    """Uninstall removes the link, including a dangling one, and leaves Centaur's engine.

    Why this test exists: the single-file uninstall checks ``exists()``, which
    follows the link -- a dangling link would be skipped and left behind. And
    deleting through the link would remove the engine Original Centaur itself
    runs.

    How a regression manifests: the link survives uninstall, or the imported
    binary is gone after it.
    """
    _import_binary(imported_binary)
    manager = _manager(tmp_path)
    assert manager.install_engine(NAME) is True
    if not binary_still_present:
        imported_binary.unlink()

    assert manager.uninstall_engine(NAME) is True

    assert not os.path.lexists(_link(tmp_path))
    assert imported_binary.exists() is binary_still_present
