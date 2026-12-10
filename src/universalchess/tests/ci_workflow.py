# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Read the test workflow, for tests that state what CI runs and where.

The board test job is the one matrix job in ``test.yml``. Each matrix entry pairs
a Debian release with the Python it ships, so the job's container and its
interpreter come from the same place a board's do.
"""

from pathlib import Path

import yaml

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"


def workflow_jobs() -> dict:
    """Return the jobs in ``test.yml``, keyed by job id."""
    return yaml.safe_load(TEST_WORKFLOW.read_text())["jobs"]


def board_test_job() -> dict:
    """Return the job that runs the whole suite across a Debian release matrix."""
    matrix_jobs = [job for job in workflow_jobs().values() if "strategy" in job]
    assert len(matrix_jobs) == 1, "expected exactly one matrix test job in test.yml"
    return matrix_jobs[0]


def board_matrix_entries() -> list[dict]:
    """Return the board job's matrix entries, one per Debian release."""
    return board_test_job()["strategy"]["matrix"]["include"]


def step_scripts(job: dict) -> list[str]:
    """Return the ``run`` script of each of the job's steps that has one."""
    return [step["run"] for step in job["steps"] if "run" in step]
