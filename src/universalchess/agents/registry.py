# Agents Registry
#
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Discovery for AI agents.

Discovers agents from two sources and merges them into one registry keyed by
agent id:

- Built-in agents shipped in :mod:`universalchess.agents.builtin` (every module is
  scanned, so a new built-in is just a new module).
- User agents: any ``*.py`` in the user agents folder (``USER_AGENTS_DIR``, under
  the config directory). A user module with the same id as a built-in overrides
  it.

Security note: user discovery imports and executes user-provided Python with the
application's privileges -- the same trust level as installing an engine binary.
Only the device owner can place files in the folder. A user module that fails to
import is skipped and logged with its traceback (see
:mod:`universalchess.utils.plugin_discovery`) so one bad file never disables the
AI features.
"""

import os

from universalchess.agents.base import Agent
from universalchess.utils.holders import Lazy
from universalchess.utils.plugin_discovery import PluginKind, discover_plugins


def _log():
    """Lazy logger import so this module is safe to import anywhere."""
    from universalchess.board.logging import log

    return log


def user_agents_dir() -> str:
    """Return the directory users drop custom agent modules into.

    Lives next to ``centaur.ini`` (the config directory) so it sits with other
    user configuration and is writable by the device owner.
    """
    from universalchess.board.settings import Settings

    return os.path.join(os.path.dirname(Settings.configfile), "agents")


def discover_agents(*, user_dir: str | None = None, include_user: bool = True) -> dict[str, Agent]:
    """Build the agent registry (built-in + user), keyed by id.

    The framework base classes (``Agent`` and the OpenAI-compatible transport
    base) are excluded so only real, instantiable agents register.

    Args:
        user_dir: Override the user agents directory (for tests). Defaults to
            :func:`user_agents_dir`.
        include_user: When False, only built-in agents are loaded.

    Returns:
        A fresh dict mapping agent id to an Agent instance. User agents override
        built-ins sharing an id.

    """
    from universalchess.agents import builtin
    from universalchess.agents.openai_compatible import OpenAICompatibleAgent

    kind = PluginKind(
        base=Agent,
        excluded=(Agent, OpenAICompatibleAgent),
        builtin_package=builtin,
        user_module_prefix="universalchess.agents._user_",
        label="[Agents]",
    )
    if include_user and user_dir is None:
        user_dir = user_agents_dir()
    return discover_plugins(kind, user_dir=user_dir if include_user else None, log=_log())


_cache: Lazy[dict[str, Agent]] = Lazy(discover_agents)


def get_registry() -> dict[str, Agent]:
    """Return the cached registry, discovering it on first use."""
    return _cache.get()


def refresh() -> None:
    """Drop the cached registry so the next access re-discovers (tests/new files)."""
    _cache.clear()


def list_agents() -> list[dict[str, object]]:
    """Return agent display/config info, sorted by name, for the settings UIs."""
    agents = get_registry().values()
    ordered = sorted(agents, key=lambda a: a.name)
    return [a.get_info() for a in ordered]


def agent_ids() -> list[str]:
    """Return every registered agent id, sorted, for building storage keys."""
    return sorted(get_registry().keys())


def get_agent(agent_id: str) -> Agent | None:
    """Return the agent with ``agent_id``, or None if unknown/disabled."""
    if not agent_id:
        return None
    return get_registry().get(agent_id)


__all__ = [
    "agent_ids",
    "discover_agents",
    "get_agent",
    "get_registry",
    "list_agents",
    "refresh",
    "user_agents_dir",
]
