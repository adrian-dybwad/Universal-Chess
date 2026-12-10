# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the release build packages an engine with its licenses and source.

Why these tests exist
---------------------
A prebuilt engine is a copy of someone's licensed work that this project
conveys. scripts/engines/engine-packaging.sh is what makes each archive entry
carry what the licenses ask for: the engine's license files, the address of
the corresponding source of that exact build, and that source itself as a
tarball for the same release. It also refuses a binary a board could not run:
one linked against a library the package does not provide, a static C binary
(glibc linked in), or one that does not answer UCI under the emulated board
CPU. An engine that fails any of it is left out, and boards build it from
source.

The library runs as real bash on real files and git checkouts. ``readelf`` is
a stand-in printing real ``readelf -d`` output, and engines are shell scripts
speaking UCI, since neither an ARM binary nor binutils is available where the
tests run.
"""

import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from universalchess.managers.engine_manager import ENGINES, arch_unsupported_reason

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGING_LIBRARY = REPO_ROOT / "scripts" / "engines" / "engine-packaging.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")
ARCH = "arm64"
ENGINE = "fakeengine"
UPSTREAM = "https://example.invalid/upstream/fakeengine.git"
SOURCE_URL_BASE = "https://example.invalid/releases/download/engines-7"
SOURCE_ARCHIVE = f"{ENGINE}-{ARCH}-source.tar.gz"
SOURCE_URL = f"{SOURCE_URL_BASE}/{SOURCE_ARCHIVE}"
LICENSE_TEXT = "GNU GENERAL PUBLIC LICENSE\n"
SMOKE_SECONDS = 5

pytestmark = pytest.mark.skipif(BASH is None or GIT is None, reason="bash or git is not installed")

DYNAMIC_ALLOWED = """
Dynamic section at offset 0x1fd78 contains 27 entries:
  Tag        Type                         Name/Value
 0x0000000000000001 (NEEDED)             Shared library: [libstdc++.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [libm.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
 0x000000000000000c (INIT)               0x1000
"""
DYNAMIC_FOREIGN = DYNAMIC_ALLOWED.replace("libm.so.6", "libtcmalloc.so.4")
DYNAMIC_VECTOR_MATH = DYNAMIC_ALLOWED.replace("libm.so.6", "libmvec.so.1")
STATIC = "\nThere is no dynamic section in this file.\n"

UCI_ENGINE = """#!/bin/sh
while read -r line; do
  case "$line" in
    uci) echo "id name Fake"; echo "uciok" ;;
    isready) echo "readyok" ;;
    go*) echo "info depth 4"; echo "bestmove e2e4" ;;
    quit) exit 0 ;;
  esac
done
"""
CRASHING_ENGINE = "#!/bin/sh\nkill -ILL $$\n"
COMPILERS = ("cc", "c++", "gcc", "g++", "clang", "clang++")
BOARD_CPU_FLAGS = {
    "arm64": ["-march=armv8-a"],
    "armhf": ["-march=armv7-a", "-mfpu=neon-vfpv4", "-mfloat-abi=hard"],
}
SILENT_ENGINE = '#!/bin/sh\nwhile read -r line; do [ "$line" = quit ] && exit 0; done\n'


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603  # nosec B603  # git with fixed arguments on a temporary checkout
        [GIT, "-C", str(tree), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def upstream(tmp_path) -> Path:
    """A git checkout standing in for an engine's clone, with its own LICENSE."""
    tree = tmp_path / "checkout"
    (tree / "src").mkdir(parents=True)
    (tree / "LICENSE").write_text(LICENSE_TEXT)
    (tree / "src" / "main.c").write_text(
        "/* Copyright (c) 2014, Someone.\n * Redistributions in binary form must reproduce\n"
        " * the above copyright notice.\n */\nint main(void) { return 0; }\n"
    )
    _git(tree, "init", "-q")
    _git(tree, "add", "-A")
    _git(
        tree,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-q",
        "-m",
        "upstream",
    )
    _git(tree, "remote", "add", "origin", UPSTREAM)
    return tree


