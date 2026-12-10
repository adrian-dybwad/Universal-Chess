# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How CI publishes prebuilt engine binaries, and that it publishes them only that way.

Why these tests exist
---------------------
A prebuilt engine is a copy of someone's licensed work, conveyed by this
project. The Build Engines workflow once ran on every published release and
uploaded archives that carried no license text and no source, which is why it
was parked and boards built every engine themselves. It now publishes each
run to a release of its own, with every engine's source tarball as an asset
beside the archives (GPLv3 6(d): the source offered from the same place, for
as long as the binaries are), and the archives carry each engine's license
files (scripts/engines/engine-packaging.sh, tested in test_engine_packaging).

Nothing functional fails if the workflow drifts from that shape, so only these
tests notice: a release that replaces an earlier one's binaries while its
SOURCE.txt still points at the earlier tag, a release with no sources, a run
triggered without anyone asking, or a build not pinned to the boards' CPU.
lc0 in the .deb (``build.sh --with-lc0``) still carries none of this and stays
unpublished.
"""

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
ENGINE_WORKFLOW = WORKFLOWS_DIR / "build-engines.yml"
PARKED_WORKFLOW = REPO_ROOT / "scripts" / "engines" / "build-engines.yml"
ENGINE_BUILD_SCRIPT = "ci-build-engines.sh"
# The oldest CPU of the boards each archive is for: a Pi 3 / Zero 2 W for
# arm64, a Pi 2 v1.1 for armhf. -march=native builds must not exceed them.
BOARD_CPUS = {"arm64": "cortex-a53", "armhf": "cortex-a7"}

# What a workflow names when it builds or conveys engine binaries.
ENGINE_PUBLISHING_MARKERS = (
    ENGINE_BUILD_SCRIPT,
    "engines-arm64.tar.gz",
    "engines-armhf.tar.gz",
    "engines-${{",
)
# What builds lc0 into the .deb, which ships no lc0 license or source.
LC0_PACKAGE_MARKERS = ("--with-lc0", "build-lc0.sh")


def _workflow_files():
    return sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))


def _engine_workflow() -> dict:
    return yaml.safe_load(ENGINE_WORKFLOW.read_text())


def _steps(job: dict) -> list[dict]:
    return job["steps"]


def _run_text(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in _steps(job))


def test_the_workflows_directory_is_found():
    """The scans below read real workflows, not an empty directory.

    How the regression manifests: the repository root is computed wrongly, the
    glob finds nothing, and the scans pass while checking nothing.
    """
    assert ENGINE_WORKFLOW in _workflow_files()


@pytest.mark.parametrize("marker", ENGINE_PUBLISHING_MARKERS)
def test_only_the_engine_workflow_builds_or_publishes_engine_binaries(marker):
    """No other workflow builds, packages or uploads a chess-engine binary.

    How the regression manifests: another workflow names ``marker``, so it
    conveys engine binaries without the packaging that carries their
    licenses and source.
    """
    naming = {path.name for path in _workflow_files() if marker in path.read_text()}
    assert naming <= {ENGINE_WORKFLOW.name}


@pytest.mark.parametrize("marker", LC0_PACKAGE_MARKERS)
def test_no_workflow_puts_lc0_into_the_package(marker):
    """The .deb is never built with lc0 in it.

    How the regression manifests: a workflow names ``marker``, and a package
    ships lc0 with neither its license nor its source.
    """
    assert [path.name for path in _workflow_files() if marker in path.read_text()] == []


def test_the_parked_copy_is_gone():
    """One engine workflow exists, the one that runs.

    Regression: the parked copy comes back and the two drift apart.
    """
    assert not PARKED_WORKFLOW.exists()


def _triggers(workflow: dict) -> dict:
    # PyYAML reads the bare ``on`` key as the boolean True.
    return workflow.get("on", workflow.get(True))


def test_the_engine_workflow_runs_with_each_version_tag_and_by_hand():
    """Engines are built for every app release, from the tagged commit, and on dispatch.

    Why this test exists: every run takes hours under QEMU and publishes a
    release of binaries, so it runs once per release (the tags release.yml
    publishes from) and never per push, pull request or schedule, which
    would publish one per commit or fail on a fork's pull request without
    the right to create a release. How the regression manifests: the tag
    pattern drifts from release.yml's, so a release gets no engines, or a
    push, pull_request or schedule trigger is added.
    """
    triggers = _triggers(_engine_workflow())
    release_triggers = _triggers(yaml.safe_load((WORKFLOWS_DIR / "release.yml").read_text()))

    assert triggers == {"push": {"tags": ["v*"]}, "workflow_dispatch": None}
    assert triggers["push"] == release_triggers["push"]


def test_every_run_publishes_to_a_release_of_its_own():
    """The release tag names the run, and the sources' address uses that same tag.

    Why this test exists: each archive's SOURCE.txt names its source by the
    release's download address. A fixed tag whose assets a later run replaced
    would leave the earlier binaries' source address pointing at other
    sources. ``gh release create`` fails on an existing tag, so a run cannot
    overwrite one. How the regression manifests: the tag has no run number,
    the source address is built from another tag, or the release is edited
    in place.
    """
    workflow = _engine_workflow()
    tag = workflow["env"]["RELEASE_TAG"]
    publish = _run_text(workflow["jobs"]["publish"])

    assert "${{ github.run_number }}" in tag
    assert workflow["env"]["SOURCE_URL_BASE"] == (
        f"https://github.com/${{{{ github.repository }}}}/releases/download/{tag}"
    )
    assert re.search(r'gh release create "\$RELEASE_TAG"', publish)
    assert "gh release upload" not in publish
    assert "--clobber" not in publish


def test_the_release_and_the_artifacts_carry_the_sources_beside_the_binaries():
    """Each place the archives are offered also offers every source tarball.

    Why this test exists: GPLv3 6(d) asks the source to be offered from the
    same place as the binaries, and a public repository's artifacts are a
    place they are offered too. How the regression manifests: the release
    is created without the source tarballs, the build artifacts leave them
    out, or the artifacts are kept longer than needed to publish.
    """
    workflow = _engine_workflow()
    publish = _run_text(workflow["jobs"]["publish"])
    upload = next(
        step
        for step in _steps(workflow["jobs"]["build"])
        if step.get("uses", "").startswith("actions/upload-artifact")
    )

    assert "engines-*.tar.gz" in publish
    assert "*-source.tar.gz" in publish
    assert "engine-binaries/sources/" in upload["with"]["path"]
    assert "engine-binaries/engines-${{ matrix.arch }}.tar.gz" in upload["with"]["path"]
    assert int(upload["with"]["retention-days"]) <= 3


def test_the_release_publishes_a_signed_manifest_of_every_asset():
    """Every asset is listed in SHA256SUMS.txt, signed, and both are published.

    Why this test exists: boards run the archive's binaries, and install it
    only when the release's signed manifest vouches for it. The secret is
    given to the signing step alone, and the source tarballs are moved
    beside the archives so the manifest lists them by the names they are
    published under. How a regression manifests: the manifest or its
    signature is not published, an asset is missing from it, or another
    step can read the key.
    """
    publish = _engine_workflow()["jobs"]["publish"]
    steps = _steps(publish)
    secret_steps = [
        step["name"] for step in steps if "RELEASE_SIGNING_KEY" in str(step.get("env", {}))
    ]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout"))
    run = _run_text(publish)

    assert secret_steps == ["Sign the checksums of every asset"]
    assert checkout["with"]["persist-credentials"] is False
    assert "mv sources/*-source.tar.gz ." in run
    assert 'scripts/sign-release-checksums.sh" engines-*.tar.gz *-source.tar.gz' in run
    assert "engines-*.tar.gz *-source.tar.gz SHA256SUMS.txt SHA256SUMS.txt.asc" in run


def test_each_arch_is_built_for_the_oldest_board_cpu_it_serves():
    """The container's QEMU emulates the board CPU, and the build is given its source address.

    Why this test exists: makefiles build with -march=native, which under
    QEMU's default CPU takes instructions a Pi lacks; the binary then dies
    with SIGILL on the board. How the regression manifests: an arch is
    missing, its CPU differs, or the docker run does not pass QEMU_CPU or
    SOURCE_URL_BASE into the container.
    """
    build = _engine_workflow()["jobs"]["build"]
    matrix = build["strategy"]["matrix"]["include"]
    run = _run_text(build)

    assert {entry["arch"]: entry["qemu_cpu"] for entry in matrix} == BOARD_CPUS
    assert "-e QEMU_CPU=${{ matrix.qemu_cpu }}" in run
    assert "-e SOURCE_URL_BASE" in run
    assert f"scripts/engines/{ENGINE_BUILD_SCRIPT} ${{{{ matrix.arch }}}}" in run
