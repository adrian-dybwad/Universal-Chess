# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Configuration for the Centaur engine proxy.

The proxy reads which UC engine to drive and the UCI options to apply from the
``[centaur_engine]`` settings section (managed from the Original Centaur card).
This keeps engine choice and options out of the engine binary and lets Centaur
use any installed UC engine.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field

# Settings section and keys the Original Centaur card writes and the proxy reads.
CONFIG_SECTION = "centaur_engine"
ENGINE_KEY = "engine"
OPTIONS_KEY = "options"
# The strength level (engine .uci profile section name, e.g. "1500 ELO",
# "Default") the card selected. The card writes it so the picker can re-select it
# on load; the proxy ignores it (it reads the already-resolved OPTIONS_KEY). It is
# the same value a player's `elo` stores, so strength is chosen identically here
# and on the board.
LEVEL_KEY = "level"
DEFAULT_LEVEL = "Default"
DEFAULT_ENGINE = "stockfish"


@dataclass(frozen=True)
class ProxyConfig:
    """Resolved proxy configuration.

    ``engine_name`` is an installed UC engine executable name (resolved to a path
    at launch via paths.get_engine_path). ``options`` maps UCI option name ->
    value to apply via setoption (e.g. {"UCI_Elo": 1500, "Threads": 1}).
    """

    engine_name: str = DEFAULT_ENGINE
    options: dict[str, object] = field(default_factory=dict)


def load_proxy_config(read_setting_fn: Callable[[str, str, str], str]) -> ProxyConfig:
    """Build a ProxyConfig from the settings store.

    ``read_setting_fn(section, key, default)`` matches Settings.read. The options
    value is stored as a JSON object string; a malformed/empty value yields no
    options (the engine then runs at its own defaults, still under the memory
    floor) rather than failing the launch.
    """
    engine = (
        str(read_setting_fn(CONFIG_SECTION, ENGINE_KEY, DEFAULT_ENGINE)).strip() or DEFAULT_ENGINE
    )
    raw_options = read_setting_fn(CONFIG_SECTION, OPTIONS_KEY, "{}")
    try:
        parsed = json.loads(raw_options)
        options = parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        options = {}
    return ProxyConfig(engine_name=engine, options=options)


def resolve_engine_command(config: ProxyConfig) -> list[str] | None:
    """Resolve the configured UC engine executable to run.

    The whole point of the hook is that Centaur plays a UC engine, and UC always
    ships Stockfish, so the configured engine is expected to resolve. There is
    deliberately no fallback to the SD's original ``stockfish_pi``: keeping a
    second engine just for a case that should not happen means carrying a stale
    binary and a code path that is exercised only when something is already
    misconfigured. If the configured engine cannot be resolved, return None so
    the caller fails loudly with the engine name -- a clear, actionable error is
    better than silently playing a different (old) engine.

    The board's launch check calls this too, before tearing Universal Chess
    down, so the board and the proxy cannot disagree about whether the engine
    exists.
    """
    from universalchess.paths import get_engine_path

    engine_path = get_engine_path(config.engine_name)
    if engine_path:
        return [engine_path]
    return None