@pytest.fixture
def layout(tmp_path):
    """The directories the library reads its settings from."""
    paths = {
        "archive": tmp_path / "engine-binaries" / ARCH,
        "sources": tmp_path / "engine-binaries" / "sources",
        "stages": tmp_path / "stages",
        "fakebin": tmp_path / "fakebin",
        "build_script": tmp_path / "ci-build-engines.sh",
    }
    paths["fakebin"].mkdir()
    readelf = paths["fakebin"] / "readelf"
    # Prints the file $FAKE_READELF names when set, else an allowed dynamic
    # section; fails like readelf on a missing file.
    readelf.write_text(
        '#!/bin/sh\n[ "$1" = -d ] || exit 2\n[ -f "$2" ] || { echo "readelf: Error: '
        "'$2': No such file\" >&2; exit 1; }\n"
        'if [ -n "${FAKE_READELF:-}" ]; then cat "$FAKE_READELF"; else cat <<EOF\n'
        f"{DYNAMIC_ALLOWED}EOF\nfi\n"
    )
    readelf.chmod(0o755)
    paths["build_script"].write_text("# the release build's own script\n")
    return paths


def _run(layout, recipe: str, *, source_url_base: str = SOURCE_URL_BASE):
    """Source the library, define ``recipe`` and run it; return the completed process."""
    script = f"""
set -u
PACKAGE_ARCH={ARCH}
ARCHIVE_DIR="{layout["archive"]}"
SOURCES_DIR="{layout["sources"]}"
STAGE_ROOT="{layout["stages"]}"
SOURCE_URL_BASE="{source_url_base}"
SMOKE_SECONDS={SMOKE_SECONDS}
BUILD_FILES=("{layout["build_script"]}")
PATH="{layout["fakebin"]}:$PATH"
source "{PACKAGING_LIBRARY}"
{recipe}
"""
    return subprocess.run(  # noqa: S603  # nosec B603  # runs the repo's own library on test files
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _engine_recipe(upstream: Path, engine_script: str = UCI_ENGINE, extra: str = "") -> str:
    """A <name>_build that records the source, copies the license and stages a binary."""
    return f"""
{ENGINE}_build() {{
	record_source {ENGINE} "{upstream}"
	copy_licenses {ENGINE} "{upstream}" . LICENSE
	cat > "${{ENGINE_STAGE}}/{ENGINE}" <<'ENGINE_EOF'
{engine_script}ENGINE_EOF
	chmod +x "${{ENGINE_STAGE}}/{ENGINE}"
	{extra}
}}
build_engine {ENGINE}
echo "SUCCEEDED=${{SUCCEEDED[*]:-}} FAILED=${{FAILED[*]:-}}"
"""


def _outcome(result) -> str:
    return result.stdout.strip().splitlines()[-1]


def _tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) if root.exists() else []


def test_a_complete_engine_ships_with_its_licenses_and_source(layout, upstream):
    """The binary, its license, SOURCE.txt and source.json land in the archive tree.

    Why this test exists: these are what a board installs beside a prebuilt
    and what the installer refuses a prebuilt without. How a regression
    manifests: the engine is reported failed, a file is missing, or
    source.json names another commit, repository or source address than the
    build used.
    """
    result = _run(layout, _engine_recipe(upstream))

    assert _outcome(result) == f"SUCCEEDED={ENGINE} FAILED=", result.stderr
    notices = f"licenses/{ENGINE}"
    assert _tree(layout["archive"]) == [
        ENGINE,
        "licenses",
        notices,
        f"{notices}/LICENSE",
        f"{notices}/SOURCE.txt",
        f"{notices}/source.json",
    ]
    assert (layout["archive"] / notices / "LICENSE").read_text() == LICENSE_TEXT
    assert json.loads((layout["archive"] / notices / "source.json").read_text()) == {
        "engine": ENGINE,
        "arch": ARCH,
        "source_url": SOURCE_URL,
        "upstream_repository": UPSTREAM,
        "upstream_commit": _git(upstream, "rev-parse", "HEAD"),
    }
    source_txt = (layout["archive"] / notices / "SOURCE.txt").read_text()
    assert SOURCE_URL in source_txt
    assert _git(upstream, "rev-parse", "HEAD") in source_txt


