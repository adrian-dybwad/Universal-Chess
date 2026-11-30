"""Tests for ``scripts/analyze.sh``, the runner both static-analysis gates call.

The runner decides what a gate checks. These tests pin down the two things the
gates rely on: which tools ``blocking`` expands to, and that the formatting check
fails on an unformatted file and passes a formatted one.
"""

import os
import shutil
import subprocess  # nosec B404 - runs this repo's own analyze.sh with a fixed argv
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
ANALYZE = REPO_ROOT / "scripts" / "analyze.sh"
BLOCKING_TOOLS = ("ruff-sec", "bandit", "semgrep", "ruff-format")
UNFORMATTED_SOURCE = "x = ( 1,2 )\n"
FORMATTED_SOURCE = "x = (1, 2)\n"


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
