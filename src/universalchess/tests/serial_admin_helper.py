# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Load the ``uc-centaur-serial-admin`` root helper as a module for tests.

The helper is an extensionless script under ``scripts/``, so it cannot be
imported by name. Its whitelist is the boundary the serial tap must stay inside,
which tests on both sides of that boundary need to read.
"""

import importlib.machinery
import importlib.util
from pathlib import Path

HELPER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "uc-centaur-serial-admin"


def load_serial_admin_helper():
    """Execute the helper script as a fresh module; ``main`` is not run."""
    loader = importlib.machinery.SourceFileLoader("uc_centaur_serial_admin", str(HELPER_PATH))
    spec = importlib.util.spec_from_loader("uc_centaur_serial_admin", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module
