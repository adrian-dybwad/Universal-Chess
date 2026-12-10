# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How often each engine respected Hand+Brain's ``root_moves`` constraint.

Hand+Brain asks the engine for the best move among the chosen piece type's
moves by passing them as ``root_moves``; an engine that ignores the list makes
Hand+Brain fall back to analysing each move. Each attempt is counted per engine
in ``[engine_stats] root_moves_compat`` and the success rate is shown beside
the engine in the settings menu.
"""

import json

from universalchess.board.logging import log
from universalchess.board.settings import Settings, SettingsWriteError

_SECTION = "engine_stats"
_KEY = "root_moves_compat"


def _load() -> dict[str, dict[str, int]]:
    """Return engine name -> {"success": int, "total": int}, empty when unreadable."""
    try:
        return json.loads(Settings.read(_SECTION, _KEY, "{}"))
    except (json.JSONDecodeError, TypeError):
        return {}


def record(engine_name: str, *, success: bool) -> None:
    """Count one root_moves attempt for ``engine_name`` and log the running rate.

    A refused write is logged and the hint carries on: the statistics are
    diagnostics, recorded from the engine thread while a hint is computed.
    """
    stats = _load()
    counts = stats.setdefault(engine_name, {"success": 0, "total": 0})
    counts["total"] += 1
    if success:
        counts["success"] += 1
    try:
        Settings.write(_SECTION, _KEY, json.dumps(stats))
    except SettingsWriteError as exc:
        log.warning("[HandBrain] root_moves statistics not saved: %s", exc)

    log.info(
        "[HandBrain] root_moves stats for %s: %d/%d (%.0f%%)",
        engine_name,
        counts["success"],
        counts["total"],
        counts["success"] / counts["total"] * 100,
    )


def compatibility(engine_name: str) -> float | None:
    """Return the percentage (0-100) of attempts ``engine_name`` respected, or None if none."""
    counts = _load().get(engine_name)
    if not counts or counts["total"] == 0:
        return None
    return counts["success"] / counts["total"] * 100
