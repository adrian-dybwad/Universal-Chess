# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Load the Centaur serial dev proxy script without pyserial or a real UART.

The proxy lives in tools/dev-tools, outside the package, so tests load it from
its path. Its sudo commands are recorded on ``module.recorded_commands``.
"""

import importlib.util
import sys
import types
from pathlib import Path

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
PROXY = REPO_ROOT / "tools" / "dev-tools" / "proxies" / "centaur.py"


def load_proxy(monkeypatch) -> types.ModuleType:
    """Return the proxy module with pyserial stubbed and ``run_command`` recording."""
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    spec = importlib.util.spec_from_file_location("centaur_dev_proxy", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    commands = []
    monkeypatch.setattr(module, "run_command", lambda cmd, **_kwargs: commands.append(cmd))
    module.recorded_commands = commands
    return module
