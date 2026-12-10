# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The splash screen shown while the board starts, and progress notes for it.

Startup progress is reported from two places that cannot hold a reference to
each other: :mod:`universalchess.app.bootstrap` creates the splash before the
application module exists, and that module then reports its own slow imports
while it is still being imported. A module-level handle is what both can reach.

Every note is a no-op when no splash is registered, which is the case in tests
and in any process that never brings up a panel, so progress reporting never
becomes a reason a module cannot be imported.
"""

from universalchess.epaper import SplashScreen
from universalchess.i18n import t
from universalchess.utils.holders import Cell

_splash: Cell[SplashScreen | None] = Cell(None)


def set_splash(splash: SplashScreen | None) -> None:
    """Register the splash that startup progress is reported to."""
    _splash.set(splash)


def current() -> SplashScreen | None:
    """Return the startup splash, or None when the panel never came up."""
    return _splash.get()


def note(key: str) -> None:
    """Show a translated startup step on the splash, if there is one."""
    splash = _splash.get()
    if splash is not None:
        splash.set_message(t(key))