def test_the_source_tarball_holds_the_tree_as_built_and_the_build_scripts(layout, upstream):
    """The release's source tarball is the checkout without .git, plus the build scripts.

    Why this test exists: GPLv3 asks for the source of the exact build,
    including the scripts that control its compilation, and the tarball is
    what the binary's SOURCE.txt points to. The excluded path stands for a
    build directory configured before the snapshot. How a regression
    manifests: the tarball is missing, carries .git or the excluded path,
    lacks a source file, or lacks the release build's script.
    """
    (upstream / "build").mkdir()
    (upstream / "build" / "build.ninja").write_text("rule cc\n")
    recipe = _engine_recipe(upstream).replace(
        f'record_source {ENGINE} "{upstream}"', f'record_source {ENGINE} "{upstream}" build'
    )

    result = _run(layout, recipe)

    assert _outcome(result) == f"SUCCEEDED={ENGINE} FAILED=", result.stderr
    with tarfile.open(layout["sources"] / SOURCE_ARCHIVE) as tar:
        names = sorted(tar.getnames())
    root = f"{ENGINE}-{ARCH}-source"
    assert names == [
        root,
        f"{root}/LICENSE",
        f"{root}/src",
        f"{root}/src/main.c",
        f"{root}/universal-chess-build",
        f"{root}/universal-chess-build/ci-build-engines.sh",
    ]


@pytest.mark.parametrize(
    ("case", "recipe_edit"),
    [
        pytest.param(
            "a command fails before the last one",
            lambda recipe: recipe.replace("\tchmod +x", "\tfalse\n\tchmod +x"),
            id="set-e-honoured",
        ),
        pytest.param(
            "no license is copied",
            lambda recipe: recipe.replace(f"\tcopy_licenses {ENGINE}", "\t: copy_licenses"),
            id="no-license",
        ),
        pytest.param(
            "a declared license file does not exist",
            lambda recipe: recipe.replace(" . LICENSE", " . LICENSE COPYING"),
            id="missing-license-file",
        ),
        pytest.param(
            "no source is recorded",
            lambda recipe: recipe.replace(f"\trecord_source {ENGINE}", "\t: record_source"),
            id="no-source",
        ),
    ],
)
def test_an_engine_missing_any_part_is_left_out(layout, upstream, case, recipe_edit):
    """An engine whose recipe or packaging fails ships nothing.

    Why this test exists: an archive entry without its license or source
    breaks the license it is under. The first case guards the bash trap the
    release build fell into: ``if ( set -e; ... )`` runs the subshell with
    errexit ignored, so a failed step was carried past and only the last
    command decided the outcome. How a regression manifests: the engine is
    reported as succeeded, or its binary, notices or source tarball is left in
    the release tree.
    """
    result = _run(layout, recipe_edit(_engine_recipe(upstream)))

    assert _outcome(result) == f"SUCCEEDED= FAILED={ENGINE}", case
    assert _tree(layout["archive"]) == []
    assert _tree(layout["sources"]) == []


def test_a_source_address_that_is_not_https_is_refused(layout, upstream):
    """record_source fails when the release address is not https.

    Regression: an http or file address is written into source.json, which the
    installer then refuses, so every prebuilt silently falls back to a build.
    """
    result = _run(layout, _engine_recipe(upstream), source_url_base="http://example.invalid/r")

    assert _outcome(result) == f"SUCCEEDED= FAILED={ENGINE}"
    assert "https" in result.stderr


@pytest.mark.parametrize(
    ("readelf_output", "static_ok", "ships"),
    [
        pytest.param(DYNAMIC_FOREIGN, False, False, id="foreign-library"),
        pytest.param(DYNAMIC_VECTOR_MATH, False, True, id="glibc-vector-math"),
        pytest.param(STATIC, False, False, id="static-c-binary"),
        pytest.param(STATIC, True, True, id="static-go-binary"),
    ],
)
def test_a_binary_ships_only_when_a_board_provides_what_it_links(
    layout, upstream, readelf_output, static_ok, ships
):
    """The binary's NEEDED libraries must be ones the package's dependencies install.

    Why this test exists: the container may hold libraries a board does not,
    and a binary needing one fails to start there. A static C binary carries
    glibc inside it, which the LGPL does not let ship without its relinking
    terms; a Go binary (Zahak) is static without glibc and declares so. How a
    regression manifests: a binary linking libtcmalloc, or a static one not
    declared static, is reported as succeeded; or the declared Go one fails,
    or one using glibc's vector math library (Demolito's -ffast-math on
    arm64) is refused although trixie's libc6 provides it.
    """
    readelf_file = layout["fakebin"] / "readelf-output.txt"
    readelf_file.write_text(readelf_output)
    extra = "ENGINE_STATIC_OK=1" if static_ok else ""
    recipe = f'export FAKE_READELF="{readelf_file}"\n' + _engine_recipe(upstream, extra=extra)

    result = _run(layout, recipe)

    expected = f"SUCCEEDED={ENGINE} FAILED=" if ships else f"SUCCEEDED= FAILED={ENGINE}"
    assert _outcome(result) == expected, result.stderr
    assert ((layout["archive"] / ENGINE).exists()) is ships


