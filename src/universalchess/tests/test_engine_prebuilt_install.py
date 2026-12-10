# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How a prebuilt engine from the release archive is installed.

Why these tests exist
---------------------
An archive built before the release workflow stopped shipping Maia's nets
staged ``<arch>/maia/`` with its weight directories before it built lc0, and a
failed engine build is skipped so the rest still ship. Such an archive carries
a ``maia/`` with weights and no ``lc0``. The installer copied any such
directory and reported the install as done, so Maia was recorded as installed
with no binary to run.

A prebuilt is also a copy of each engine's licensed work, conveyed to the
board. The archive carries every engine's license texts and the address of the
source it was built from under ``<arch>/licenses/<engine>/``; the installer
places them beside the engine and refuses a prebuilt that arrives without them.

Maia's archive carries lc0 alone: the nets are fetched by the board from where
their authors publish them, so the project conveys none of them. The installer
runs the same download the Repair button does once the binary is in place.

The archive is run on the board, so it is installed only when it matches its
release's SHA256SUMS.txt and the signature over that manifest verifies against
the keyring the package ships, as an app update is.

The archive is a real tar.gz served through a stand-in for ``requests.get``,
beside a manifest listing its real digest; sqv is a stand-in verifier that
records what it was given. The source build that the installer falls back to
is recorded, not run, and the net download is a stand-in for the script's
process that writes the nets.
"""

import contextlib
import hashlib
import io
import json
import stat
import tarfile
from types import SimpleNamespace

import pytest

from universalchess.managers import engine_manager as em
from universalchess.managers.engine_manager import EngineManager
from universalchess.services import engine_bootstrap
from universalchess.utils.signed_manifest import (
    CHECKSUMS_ASSET_NAME,
    CHECKSUMS_SIGNATURE_ASSET_NAME,
)

ARCH = "arm64"
DIRECTORY_ENGINE = "maia"
FILE_ENGINE = "claudia"
MAIA_BINARY = em.ENGINES[DIRECTORY_ENGINE].binary_path
ARCHIVE_NAME = em.PREBUILT_ARCHIVE_NAME_TEMPLATE.format(arch=ARCH)
ARCHIVE_URL = f"https://example.invalid/{ARCHIVE_NAME}"
MANIFEST_URL = f"https://example.invalid/{CHECKSUMS_ASSET_NAME}"
SIGNATURE_URL = f"https://example.invalid/{CHECKSUMS_SIGNATURE_ASSET_NAME}"
SIGNATURE_TEXT = "-----BEGIN PGP SIGNATURE-----\nstand-in\n-----END PGP SIGNATURE-----\n"
SIGNED_ASSETS = [
    {"name": ARCHIVE_NAME, "browser_download_url": ARCHIVE_URL},
    {"name": CHECKSUMS_ASSET_NAME, "browser_download_url": MANIFEST_URL},
    {"name": CHECKSUMS_SIGNATURE_ASSET_NAME, "browser_download_url": SIGNATURE_URL},
]
WEIGHTS = "maia_weights/maia-1100.pb.gz"
MAIA_NETS = em.ENGINES[DIRECTORY_ENGINE].required_net
NET_FETCH_COMMANDS = em.ENGINES[DIRECTORY_ENGINE].repair_commands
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
        if with_binary:
            return {f"{ARCH}/{engine}/{MAIA_BINARY}": ELF_BYTES}
        # The shape an archive from before lc0 alone was shipped took when the
        # lc0 build failed: the weights it staged first, and nothing to run them.
        return {f"{ARCH}/{engine}/{WEIGHTS}": b"weights"}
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


def _manifest_for(archive: bytes) -> str:
    """The SHA256SUMS.txt a release publishes for ``archive``."""
    return f"{hashlib.sha256(archive).hexdigest()}  {ARCHIVE_NAME}\n"


def _serve(archive: bytes, requested: list[str], *, manifest: str, assets: list[dict]):
    """Stand in for ``requests.get``: the releases list, then each asset it names.

    Appends every URL asked for to ``requested``.
    """
    releases = [{"tag_name": "engines-1", "assets": assets}]
    bodies = {
        ARCHIVE_URL: archive,
        MANIFEST_URL: manifest.encode(),
        SIGNATURE_URL: SIGNATURE_TEXT.encode(),
    }

    def get(url, **_kwargs):
        requested.append(url)
        if url == em.GITHUB_RELEASES_URL:
            return SimpleNamespace(status_code=HTTP_OK, json=lambda: releases)
        body = bodies[url]
        return SimpleNamespace(
            status_code=HTTP_OK,
            headers={"content-length": str(len(body))},
            iter_content=lambda **_chunking: [body],
        )

    return get


def _tree(root) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


@pytest.fixture
def engines_dir(tmp_path):
    return tmp_path / "engines"


@pytest.fixture
def manager(monkeypatch, tmp_path, engines_dir):
    """An EngineManager whose source builds and commands are recorded on it instead of run.

    A command stands in for Maia's net download: it exits with
    ``command_returncode`` and, on success, writes every net the script fetches.
    """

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

    def recorded_signature_check(manifest_path, signature_path) -> bool:
        built.verified.append((manifest_path.read_text(), signature_path.read_text()))
        return built.signature_verifies

    built = EngineManager(
        engines_dir=str(engines_dir),
        record_store=records,
        signature_verifier=recorded_signature_check,
    )
    built.verified = []
    built.signature_verifies = True
    built.source_builds = []
    built.source_build_succeeds = False

    def recorded_source_build(engine, *_args, **_kwargs) -> bool:
        built.source_builds.append(engine.name)
        return built.source_build_succeeds

    built.commands = []
    built.command_returncode = 0

    def recorded_command(cmd, *_args, **_kwargs) -> tuple[int, str]:
        built.commands.append(cmd)
        if built.command_returncode != 0:
            return built.command_returncode, "wget: unable to resolve host address"
        nets_dir = engines_dir / MAIA_NETS.subdir
        nets_dir.mkdir(parents=True, exist_ok=True)
        for net in MAIA_NETS.expected_files:
            (nets_dir / net).write_bytes(b"net")
        return 0, ""

    monkeypatch.setattr(built, "_get_arch", lambda: ARCH)
    monkeypatch.setattr(built, "_install_from_source", recorded_source_build)
    monkeypatch.setattr(built, "_run_monitored_command", recorded_command)
    return built


@pytest.fixture
def install(monkeypatch, manager, engines_dir):
    """Return a function that installs an engine from ``archive`` and reports what happened."""

    def run(
        archive: bytes,
        *,
        engine: str = DIRECTORY_ENGINE,
        cpu: str = "aarch64",
        manifest: str | None = None,
        assets: list[dict] = SIGNED_ASSETS,
    ):
        requested: list[str] = []
        manifest_text = _manifest_for(archive) if manifest is None else manifest
        monkeypatch.setattr(
            em.requests, "get", _serve(archive, requested, manifest=manifest_text, assets=assets)
        )
        monkeypatch.setattr(em.platform, "machine", lambda: cpu)
        installed = manager.install_engine(engine)
        return SimpleNamespace(
            installed=installed,
            source_builds=list(manager.source_builds),
            commands=list(manager.commands),
            installed_dir=engines_dir / engine,
            notices_dir=engines_dir / "licenses" / engine,
            requested=requested,
        )

    return run


def test_a_prebuilt_maia_is_installed_and_its_nets_fetched_by_the_board(install):
    """The archive's lc0 is copied and made executable, then the board downloads the nets.

    Why this test exists: the archive carries no nets, so a prebuilt Maia is
    playable only once the board has fetched them; it is also the control for
    the test below, showing that a complete directory installs from the
    archive. How a regression manifests: no download command runs and Maia is
    reported installed with no nets, which the card shows as Needs Repair
    straight after an install; or a source build is recorded, or lc0 is not
    executable.
    """
    result = install(_complete_archive(DIRECTORY_ENGINE))
    installed_dir = result.installed_dir

    assert result.installed is True
    assert result.source_builds == []
    assert result.commands == NET_FETCH_COMMANDS
    assert _tree(installed_dir) == sorted(
        [MAIA_BINARY, "maia_weights", *(f"maia_weights/{net}" for net in MAIA_NETS.expected_files)]
    )
    assert (installed_dir / MAIA_BINARY).stat().st_mode & stat.S_IXUSR


def test_the_archive_is_checked_against_the_manifest_and_signature_its_release_publishes(
    install, manager
):
    """The verifier is given the manifest and signature downloaded from the archive's release.

    Why this test exists: the signature vouches for the manifest, and only
    the manifest published beside the archive lists its digest. How a
    regression manifests: the install succeeds with no verification, or with
    files other than that release's manifest and signature.
    """
    archive = _complete_archive(FILE_ENGINE)

    result = install(archive, engine=FILE_ENGINE)

    assert result.installed is True
    assert manager.verified == [(_manifest_for(archive), SIGNATURE_TEXT)]


UNSIGNED_ASSETS = SIGNED_ASSETS[:1]
TAMPERED_MANIFEST = f"{'0' * 64}  {ARCHIVE_NAME}\n"
MANIFEST_WITHOUT_ARCHIVE = f"{'0' * 64}  engines-armhf.tar.gz\n"


@pytest.mark.parametrize(
    ("signature_verifies", "manifest", "assets"),
    [
        pytest.param(False, None, SIGNED_ASSETS, id="signature-does-not-verify"),
        pytest.param(True, TAMPERED_MANIFEST, SIGNED_ASSETS, id="digest-differs"),
        pytest.param(True, MANIFEST_WITHOUT_ARCHIVE, SIGNED_ASSETS, id="archive-not-listed"),
        pytest.param(True, None, UNSIGNED_ASSETS, id="release-not-signed"),
    ],
)
def test_an_archive_that_its_signed_manifest_does_not_vouch_for_is_not_installed(
    install, manager, signature_verifies, manifest, assets
):
    """The engine builds from source, and nothing from the archive reaches the engines directory.

    Why this test exists: the archive's binaries run as the board's user, so
    one replaced on the release, or altered in transit, must not be
    installed; a release without a signed manifest is not even downloaded
    from. How a regression manifests: the binary or its notices are
    installed, no source build is recorded, or an unsigned release's archive
    is downloaded.
    """
    manager.signature_verifies = signature_verifies

    result = install(
        _complete_archive(FILE_ENGINE), engine=FILE_ENGINE, manifest=manifest, assets=assets
    )

    assert result.installed is False
    assert result.source_builds == [FILE_ENGINE]
    assert not result.installed_dir.exists()
    assert not result.notices_dir.exists()
    assert (ARCHIVE_URL in result.requested) is (assets is SIGNED_ASSETS)


def test_a_prebuilt_maia_whose_nets_do_not_download_is_left_for_repair(install, manager):
    """A failed net download fails the install and keeps lc0, so Repair can finish it.

    Why this test exists: a download failure is a network problem, and an hour
    of compiling would not fix it. How a regression manifests: the install
    reports success with no nets, or a source build is recorded, or lc0 and
    its notices are removed so the user has to start over.
    """
    manager.command_returncode = 1

    result = install(_complete_archive(DIRECTORY_ENGINE))

    assert result.installed is False
    assert result.source_builds == []
    assert result.commands == NET_FETCH_COMMANDS
    assert "unable to resolve host address" in manager.get_install_error()
    assert manager.needs_repair(DIRECTORY_ENGINE) is True
    assert _tree(result.installed_dir) == [MAIA_BINARY]
    assert result.notices_dir.is_dir()


def test_a_prebuilt_engine_with_no_nets_runs_no_download(install):
    """A single-binary prebuilt runs no command after it is copied.

    Regression: the net download is run for every prebuilt, and an engine
    with no repair commands fails or runs something it does not declare.
    """
    result = install(_complete_archive(FILE_ENGINE), engine=FILE_ENGINE)

    assert result.installed is True
    assert result.commands == []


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


RODENT = "rodentIV"
ARASAN = "arasan"
RODENT_EXTRAS = {
    f"{ARCH}/personalities/basic.ini": b"[personality]\n",
    f"{ARCH}/books/rodent.bin": b"book",
}
ARASAN_EXTRAS = {f"{ARCH}/arasan-net.nnue": b"nnue"}


@pytest.mark.parametrize(
    ("engine", "extras", "installed_extras"),
    [
        pytest.param(RODENT, RODENT_EXTRAS, ["books", "personalities"], id="rodent-complete"),
        pytest.param(ARASAN, ARASAN_EXTRAS, ["arasan-net.nnue"], id="arasan-complete"),
        pytest.param(RODENT, {}, None, id="rodent-no-extras"),
        pytest.param(
            RODENT,
            {k: v for k, v in RODENT_EXTRAS.items() if "books" not in k},
            None,
            id="rodent-no-books",
        ),
        pytest.param(ARASAN, {}, None, id="arasan-no-network"),
    ],
)
def test_a_prebuilt_is_installed_only_with_every_file_its_engine_needs_beside_it(
    install, engines_dir, engine, extras, installed_extras
):
    """A binary whose archive lacks a declared extra file is built from source instead.

    Why this test exists: the extras are part of what the engine needs to run.
    Arasan without its network fails at the first search with "failed to
    open network file", and Rodent IV without its personalities and books
    has no styles. The installer logged a warning and installed the binary
    anyway. Each extra is a literal name or a glob (Arasan's *.nnue), and a
    glob with no match is missing too. How a regression manifests: an
    incomplete case reports installed with no source build, or a complete one
    falls back to building.
    """
    archive = _archive({**_engine_members(engine), **extras, **_notices(engine)})

    result = install(archive, engine=engine)

    if installed_extras is None:
        assert result.installed is False
        assert result.source_builds == [engine]
        assert not result.installed_dir.exists()
        assert not result.notices_dir.exists()
    else:
        assert result.installed is True
        assert result.source_builds == []
        for name in installed_extras:
            assert (engines_dir / name).exists()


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
