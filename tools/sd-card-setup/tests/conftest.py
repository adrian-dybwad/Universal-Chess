# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Make the tool's modules importable by the tests.

``tools/sd-card-setup`` is a script directory rather than an installed package,
so pytest's default import mode puts only this ``tests`` directory on the path.
Adding the parent here keeps the test module's own imports ordinary, so an
import sorter cannot reorder a path-setup statement below the import that
depends on it.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def on_macos(monkeypatch):
    """Run the host check as it runs on macOS, whatever the test host is.

    The host check picks its commands from ``sys.platform``. Tests whose fake
    host answers the macOS commands (``ifconfig``, ``netstat``) need that choice
    pinned: on Linux the check runs ``ip`` and ``ss`` instead, which the fake
    never answers, so the wait for the shared link runs to its full timeout.
    """
    monkeypatch.setattr(sys, "platform", "darwin")
