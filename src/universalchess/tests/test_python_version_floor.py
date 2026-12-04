"""The oldest supported Python is declared once per tool, and every declaration agrees.

The board's floor is the interpreter of the oldest Debian release the package
installs on: Bookworm, Python 3.11. Five files state it in five syntaxes -- the
package's ``Depends`` (what apt enforces on a board), ruff's target version (which
rewrites and checks the code for that interpreter), the CI matrix and the tox
envlist (which run the tests on it), and the wheel lock's resolution interpreter
(which decides which distributions the board can install offline). Before this
was pinned, Bullseye's Python 3.9 was the floor in ruff and CI while the wheel lock
already resolved for 3.11, and the 3.9 CI job stopped running without anyone
noticing; code that needed 3.10 reached main twice.

The SD-card setup tool is the exception: it runs on the user's computer, and the
``python3`` macOS ships is 3.9, so it keeps a 3.9 target and a CI job on 3.9.
"""

import re
import tomllib
from pathlib import Path

import yaml

import universalchess

PACKAGE_ROOT = Path(universalchess.__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent
CONTROL = REPO_ROOT / "packaging" / "deb-root" / "DEBIAN" / "control"
PYPROJECT = REPO_ROOT / "pyproject.toml"
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
TOX_INI = REPO_ROOT / "tox.ini"
LOCK_GENERATOR = REPO_ROOT / "scripts" / "update-wheels-lock.py"

CARD_SETUP_GLOB = "tools/sd-card-setup/**"
CARD_SETUP_TESTS = "tools/sd-card-setup/tests"
MACOS_SYSTEM_PYTHON = (3, 9)


def _parse_version(text: str) -> tuple:
    """``"3.11"`` -> ``(3, 11)``."""
    major, minor = text.split(".")
    return int(major), int(minor)


def _ruff_version(target: str) -> tuple:
    """``"py311"`` -> ``(3, 11)``."""
    match = re.fullmatch(r"py3(\d+)", target)
    assert match, f"unrecognised ruff target {target!r}"
    return 3, int(match.group(1))


def _board_floor() -> tuple:
    """The ``python3 (>= X.Y)`` constraint in the package's ``Depends``."""
    depends = re.search(r"^Depends:(.*?)(?=^\S|\Z)", CONTROL.read_text(), re.M | re.S)
    assert depends, f"no Depends field in {CONTROL}"
    constraints = re.findall(r"(?:^|,)\s*python3\s*\(>=\s*(\d+\.\d+)\)", depends.group(1))
    assert len(constraints) == 1, (
        "Depends must constrain python3 exactly once, as `python3 (>= X.Y)`, so apt "
        f"refuses a board whose interpreter is older; found {constraints}"
    )
    return _parse_version(constraints[0])


def _ruff_config() -> dict:
    return tomllib.loads(PYPROJECT.read_text())["tool"]["ruff"]


def _test_jobs() -> dict:
    return yaml.safe_load(TEST_WORKFLOW.read_text())["jobs"]


def _matrix_versions(job: dict) -> list:
    return [_parse_version(v) for v in job["strategy"]["matrix"]["python-version"]]


def _board_test_job() -> dict:
    """The job that runs the whole suite across a version matrix."""
    matrix_jobs = [job for job in _test_jobs().values() if "strategy" in job]
    assert len(matrix_jobs) == 1, "expected exactly one matrix test job in test.yml"
    return matrix_jobs[0]


def _tox_versions() -> list:
    envlist = re.search(r"^envlist\s*=\s*(.+)$", TOX_INI.read_text(), re.M)
    assert envlist, f"no envlist in {TOX_INI}"
    return [_ruff_version(env.strip()) for env in envlist.group(1).split(",")]


def _lock_resolution_python() -> tuple:
    match = re.search(r"^RESOLUTION_PYTHON = \((\d+), (\d+)\)$", LOCK_GENERATOR.read_text(), re.M)
    assert match, f"no RESOLUTION_PYTHON in {LOCK_GENERATOR}"
    return int(match.group(1)), int(match.group(2))


def test_every_board_floor_declaration_matches_the_package_depends():
    """Ruff, CI, tox and the wheel lock all name the interpreter apt requires.

    Why this test exists: each file is edited on its own, and a floor that differs
    between them is either code checked for an interpreter no board runs, or a
    board interpreter nothing tests. The second is how 3.10-only code reached main
    twice while ruff targeted 3.9: the 3.9 CI job had stopped running.

    How a regression manifests: the assertion names the declaration that moved,
    with its value beside the package's floor.
    """
    floor = _board_floor()

    declared = {
        "pyproject.toml [tool.ruff] target-version": _ruff_version(
            _ruff_config()["target-version"]
        ),
        "test.yml lowest matrix version": min(_matrix_versions(_board_test_job())),
        "tox.ini lowest envlist entry": min(_tox_versions()),
        "update-wheels-lock.py RESOLUTION_PYTHON": _lock_resolution_python(),
    }

    assert {name: floor for name in declared} == declared


def test_the_card_setup_tool_is_checked_and_tested_on_the_macos_system_python():
    """The card-setup tool keeps a 3.9 ruff target and a CI job on Python 3.9.

    Why this test exists: ``enable_usb_gadget.py`` is downloaded and run with the
    user's own ``python3``, which on macOS is 3.9. Raising the board floor must not
    raise the tool's, and the board matrix no longer includes 3.9, so the tool
    needs its own job there.

    How a regression manifests: the ruff override is missing or names a newer
    version, so ruff rewrites the tool with syntax 3.9 rejects; or no job runs the
    tool's tests in a ``python:3.9`` image, so such a change passes CI and the
    downloaded tool fails on the user's Mac with a SyntaxError or TypeError.
    """
    overrides = _ruff_config().get("per-file-target-version", {})
    assert CARD_SETUP_GLOB in overrides, f"no per-file-target-version for {CARD_SETUP_GLOB}"
    assert _ruff_version(overrides[CARD_SETUP_GLOB]) == MACOS_SYSTEM_PYTHON

    image = "python:{}.{}-slim".format(*MACOS_SYSTEM_PYTHON)
    card_setup_jobs = [
        job
        for job in _test_jobs().values()
        if job.get("container") == image
        and any(CARD_SETUP_TESTS in step.get("run", "") for step in job["steps"])
    ]
    assert len(card_setup_jobs) == 1, f"expected one job running {CARD_SETUP_TESTS} in {image}"
