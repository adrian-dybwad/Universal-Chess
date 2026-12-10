# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for ``scripts/analyze.sh``, the runner both static-analysis gates call.

The runner decides what a gate checks. These tests pin down what the gates rely
on: which tools ``blocking`` expands to, that the formatting check fails on an
unformatted file and passes a formatted one, and that the correctness check
fails on each rule family it selects and passes clean code.
"""

import os
import shutil
import subprocess  # nosec B404 - runs this repo's own analyze.sh with a fixed argv
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
ANALYZE = REPO_ROOT / "scripts" / "analyze.sh"
BLOCKING_TOOLS = (
    "ruff-sec",
    "ruff-correctness",
    "bandit",
    "semgrep",
    "ruff-format",
    "ruff-ratchet",
)
RUFF_BASELINE = REPO_ROOT / "ruff-baseline.json"
# A module inside a package with no finding under the full ruleset, and the same
# module with one unused import. Neither path is in the baseline, so any finding
# in it is a rise. The full ruleset includes CPY001 since ruff 0.17, so both
# carry a notice.
SAMPLE_NOTICE = "# Copyright 2026 Sample Author\n"
NO_FINDINGS_SOURCE = f'{SAMPLE_NOTICE}"""Sample."""\n\nVALUE = 1\n'
ONE_FINDING_SOURCE = f'{SAMPLE_NOTICE}"""Sample."""\n\nimport os\n\nVALUE = 1\n'
UNFORMATTED_SOURCE = "x = ( 1,2 )\n"
FORMATTED_SOURCE = "x = (1, 2)\n"
# One sample per rule family the correctness gate selects, each formatted and
# free of every other family's findings so only the named rule can fail it.
CORRECTNESS_FINDINGS = {
    "F401-unused-import": "import os\n",
    "B006-mutable-default": "def f(x=[]):\n    return x\n",
    "PLE0101-return-in-init": "class A:\n    def __init__(self):\n        return 1\n",
    "PLW1510-run-without-check": 'import subprocess\n\nsubprocess.run(["true"])\n',
}


def _run(tools, analyze_files):
    env = {**os.environ, "ANALYZE_FILES": analyze_files}
    return subprocess.run(  # noqa: S603 - fixed argv: bash, this repo's runner, tool names
        ["bash", str(ANALYZE), *tools],  # noqa: S607
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _summary_lines(stdout):
    summary = stdout.split("Static-analysis summary:", 1)[1]
    return [line.strip() for line in summary.splitlines() if line.strip() and "=" not in line]


def test_blocking_group_runs_every_gated_tool_and_nothing_report_only():
    """``blocking`` expands to exactly the gated tools.

    Why this test exists: the pre-commit hook calls ``analyze.sh blocking`` so it
    cannot fall behind CI's default set. That only holds if the group really
    names every gated tool, including the formatting check, and leaves out the
    report-only full ruff run, which would print tens of thousands of findings
    on every commit.

    An empty ``ANALYZE_FILES`` means "changed-files mode with no Python files",
    so each tool records a pass without running; no linter needs to be installed.

    How a regression manifests: a tool is missing from the summary (the hook
    stops running it), ``ruff-all`` appears in it, or the runner exits 2 with
    "Unknown tool: blocking".
    """
    result = _run(["blocking"], analyze_files="")

    assert result.returncode == 0, result.stderr
    assert _summary_lines(result.stdout) == [f"PASS    {tool}" for tool in BLOCKING_TOOLS]


def _ruff_available():
    venv_ruff = REPO_ROOT / ".venv" / "bin" / "ruff"
    return venv_ruff.is_file() or shutil.which("ruff") is not None


@pytest.mark.skipif(not _ruff_available(), reason="ruff is not installed in this environment")
@pytest.mark.parametrize(
    ("source", "expected_rc", "expected_line"),
    [
        pytest.param(UNFORMATTED_SOURCE, 1, "FAIL    ruff-format (exit 1)", id="unformatted-fails"),
        pytest.param(FORMATTED_SOURCE, 0, "PASS    ruff-format", id="formatted-passes"),
    ],
)
def test_ruff_format_gate_judges_the_scanned_file(tmp_path, source, expected_rc, expected_line):
    """The formatting gate fails on an unformatted file and passes a formatted one.

    Why this test exists: the tree was formatted in one commit so that the gate
    could keep it that way. A gate that always passes (a missing ``--check``)
    would let formatting drift back in unnoticed, and one that always fails would
    block every commit.

    How a regression manifests: the unformatted case passes, or the formatted
    case fails, or the summary lacks a ``ruff-format`` line at all.
    """
    target = tmp_path / "sample.py"
    target.write_text(source)

    result = _run(["ruff-format"], analyze_files=str(target))

    assert result.returncode == expected_rc, result.stdout + result.stderr
    assert _summary_lines(result.stdout) == [expected_line]
    assert target.read_text() == source, "the gate must check, never rewrite"


@pytest.mark.skipif(not _ruff_available(), reason="ruff is not installed in this environment")
@pytest.mark.parametrize(
    ("source", "expected_rc", "expected_line"),
    [
        *(
            pytest.param(source, 1, "FAIL    ruff-correctness (exit 1)", id=finding)
            for finding, source in CORRECTNESS_FINDINGS.items()
        ),
        pytest.param(FORMATTED_SOURCE, 0, "PASS    ruff-correctness", id="clean-passes"),
    ],
)
def test_ruff_correctness_gate_judges_each_selected_rule_family(
    tmp_path, source, expected_rc, expected_line
):
    """The correctness gate fails on each rule family it selects and passes clean code.

    Why this test exists: the tree was cleared of pyflakes (F), bugbear (B),
    pylint errors (PLE) and implicit ``check=`` on ``subprocess.run`` (PLW1510)
    so that the gate could keep it clear. A family dropped from ``--select``
    would let that class of bug back in unnoticed, and a gate that rewrites the
    file (``--fix``) would change code behind the committer's back.

    How a regression manifests: the case for the dropped family passes instead
    of failing, the clean case fails, the summary lacks a ``ruff-correctness``
    line, or the file on disk differs from what was written.
    """
    target = tmp_path / "sample.py"
    target.write_text(source)

    result = _run(["ruff-correctness"], analyze_files=str(target))

    assert result.returncode == expected_rc, result.stdout + result.stderr
    assert _summary_lines(result.stdout) == [expected_line]
    assert target.read_text() == source, "the gate must check, never rewrite"


@pytest.mark.skipif(not _ruff_available(), reason="ruff is not installed in this environment")
@pytest.mark.parametrize(
    ("source", "expected_rc", "expected_line"),
    [
        pytest.param(
            ONE_FINDING_SOURCE, 1, "FAIL    ruff-ratchet (exit 1)", id="new-finding-fails"
        ),
        pytest.param(NO_FINDINGS_SOURCE, 0, "PASS    ruff-ratchet", id="no-finding-passes"),
    ],
)
def test_ruff_ratchet_gate_judges_the_scanned_file(tmp_path, source, expected_rc, expected_line):
    """The ratchet gate fails a file with a finding the baseline does not record.

    Why this test exists: the runner must hand the ratchet the scanned files and
    count its verdict as blocking; the ratchet's own rules are tested in
    test_ruff_ratchet.py. Neither case moves a recorded count down, so the
    repository's baseline must come out unchanged.

    How a regression manifests: the new finding passes (files not passed on, or
    the result not recorded as blocking), the clean file fails, or the
    repository's baseline file changes.
    """
    (tmp_path / "__init__.py").touch()
    target = tmp_path / "sample.py"
    target.write_text(source)
    baseline_before = RUFF_BASELINE.read_text()

    result = _run(["ruff-ratchet"], analyze_files=str(target))

    assert result.returncode == expected_rc, result.stdout + result.stderr
    assert _summary_lines(result.stdout) == [expected_line]
    assert RUFF_BASELINE.read_text() == baseline_before