@pytest.mark.parametrize(
    ("engine_script", "smoke", "ships"),
    [
        pytest.param(UCI_ENGINE, "search", True, id="answers-a-search"),
        pytest.param(CRASHING_ENGINE, "search", False, id="dies-with-sigill"),
        pytest.param(SILENT_ENGINE, "uci", False, id="never-answers"),
    ],
)
def test_a_binary_ships_only_when_it_answers_uci_on_the_board_cpu(
    layout, upstream, engine_script, smoke, ships
):
    """The staged binary is run and must answer before it ships.

    Why this test exists: makefiles build with -march=native, and the build
    runs under QEMU with the board's CPU model; an instruction that CPU lacks
    kills the binary with SIGILL, which only running it shows. The silent
    engine stands for one that hangs: the smoke run must end on its own.
    How a regression manifests: a crashing or hanging binary is reported as
    succeeded, the run never returns and the test times out, or the CI log
    does not say which answer was missing.
    """
    recipe = _engine_recipe(upstream, engine_script, extra=f"ENGINE_SMOKE={smoke}")

    result = _run(layout, recipe)

    expected = f"SUCCEEDED={ENGINE} FAILED=" if ships else f"SUCCEEDED= FAILED={ENGINE}"
    assert _outcome(result) == expected, result.stderr
    assert ("uci_smoke:" in result.stderr) is not ships


@pytest.mark.parametrize("compiler", COMPILERS)
def test_a_compiler_builds_for_the_board_cpu_instead_of_native(layout, compiler):
    """compile_for_board_cpu replaces -march/-mcpu/-mtune=native with the board's flags.

    Why this test exists: the release build runs under QEMU, whose
    /proc/cpuinfo describes the host and not the emulated CPU, so "native"
    names whatever the runner is. On armhf that left NEON off and Koivisto's
    NEON path fell back to <immintrin.h>; on a host with newer cores it can
    emit instructions a Pi lacks. How a regression manifests: a native flag
    reaches the compiler, the board flags are missing or follow the recipe's
    own flags (which must stay able to override them), an argument holding
    a space is split, or the wrapper runs itself and the call never returns.
    """
    for tool in COMPILERS:
        fake = layout["fakebin"] / tool
        fake.write_text('#!/bin/sh\nbasename "$0"\nprintf \'%s\\n\' "$@"\n')
        fake.chmod(0o755)
    wrappers = layout["stages"] / "compilers"
    recipe = f"""
compile_for_board_cpu "{wrappers}" {" ".join(BOARD_CPU_FLAGS["armhf"])}
{compiler} -O2 -march=native -mcpu=native -mtune=native -c "a b.c"
"""

    result = _run(layout, recipe)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [compiler, *BOARD_CPU_FLAGS["armhf"], "-O2", "-c", "a b.c"]


CI_BUILD_SCRIPT = REPO_ROOT / "scripts" / "engines" / "ci-build-engines.sh"


