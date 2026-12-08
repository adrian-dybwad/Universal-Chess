"""How a prebuilt engine directory from the release archive is installed.

Why these tests exist
---------------------
The release workflow stages ``<arch>/maia/`` with its weight directories before
it builds lc0, and a failed engine build is skipped so the rest still ship. An
archive can therefore carry a ``maia/`` with weights and no ``lc0``. The
installer copied any such directory and reported the install as done, so Maia
was recorded as installed with no binary to run.

The archive is a real tar.gz served through a stand-in for ``requests.get``;
the source build that the installer falls back to is recorded, not run.
"""

import contextlib
import io
import stat
import tarfile
from types import SimpleNamespace

import pytest

from universalchess.managers import engine_manager as em
from universalchess.managers.engine_manager import EngineManager
from universalchess.services import engine_bootstrap

ARCH = "arm64"
ENGINE = "maia"
BINARY = em.ENGINES[ENGINE].binary_path
ARCHIVE_NAME = em.PREBUILT_ARCHIVE_NAME_TEMPLATE.format(arch=ARCH)
ARCHIVE_URL = f"https://example.invalid/{ARCHIVE_NAME}"
WEIGHTS = "maia_weights/maia-1100.pb.gz"
HTTP_OK = 200


def _archive(*, with_binary: bool) -> bytes:
    """A gzipped engine archive whose ``<arch>/maia/`` holds weights and maybe lc0."""
    members = {f"{ARCH}/{ENGINE}/{WEIGHTS}": b"weights"}
    if with_binary:
        members[f"{ARCH}/{ENGINE}/{BINARY}"] = b"\x7fELF"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _serve(archive: bytes, requested: list[str]):
    """Stand in for ``requests.get``: the releases list, then the archive itself.

    Appends every URL asked for to ``requested``.
    """
    releases = [
        {
            "tag_name": "engines-latest",
            "assets": [{"name": ARCHIVE_NAME, "browser_download_url": ARCHIVE_URL}],
        }
    ]

    def get(url, **_kwargs):
        requested.append(url)
        if url == em.GITHUB_RELEASES_URL:
            return SimpleNamespace(status_code=HTTP_OK, json=lambda: releases)
        assert url == ARCHIVE_URL
        return SimpleNamespace(
            status_code=HTTP_OK,
            headers={"content-length": str(len(archive))},
            iter_content=lambda **_chunking: [archive],
        )

    return get


@pytest.fixture
def install(monkeypatch, tmp_path):
    """Return a function that installs Maia from ``archive`` and reports what happened."""
    engines_dir = tmp_path / "engines"

    @contextlib.contextmanager
    def acquired_build_memory(*_args, **_kwargs):
        yield True

    monkeypatch.setattr(em, "BUILD_TMP", str(tmp_path / "build"))
    monkeypatch.setattr(em, "build_memory", acquired_build_memory)
    monkeypatch.setattr(em, "host_has_neon", lambda: True)
    monkeypatch.setattr(engine_bootstrap, "initialize_profiles", lambda *_a, **_k: None)

    def run(archive: bytes, *, cpu: str = "aarch64"):
        records = SimpleNamespace(record_install=lambda *_a, **_k: None)
        manager = EngineManager(engines_dir=str(engines_dir), record_store=records)
        source_builds = []

        def refused_source_build(engine, *_args, **_kwargs) -> bool:
            source_builds.append(engine.name)
            return False

        requested: list[str] = []
        monkeypatch.setattr(em.requests, "get", _serve(archive, requested))
        monkeypatch.setattr(em.platform, "machine", lambda: cpu)
        monkeypatch.setattr(manager, "_get_arch", lambda: ARCH)
        monkeypatch.setattr(manager, "_install_from_source", refused_source_build)
        installed = manager.install_engine(ENGINE)
        return SimpleNamespace(
            installed=installed,
            source_builds=source_builds,
            installed_dir=engines_dir / ENGINE,
            requested=requested,
        )

    return run


def test_a_prebuilt_directory_with_its_binary_is_installed_without_a_source_build(install):
    """The archive's Maia directory is copied whole and lc0 made executable.

    Why this test exists: it is the control for the test below, showing that a
    complete directory still installs from the archive. How a regression
    manifests: a source build is recorded, a file is missing from the install,
    or lc0 is not executable.
    """
    result = install(_archive(with_binary=True))
    installed_dir = result.installed_dir

    assert result.installed is True
    assert result.source_builds == []
    assert sorted(p.relative_to(installed_dir).as_posix() for p in installed_dir.rglob("*")) == [
        BINARY,
        "maia_weights",
        WEIGHTS,
    ]
    assert (installed_dir / BINARY).stat().st_mode & stat.S_IXUSR


def test_a_prebuilt_directory_without_its_binary_falls_back_to_a_source_build(install):
    """A Maia directory with weights and no lc0 is not installed from the archive.

    How the regression manifests: the weights-only directory is copied into
    the engines directory and the install reports success with no source
    build, leaving Maia recorded as installed with nothing to run.
    """
    result = install(_archive(with_binary=False))

    assert result.installed is False
    assert result.source_builds == [ENGINE]
    assert not result.installed_dir.exists()


def test_an_armv6_board_builds_from_source_without_asking_for_a_prebuilt(install):
    """A Pi Zero W never downloads the archive, even when a release carries one.

    Why this test exists: the armhf archive is built for ARMv7, which an ARMv6
    CPU cannot run, and both report the armhf token. How a regression
    manifests: the releases list or the archive is requested, and Maia is
    installed from a binary that dies with SIGILL on its first search.
    """
    result = install(_archive(with_binary=True), cpu="armv6l")

    assert result.requested == []
    assert result.source_builds == [ENGINE]
    assert not result.installed_dir.exists()
