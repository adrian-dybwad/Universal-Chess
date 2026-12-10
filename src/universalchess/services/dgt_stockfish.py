# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Original DGT Stockfish: the engine the Original Centaur software shipped with.

The DGT SD image carries a 2018 Stockfish build at ``engines/stockfish``, which
the import copies to ``CENTAUR_HOME``. Universal Chess offers it as a catalog
engine by linking to that file, so it exists only once Original Centaur has
been imported and is never copied or removed by the engine manager.

Kept free of heavy imports: the Centaur engine proxy reads the name at every
Centaur engine start.
"""

import os

from universalchess.paths import CENTAUR_HOME

DGT_STOCKFISH_ENGINE_NAME = "dgt-stockfish"
DGT_STOCKFISH_BINARY = os.path.join(CENTAUR_HOME, "engines", "stockfish")
