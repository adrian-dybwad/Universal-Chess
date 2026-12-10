# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for tools/dev-tools/verify_endgames.py, which checks positions.ini endgames.

The tool asks the Lichess tablebase for each curated endgame's result. It runs
offline here: the network call is replaced at ``urllib.request.urlopen``.
"""

import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest

TOOL_PATH = Path(__file__).resolve().parents[3] / "tools" / "dev-tools" / "verify_endgames.py"
KQ_VS_K = "4k3/8/8/8/8/8/8/3QK3 w - - 0 1"
CURATED_ONE = {"queen_endgames": {"kq_vs_k": (KQ_VS_K, "win")}}
UNREACHABLE = urllib.error.URLError("tablebase unreachable")


@pytest.fixture
def tool(monkeypatch):
    """Load the tool with one curated position and no retry pause."""
    spec = importlib.util.spec_from_file_location("verify_endgames_under_test", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "CURATED", CURATED_ONE)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _answer(monkeypatch, module, outcome):
    """Make every tablebase request raise ``outcome``, or answer it as JSON."""

    def urlopen(_request, timeout):
        assert timeout > 0
        if isinstance(outcome, BaseException):
            raise outcome
        return io.BytesIO(json.dumps(outcome).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)


def _run(module):
    with pytest.raises(SystemExit) as exit_info:
        module.main()
    return exit_info.value.code


def test_an_unreachable_tablebase_is_not_reported_as_verified(tool, monkeypatch, capsys):
    """A position the tablebase could not answer for counts as unverified and fails the run.

    Why: a tablebase error was a WARN that still counted toward "verified", so a
    run with no network printed "1/1 verified; 0 failure(s)" and exited 0. How
    the regression manifests: exit code 0, or the summary claims 1/1 verified.
    """
    _answer(monkeypatch, tool, UNREACHABLE)

    code = _run(tool)

    out = capsys.readouterr().out
    assert code == 1
    assert "0/1 verified; 0 failure(s); 1 unverified" in out


def test_a_matching_tablebase_answer_verifies_the_position(tool, monkeypatch, capsys):
    """A tablebase category equal to the expected one verifies the position.

    Why: guards the success path that the unverified count must not disturb. How
    the regression manifests: a non-zero exit or a summary other than 1/1.
    """
    _answer(monkeypatch, tool, {"category": "win", "dtm": 9})

    code = _run(tool)

    assert code == 0
    assert "1/1 verified; 0 failure(s); 0 unverified" in capsys.readouterr().out


def test_an_error_that_is_not_network_or_json_propagates(tool, monkeypatch):
    """A programming error in the lookup raises instead of becoming a tablebase error.

    Why: ``except Exception`` turned any error into a retried "tablebase error".
    How the regression manifests: the TypeError is swallowed and main exits.
    """
    _answer(monkeypatch, tool, TypeError("bad request object"))

    with pytest.raises(TypeError, match="bad request object"):
        tool.main()
