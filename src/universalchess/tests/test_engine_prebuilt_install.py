"""How a prebuilt engine from the release archive is installed.

Why these tests exist
---------------------
The release workflow stages ``<arch>/maia/`` with its weight directories before
it builds lc0, and a failed engine build is skipped so the rest still ship. An
archive can therefore carry a ``maia/`` with weights and no ``lc0``. The
installer copied any such directory and reported the install as done, so Maia
was recorded as installed with no binary to run.

A prebuilt is also a copy of each engine's licensed work, conveyed to the
board. The archive carries every engine's license texts and the address of the
source it was built from under ``<arch>/licenses/<engine>/``; the installer
places them beside the engine and refuses a prebuilt that arrives without them.

The archive is a real tar.gz served through a stand-in for ``requests.get``;
the source build that the installer falls back to is recorded, not run.
"""

import contextlib
import io
import json
import stat
import tarfile
from types import SimpleNamespace

import pytest

from universalchess.managers import engine_manager as em
from universalchess.managers.engine_manager import EngineManager
from universalchess.services import engine_bootstrap

ARCH = "arm64"
DIRECTORY_ENGINE = "maia"
FILE_ENGINE = "claudia"
MAIA_BINARY = em.ENGINES[DIRECTORY_ENGINE].binary_path
ARCHIVE_NAME = em.PREBUILT_ARCHIVE_NAME_TEMPLATE.format(arch=ARCH)
ARCHIVE_URL = f"https://example.invalid/{ARCHIVE_NAME}"
WEIGHTS = "maia_weights/maia-1100.pb.gz"
HTTP_OK = 200
ELF_BYTES = b"\x7fELF"
LICENSE_TEXT = b"GNU GENERAL PUBLIC LICENSE\n"
SOURCE_URL_TEMPLATE = (
    "https://example.invalid/releases/download/engines-1/{engine}-arm64-source.tar.gz"
)


def _notices(engine: str) -> dict[str, bytes]:
    """The license members an archive carries for ``engine``."""
    source = {
        "engine": engine,
        "source_url": SOURCE_URL_TEMPLATE.format(engine=engine),
    }
    return {
        f"{ARCH}/licenses/{engine}/COPYING": LICENSE_TEXT,
        f"{ARCH}/licenses/{engine}/SOURCE.txt": b"Corresponding source: see source.json\n",
        f"{ARCH}/licenses/{engine}/source.json": json.dumps(source).encode(),
    }


def _engine_members(engine: str, *, with_binary: bool = True) -> dict[str, bytes]:
    """The members an archive carries for ``engine``'s binary and its own files."""
    if engine == DIRECTORY_ENGINE:
        members = {f"{ARCH}/{engine}/{WEIGHTS}": b"weights"}
        if with_binary:
            members[f"{ARCH}/{engine}/{MAIA_BINARY}"] = ELF_BYTES
        return members
    return {f"{ARCH}/{engine}": ELF_BYTES} if with_binary else {}


