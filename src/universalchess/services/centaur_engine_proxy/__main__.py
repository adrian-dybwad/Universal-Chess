# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Run the Centaur engine proxy as ``python -m universalchess.services.centaur_engine_proxy``.

The installed ``engines/stockfish_pi`` launcher invokes this with the UC venv
python so Centaur's engine path routes through the proxy.
"""

import sys

from universalchess.services.centaur_engine_proxy.proxy import main

if __name__ == "__main__":
    sys.exit(main())
