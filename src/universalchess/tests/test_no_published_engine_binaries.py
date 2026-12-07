"""Tests that CI builds and publishes no chess-engine binaries.

Why these tests exist
---------------------
The Build Engines workflow was set to run on every published release and
upload ``engines-<arch>.tar.gz`` to the ``engines-latest`` release, and a manual
run would leave the same archives downloadable as workflow artifacts. Conveying those
binaries obliges the project to ship each engine's license text and notices,
and for the GPL and AGPL engines the corresponding source of the exact build,
none of which the archives carried. It is the obligation the bundled Stockfish
WASM was removed for (see test_no_bundled_engine.py).

The workflow is kept, unrun, at ``scripts/engines/build-engines.yml`` with the
work that publishing requires listed at its top, so it can be finished later.
Boards build every engine from source, as they always have.

How a regression manifests
--------------------------
Nothing functional fails when the workflow is moved back or a new one builds
engines, so only this test notices: a workflow under ``.github/workflows``
names the engine build script, an engine archive, or the lc0 package build.
"""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
PARKED_WORKFLOW = REPO_ROOT / "scripts" / "engines" / "build-engines.yml"
ENGINE_BUILD_SCRIPT = "ci-build-engines.sh"

# What a workflow names when it builds or conveys engine binaries.
ENGINE_PUBLISHING_MARKERS = (
    ENGINE_BUILD_SCRIPT,
    "engines-arm64.tar.gz",
    "engines-armhf.tar.gz",
    "engines-latest",
    "--with-lc0",
    "build-lc0.sh",
)


def _workflow_files():
    return sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))


def test_the_workflows_directory_is_found():
    """The scan below reads real workflows, not an empty directory.

    How the regression manifests: the repository root is computed wrongly, the
    glob finds nothing, and the next test passes while checking nothing.
    """
    assert _workflow_files()


@pytest.mark.parametrize("marker", ENGINE_PUBLISHING_MARKERS)
def test_no_workflow_builds_or_publishes_engine_binaries(marker):
    """No CI workflow builds, packages or uploads a chess-engine binary.

    How the regression manifests: the listed workflows name ``marker``, so a
    release or a manual run conveys engine binaries without their licenses
    and source.
    """
    naming = [path.name for path in _workflow_files() if marker in path.read_text()]
    assert naming == []


def test_the_engine_build_workflow_is_kept_for_later():
    """The parked workflow keeps the engine build, and says why it is parked.

    How the regression manifests: the file is gone, or no longer runs the
    engine build script, or lost the list of what publishing requires.
    """
    text = PARKED_WORKFLOW.read_text()
    assert ENGINE_BUILD_SCRIPT in text
    assert "TODO" in text