def _archive(members: dict[str, bytes]) -> bytes:
    """A gzipped engine archive holding ``members``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _complete_archive(engine: str) -> bytes:
    return _archive({**_engine_members(engine), **_notices(engine)})


def _serve(archive: bytes, requested: list[str]):
    """Stand in for ``requests.get``: the releases list, then the archive itself.

    Appends every URL asked for to ``requested``.
    """
    releases = [
        {
            "tag_name": "engines-1",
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


def _tree(root) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


@pytest.fixture
def engines_dir(tmp_path):
    return tmp_path / "engines"


@pytest.fixture
def manager(monkeypatch, tmp_path, engines_dir):
    """An EngineManager whose source builds are recorded on it instead of run."""

    @contextlib.contextmanager
    def acquired_build_memory(*_args, **_kwargs):
        yield True

    monkeypatch.setenv("UC_EVENT_LOG_PATH", str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(em, "BUILD_TMP", str(tmp_path / "build"))
    monkeypatch.setattr(em, "build_memory", acquired_build_memory)
    monkeypatch.setattr(em, "host_has_neon", lambda: True)
    monkeypatch.setattr(engine_bootstrap, "initialize_profiles", lambda *_a, **_k: None)

    records = SimpleNamespace(
        record_install=lambda *_a, **_k: None, record_uninstall=lambda *_a, **_k: None
    )
    built = EngineManager(engines_dir=str(engines_dir), record_store=records)
    built.source_builds = []
    built.source_build_succeeds = False

    def recorded_source_build(engine, *_args, **_kwargs) -> bool:
        built.source_builds.append(engine.name)
        return built.source_build_succeeds

    monkeypatch.setattr(built, "_get_arch", lambda: ARCH)
    monkeypatch.setattr(built, "_install_from_source", recorded_source_build)
    return built


@pytest.fixture
def install(monkeypatch, manager, engines_dir):
    """Return a function that installs an engine from ``archive`` and reports what happened."""

    def run(archive: bytes, *, engine: str = DIRECTORY_ENGINE, cpu: str = "aarch64"):
        requested: list[str] = []
        monkeypatch.setattr(em.requests, "get", _serve(archive, requested))
        monkeypatch.setattr(em.platform, "machine", lambda: cpu)
        installed = manager.install_engine(engine)
        return SimpleNamespace(
            installed=installed,
            source_builds=list(manager.source_builds),
            installed_dir=engines_dir / engine,
            notices_dir=engines_dir / "licenses" / engine,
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
    result = install(_complete_archive(DIRECTORY_ENGINE))
    installed_dir = result.installed_dir

    assert result.installed is True
    assert result.source_builds == []
    assert _tree(installed_dir) == [MAIA_BINARY, "maia_weights", WEIGHTS]
    assert (installed_dir / MAIA_BINARY).stat().st_mode & stat.S_IXUSR


def test_a_prebuilt_directory_without_its_binary_falls_back_to_a_source_build(install):
    """A Maia directory with weights and no lc0 is not installed from the archive.

    How the regression manifests: the weights-only directory is copied into
    the engines directory and the install reports success with no source
    build, leaving Maia recorded as installed with nothing to run.
    """
    archive = _archive(
        {**_engine_members(DIRECTORY_ENGINE, with_binary=False), **_notices(DIRECTORY_ENGINE)}
    )

    result = install(archive)

    assert result.installed is False
    assert result.source_builds == [DIRECTORY_ENGINE]
    assert not result.installed_dir.exists()
    assert not result.notices_dir.exists()


def test_an_armv6_board_builds_from_source_without_asking_for_a_prebuilt(install):
    """A Pi Zero W never downloads the archive, even when a release carries one.

    Why this test exists: the armhf archive is built for ARMv7, which an ARMv6
    CPU cannot run, and both report the armhf token. How a regression
    manifests: the releases list or the archive is requested, and Maia is
    installed from a binary that dies with SIGILL on its first search.
    """
    result = install(_complete_archive(DIRECTORY_ENGINE), cpu="armv6l")

    assert result.requested == []
    assert result.source_builds == [DIRECTORY_ENGINE]
    assert not result.installed_dir.exists()


@pytest.mark.parametrize("engine", [DIRECTORY_ENGINE, FILE_ENGINE])
def test_a_prebuilt_installs_its_license_notices_beside_the_engine(install, engine):
    """The engine's license texts and source address land in licenses/<engine>/.

    Why this test exists: the licenses of the conveyed engines require their
    notices to go with the binary, and GPLv3 6(d) the directions to its
    source; the board is where the binary ends up. Covers both the directory
    layout (Maia) and a single binary. How a regression manifests: the files
    are left in the extract directory and deleted with it, so the board holds
    a binary and nothing saying what license it is under.
    """
    result = install(_complete_archive(engine), engine=engine)

    assert result.installed is True
    assert result.source_builds == []
    assert _tree(result.notices_dir) == ["COPYING", "SOURCE.txt", "source.json"]
    assert (result.notices_dir / "COPYING").read_bytes() == LICENSE_TEXT


@pytest.mark.parametrize(
    ("engine", "notices"),
    [
        pytest.param(FILE_ENGINE, {}, id="no-notices"),
        pytest.param(DIRECTORY_ENGINE, _notices(FILE_ENGINE), id="another-engines-notices"),
        pytest.param(
            FILE_ENGINE,
            {k: v for k, v in _notices(FILE_ENGINE).items() if not k.endswith("source.json")},
            id="no-source-address",
        ),
    ],
)
def test_a_prebuilt_without_its_own_notices_is_not_installed(install, engine, notices):
    """An archive lacking the engine's notices, or its source address, is not used.

    Why this test exists: an engine conveyed without its license notices or a
    way to its source breaks the license it is under, so the installer fails
    closed and builds from source, which conveys nothing. How a regression
    manifests: the binary is copied into the engines directory and no source
    build is recorded.
    """
    result = install(_archive({**_engine_members(engine), **notices}), engine=engine)

    assert result.installed is False
    assert result.source_builds == [engine]
    assert not result.installed_dir.exists()
    assert not result.notices_dir.exists()


@pytest.mark.parametrize("engine", [DIRECTORY_ENGINE, FILE_ENGINE])
def test_uninstalling_a_prebuilt_removes_its_notices(install, manager, engine):
    """Uninstall leaves no licenses/<engine>/ behind.

    Regression: the notices stay after the engine is gone, and the engine
    card goes on linking to the source of a binary that is no longer there.
    """
    result = install(_complete_archive(engine), engine=engine)
    assert result.notices_dir.is_dir()

    assert manager.uninstall_engine(engine) is True

    assert not result.notices_dir.exists()
    assert not result.installed_dir.exists()


def test_a_source_build_over_a_prebuilt_removes_the_prebuilts_notices(install, manager):
    """Rebuilding from source drops the notices that described the prebuilt.

    The ref is not the canonical one, so the prebuilt is not allowed and the
    source build runs. Regression: the board keeps a source address for a
    binary it replaced, so the card links to source that does not match what
    is installed.
    """
    first = install(_complete_archive(FILE_ENGINE), engine=FILE_ENGINE)
    assert first.notices_dir.is_dir()
    manager.source_build_succeeds = True

    rebuilt = manager.install_engine(FILE_ENGINE, ref="v1.0")

    assert rebuilt is True
    assert manager.source_builds == [FILE_ENGINE]
    assert not first.notices_dir.exists()


def test_the_installed_source_address_is_read_from_the_notices(install, manager):
    """installed_source_url names the source of the prebuilt that is installed.

    Regression: the address is not found, and the engine card offers no way
    to the source of the binary on the board. None when nothing is installed
    from an archive.
    """
    assert manager.installed_source_url(FILE_ENGINE) is None

    install(_complete_archive(FILE_ENGINE), engine=FILE_ENGINE)

    assert manager.installed_source_url(FILE_ENGINE) == SOURCE_URL_TEMPLATE.format(
        engine=FILE_ENGINE
    )
