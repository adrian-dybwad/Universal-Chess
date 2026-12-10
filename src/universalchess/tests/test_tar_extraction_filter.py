# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Every tar extraction in the package passes ``filter="data"``.

Why this test exists: the board extracts archives it did not create -- prebuilt
engine downloads, uploaded custom engines, Centaur image captures. The stdlib
``data`` filter is what refuses a member that escapes the destination through a
``..`` segment, an absolute path or a link, and strips setuid bits. Python 3.14
applies it by default, but trixie's 3.13 defaults to ``fully_trusted``, so a call
that omits it passes every test on a 3.14 development machine and extracts
unfiltered on every board.

How a regression manifests: the assertion lists each ``extract`` or
``extractall`` call, by file and line, that does not pass ``filter="data"``.
"""

import ast
from pathlib import Path

import universalchess

PACKAGE_ROOT = Path(universalchess.__file__).resolve().parent
EXTRACTION_METHODS = {"extract", "extractall"}
REQUIRED_FILTER = "data"


def _package_sources() -> list:
    return [path for path in sorted(PACKAGE_ROOT.rglob("*.py")) if "tests" not in path.parts]


def _passes_the_data_filter(call: ast.Call) -> bool:
    return any(
        keyword.arg == "filter"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == REQUIRED_FILTER
        for keyword in call.keywords
    )


def _extraction_calls() -> list:
    """Return ``(location, call)`` for each ``.extract``/``.extractall`` call."""
    return [
        (f"{path.relative_to(PACKAGE_ROOT)}:{node.lineno}", node)
        for path in _package_sources()
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in EXTRACTION_METHODS
    ]


def test_every_tar_extraction_passes_the_data_filter():
    """No extraction in the package relies on the interpreter's default filter.

    Why and how a regression manifests: see the module docstring -- the
    assertion names each call that omits ``filter="data"``.
    """
    calls = _extraction_calls()

    assert calls, "no extraction calls found; the scan no longer sees the package"
    unfiltered = [location for location, call in calls if not _passes_the_data_filter(call)]
    assert not unfiltered, f'extractions without filter="data": {unfiltered}'