@pytest.mark.parametrize("arch", ["arm64", "armhf"])
def test_the_release_compiles_for_the_oldest_board_cpu_of_each_arch(arch):
    """Each archive is compiled for the CPU the installer promises it runs on.

    Why this test exists: prebuilt_runs_on_cpu lets ARMv7 and every ARMv8
    board install a prebuilt, so the armhf archive must be ARMv7-A with
    NEON (Koivisto's NNUE has no scalar path) and the arm64 one plain
    ARMv8-A; and the wrappers must be in place before the first recipe
    compiles anything. How a regression manifests: the reported flags
    differ (an extension a Pi 3 lacks, or NEON lost on armhf), or the build
    loop starts before compile_for_board_cpu runs.
    """
    result = subprocess.run(  # noqa: S603  # nosec B603  # runs the repo's own build script in its reporting mode
        [BASH, str(CI_BUILD_SCRIPT), "--board-cpu-flags", arch],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    text = CI_BUILD_SCRIPT.read_text()

    assert result.stdout.split() == BOARD_CPU_FLAGS[arch]
    assert text.index('compile_for_board_cpu "') < text.index(
        'for engine in $(engines_for_arch "${ARCH}")'
    )


# Each embeds a network from a repository that states no license
# (jhonnold/berserk-networks, codedeliveryservice/RecklessNetworks), which no
# one but its authors can permit conveying.
ENGINES_WITH_UNLICENSED_NETWORKS = ("berserk", "reckless")


def _ci_built_engines(arch: str, only: str | None = None) -> list[str]:
    env = (
        {"PATH": "/usr/bin:/bin"}
        if only is None
        else {"PATH": "/usr/bin:/bin", "ONLY_ENGINES": only}
    )
    result = subprocess.run(  # noqa: S603  # nosec B603  # runs the repo's own build script in its listing mode
        [BASH, str(CI_BUILD_SCRIPT), "--list", arch],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env=env,
    )
    return result.stdout.split()


@pytest.mark.parametrize("arch", ["arm64", "armhf"])
def test_the_release_builds_exactly_the_engines_the_catalog_offers_prebuilt(arch):
    """Every engine the catalog marks has_prebuilt is built for each arch it runs on, and no other.

    Why this test exists: the installer asks for a prebuilt only when the
    catalog says one exists, so an engine built but not marked is conveyed
    for nothing, and one marked but not built sends every board to the
    archive and back. The arch gating must also agree with the catalog's.
    How a regression manifests: the lists differ, for instance Berserk built
    again or Weiss built for armhf where the catalog says it cannot run.
    """
    offered = sorted(
        name
        for name, engine in ENGINES.items()
        if engine.has_prebuilt and arch_unsupported_reason(engine, arch) is None
    )

    assert sorted(_ci_built_engines(arch)) == offered


def test_a_local_run_can_narrow_the_engines_but_not_add_one():
    """ONLY_ENGINES keeps the arch's engines it names and drops the rest.

    Regression: the filter builds an engine the arch does not (Weiss on
    armhf), or one the release does not offer (Berserk), or ignores the
    filter and starts every build.
    """
    assert _ci_built_engines("armhf", only="claudia weiss berserk koivisto") == [
        "koivisto",
        "claudia",
    ]


@pytest.mark.parametrize("engine", ENGINES_WITH_UNLICENSED_NETWORKS)
def test_an_engine_whose_network_has_no_license_is_not_offered_prebuilt(engine):
    """Berserk and Reckless always build on the board.

    Regression: the catalog marks one has_prebuilt again, and the release
    conveys a network nobody has licensed.
    """
    assert ENGINES[engine].has_prebuilt is False


def test_a_license_header_is_copied_out_of_a_source_file(layout, upstream):
    """copy_license_header writes a file's leading comment as a notice.

    Why this test exists: Claudia states its BSD terms only in its source
    headers, and those terms ask binaries to reproduce the notice. How a
    regression manifests: the notice is missing, or carries code after the
    comment, or the engine fails to package.
    """
    recipe = _engine_recipe(upstream).replace(
        f"\tcopy_licenses {ENGINE}", f'\tcopy_license_header {ENGINE} "{upstream}" src/main.c\n\t: '
    )

    result = _run(layout, recipe)

    assert _outcome(result) == f"SUCCEEDED={ENGINE} FAILED=", result.stderr
    notice = (layout["archive"] / f"licenses/{ENGINE}/main.c-notice.txt").read_text()
    assert notice == (
        "/* Copyright (c) 2014, Someone.\n * Redistributions in binary form must reproduce\n"
        " * the above copyright notice.\n */\n"
    )
