# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``sync_centaur.__all__`` names only attributes the module defines.

Why this test exists: ``__all__`` listed ``DGT_BUS_SEND_CHANGES`` and
``DGT_SEND_BATTERY_INFO``, which the module never defines -- it generates only
the ``_RESP`` / ``_DATA`` constants from ``COMMANDS`` and exposes command names
through the ``command`` namespace. ``from universalchess.board.sync_centaur
import *`` therefore raised ``AttributeError`` for anyone who used it.

How a regression manifests: the star import raises, or the missing list names
an exported symbol that does not exist.
"""

from universalchess.board import sync_centaur


def test_every_exported_name_is_defined():
    """A star import fails on exactly the names this lists.

    Regression: ``missing`` lists the exported names the module lacks.
    """
    missing = [name for name in sync_centaur.__all__ if not hasattr(sync_centaur, name)]

    assert missing == []
