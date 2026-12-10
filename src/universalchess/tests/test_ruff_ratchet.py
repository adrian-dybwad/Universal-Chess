# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for ``scripts/ruff_ratchet.py``, the gate that keeps the ruff backlog from growing.

The full ruleset is report-only, so new code could add findings to the backlog
unnoticed. The ratchet records each file's finding count per rule in a baseline
and fails when a count rises. When a count falls, the baseline is lowered with
it, so the slack cannot be spent later. These tests run the script on scratch
files against a scratch baseline, with the real ruff and the repository's
ruff configuration, which also applies to files outside the repository.
"""

import json
import os
import shutil
import subprocess  # nosec B404 - runs this repo's own ruff_ratchet.py with a fixed argv
import sys
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
RATCHET = REPO_ROOT / "scripts" / "ruff_ratchet.py"
VENV_RUFF = REPO_ROOT / ".venv" / "bin" / "ruff"
RUFF = str(VENV_RUFF) if VENV_RUFF.is_file() else shutil.which("ruff")

# A module that is clean apart from the findings every scratch file shares
# (no package, no docstring), and the same module with one unused import added.
CLEAN_SOURCE = "VALUE = 1\n"
UNUSED_IMPORT_SOURCE = "import os\n\nVALUE = 1\n"
UNUSED_IMPORT = "F401"

pytestmark = pytest.mark.skipif(RUFF is None, reason="ruff is not installed in this environment")


def _ratchet(*args, baseline):
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter, this repo's script
        [sys.executable, str(RATCHET), "--ruff", RUFF, "--baseline", str(baseline), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _key(path):
    """The baseline key for ``path``: relative to the directory the gate runs in."""
    return os.path.relpath(path, REPO_ROOT)


def _write(path, source):
    path.write_text(source)
    return path


@pytest.fixture
def baseline(tmp_path):
    return tmp_path / "ruff-baseline.json"


def _recorded(baseline, path):
    return json.loads(baseline.read_text()).get(_key(path), {})


def _accept(baseline, *paths):
    result = _ratchet("--update", *map(str, paths), baseline=baseline)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_file_at_its_baseline_passes_and_the_baseline_is_left_alone(tmp_path, baseline):
    """A file whose findings equal its recorded counts passes untouched.

    Why: this is every commit to a legacy file that adds no finding. How the
    regression manifests: a non-zero exit, or a rewritten baseline.
    """
    target = _write(tmp_path / "module.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, target)
    before = baseline.read_text()

    result = _ratchet("--tighten", str(target), baseline=baseline)

    assert result.returncode == 0, result.stdout + result.stderr
    assert baseline.read_text() == before


@pytest.mark.parametrize("mode", ["--tighten", "--check"])
def test_a_new_finding_fails_and_names_its_file_rule_and_line(tmp_path, baseline, mode):
    """One finding above the baseline fails the gate in either mode.

    Why: this is the regression the ratchet exists for. Tightening must never
    absorb a rise. How the regression manifests: exit 0, the baseline gains
    the new count, or the output does not say where the finding is.
    """
    target = _write(tmp_path / "module.py", CLEAN_SOURCE)
    _accept(baseline, target)
    _write(target, UNUSED_IMPORT_SOURCE)

    result = _ratchet(mode, str(target), baseline=baseline)

    assert result.returncode == 1
    assert f"{_key(target)}: {UNUSED_IMPORT} 0 -> 1" in result.stdout
    assert f"{_key(target)}:1:8: {UNUSED_IMPORT}" in result.stdout
    assert UNUSED_IMPORT not in _recorded(baseline, target)


def test_a_fixed_finding_lowers_the_baseline_when_tightening(tmp_path, baseline):
    """Removing a finding rewrites that file's entry with the lower count.

    Why: a baseline left at the old count is slack a later commit could spend
    on a new finding of that rule without failing. How the regression
    manifests: the entry still records the fixed finding, or the exit is
    non-zero.
    """
    target = _write(tmp_path / "module.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, target)
    _write(target, CLEAN_SOURCE)

    result = _ratchet("--tighten", str(target), baseline=baseline)

    assert result.returncode == 0, result.stdout + result.stderr
    assert UNUSED_IMPORT not in _recorded(baseline, target)
    assert f"{_key(target)}: {UNUSED_IMPORT} 1 -> 0" in result.stdout


def test_a_fixed_finding_fails_check_mode_and_keeps_the_baseline(tmp_path, baseline):
    """In check mode (CI) a baseline above the counts is a failure, not a rewrite.

    Why: CI cannot commit the lowered baseline, and passing would leave the
    slack in the repository. How the regression manifests: exit 0, or the
    baseline file changes.
    """
    target = _write(tmp_path / "module.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, target)
    before = baseline.read_text()
    _write(target, CLEAN_SOURCE)

    result = _ratchet("--check", str(target), baseline=baseline)

    assert result.returncode == 1
    assert f"{_key(target)}: {UNUSED_IMPORT} 1 -> 0" in result.stdout
    assert baseline.read_text() == before


def test_update_accepts_a_rise(tmp_path, baseline):
    """``--update`` records the current counts, rises included.

    Why: a ruff upgrade, or a finding accepted on purpose, needs a way to move
    the baseline up; the change then shows in the commit's diff. How the
    regression manifests: the new count is not recorded.
    """
    target = _write(tmp_path / "module.py", CLEAN_SOURCE)
    _accept(baseline, target)
    _write(target, UNUSED_IMPORT_SOURCE)

    _accept(baseline, target)

    assert _recorded(baseline, target)[UNUSED_IMPORT] == 1


def test_files_outside_the_scope_keep_their_entries(tmp_path, baseline):
    """Tightening one file leaves every other file's entry as it was.

    Why: the gate runs on the files being committed, so it knows nothing about
    the rest of the tree and must not rewrite it. How the regression
    manifests: the other file's entry disappears or changes.
    """
    scanned = _write(tmp_path / "scanned.py", UNUSED_IMPORT_SOURCE)
    untouched = _write(tmp_path / "untouched.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, scanned, untouched)
    untouched_entry = _recorded(baseline, untouched)
    _write(scanned, CLEAN_SOURCE)

    result = _ratchet("--tighten", str(scanned), baseline=baseline)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _recorded(baseline, untouched) == untouched_entry


def test_a_deleted_file_under_a_scanned_directory_loses_its_entry(tmp_path, baseline):
    """Scanning a directory also judges baseline entries for files gone from it.

    Why: an entry left for a deleted file is slack for any new file created at
    that path. How the regression manifests: the deleted file's entry
    survives the tightening.
    """
    tree = tmp_path / "tree"
    tree.mkdir()
    gone = _write(tree / "gone.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, tree)
    gone.unlink()

    result = _ratchet("--tighten", str(tree), baseline=baseline)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _key(gone) not in json.loads(baseline.read_text())


def test_the_baseline_has_one_line_per_file(tmp_path, baseline):
    """Each file's counts sit on one line, sorted, so a diff shows which files moved.

    Why: the baseline changes in most commits that touch Python; one line per
    file keeps those diffs and merge conflicts to the files involved. How the
    regression manifests: rules split across lines, or files out of order.
    """
    second = _write(tmp_path / "b.py", UNUSED_IMPORT_SOURCE)
    first = _write(tmp_path / "a.py", UNUSED_IMPORT_SOURCE)
    _accept(baseline, second, first)

    lines = baseline.read_text().splitlines()

    assert lines[0] == "{"
    assert lines[-1] == "}"
    entries = lines[1:-1]
    keys = [line.strip().split(":", 1)[0].strip('"') for line in entries]
    assert keys == [_key(first), _key(second)]
    assert all(f'"{UNUSED_IMPORT}": 1' in line for line in entries)


def test_a_ruff_that_cannot_run_is_an_error_not_a_pass(tmp_path, baseline):
    """A missing ruff exits 2 and says so.

    Why: a gate that reads "no output" as "no findings" passes everything.
    How the regression manifests: exit 0, or a traceback instead of a message.
    """
    target = _write(tmp_path / "module.py", CLEAN_SOURCE)

    result = subprocess.run(  # noqa: S603 - fixed argv: this interpreter, this repo's script
        [
            sys.executable,
            str(RATCHET),
            "--ruff",
            str(tmp_path / "no-such-ruff"),
            "--baseline",
            str(baseline),
            "--check",
            str(target),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert f"could not run ruff ({tmp_path / 'no-such-ruff'})" in result.stderr
    assert "Traceback" not in result.stderr
