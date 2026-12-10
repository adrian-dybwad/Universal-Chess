# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Settings persistence utilities.

Generic helpers for loading and saving settings to/from centaur.ini.
Does not contain any knowledge of specific setting names or structures.
"""

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from universalchess.board.settings import SettingsWriteError

log = logging.getLogger(__name__)


def _get_settings_module():
    """Lazy import of Settings to avoid circular imports."""
    from universalchess.board.settings import Settings

    return Settings


def load_str(section: str, key: str, default: str = "") -> str:
    """Load a string setting from centaur.ini.

    Args:
        section: Section name in config file
        key: Setting key
        default: Default value if not present

    Returns:
        String value of the setting

    """
    Settings = _get_settings_module()
    return Settings.read(section, key, default)


def load_bool(section: str, key: str, default: bool = True) -> bool:
    """Load a boolean setting from centaur.ini.

    Args:
        section: Section name in config file
        key: Setting key
        default: Default value if not present

    Returns:
        Boolean value of the setting

    """
    Settings = _get_settings_module()
    value = Settings.read(section, key, "true" if default else "false")
    if value.lower() in ("false", "0", ""):
        return False
    return True


def load_int(section: str, key: str, default: int = 0) -> int:
    """Load an integer setting from centaur.ini.

    Args:
        section: Section name in config file
        key: Setting key
        default: Default value if not present

    Returns:
        Integer value of the setting

    """
    Settings = _get_settings_module()
    value = Settings.read(section, key, str(default))
    try:
        return int(value)
    except ValueError:
        return default


def _raw_default(default: Any) -> str:
    """Render a typed default as the raw string the config layer falls back to.

    bool is tested before int because ``isinstance(True, int)`` is True in
    Python; reversing the order would render False as "0" and, on the way back,
    coerce it through int() instead of the boolean word list.
    """
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, int):
        return str(default)
    return str(default) if default is not None else ""


def _coerce(raw: str, default: Any) -> Any:
    """Coerce a raw config string to the type of its default.

    Mirrors load_bool/load_int/load_str so a section read resolves values
    identically to reading each key on its own.
    """
    if isinstance(default, bool):
        return raw.lower() not in ("false", "0", "")
    if isinstance(default, int):
        try:
            return int(raw)
        except ValueError:
            return default
    return raw


def has_setting(section: str, key: str) -> bool:
    """Whether the key is written in the section at all.

    Distinct from reading it and testing for empty: a key that is present and
    empty is a stored choice ("Default account"), while an absent key means the
    setting has never been written and a migration may still supply it.
    """
    Settings = _get_settings_module()
    return Settings.get_config().has_option(section, key)


def load_section(section: str, defaults: dict[str, Any]) -> dict[str, Any]:
    """Load all settings from a section using defaults for type inference and missing values.

    Type inference is based on the default value type:
    - bool default -> load_bool
    - int default -> load_int
    - str default -> load_str

    Reads the section in a single parse rather than one parse per key. The
    per-key form made loading the app's settings cost hundreds of parses of the
    same small file, which dominated startup on the slowest supported board.

    Args:
        section: Section name in config file
        defaults: Dict of key -> default_value pairs

    Returns:
        Dict with loaded values (same keys as defaults)

    """
    Settings = _get_settings_module()
    raw = Settings.read_section(
        section, {key: _raw_default(default) for key, default in defaults.items()}
    )
    return {key: _coerce(raw[key], default) for key, default in defaults.items()}


def save_setting(section: str, key: str, value: Any, *, broadcast: bool = True) -> None:
    """Save a single setting to centaur.ini.

    Args:
        section: Section name in config file
        key: Setting key
        value: Setting value (string, bool, or int)
        broadcast: If True, broadcast settings_changed event to web clients

    Raises:
        SettingsWriteError: centaur.ini could not be written.

    """
    save_settings(section, {key: value}, broadcast=broadcast)


def save_settings(section: str, values: Mapping[str, Any], *, broadcast: bool = True) -> None:
    """Save several settings of one section to centaur.ini in one write.

    Web clients are told only about a saved change, and a broadcast nobody
    receives does not make the save fail.

    Args:
        section: Section name in config file
        values: Setting key -> value (string, bool, or int)
        broadcast: If True, broadcast settings_changed event to web clients

    Raises:
        SettingsWriteError: centaur.ini could not be written.

    """
    Settings = _get_settings_module()
    Settings.write_values(
        section,
        {
            key: (("true" if value else "false") if isinstance(value, bool) else str(value))
            for key, value in values.items()
        },
    )

    if broadcast:
        from universalchess.services.game_broadcast import broadcast_settings_changed

        broadcast_settings_changed()


def clear_section(section: str) -> None:
    """Clear all settings in a section.

    Args:
        section: Section name in config file

    Raises:
        SettingsWriteError: centaur.ini could not be written.

    """
    Settings = _get_settings_module()
    config = Settings.get_config()
    if not config.has_section(section):
        return
    for key in list(config.options(section)):
        config.remove_option(section, key)
    Settings.write_config(config)


def _parse_remembered_rows(saved: str) -> dict[str, str]:
    """Read the saved cursor rows; empty when none are saved or they are damaged.

    All or nothing: keeping the readable entries of a damaged value could open
    a menu on a row the cursor never stood on there, while an empty memory only
    opens each menu on its starting row.
    """
    if not saved:
        return {}
    try:
        rows = json.loads(saved)
    except ValueError:
        rows = None
    if not isinstance(rows, dict) or not all(
        isinstance(menu_id, str) and isinstance(key, str) for menu_id, key in rows.items()
    ):
        log.warning(
            "[MenuContext] Saved menu rows are damaged; every menu opens on its starting row"
        )
        return {}
    return rows


@dataclass
class MenuContext:
    """Tracks which menus are open, and the row the cursor is on in each menu.

    The path names the menus from the root to the deepest one open, so a
    restart or a resumed game can reopen them level by level. The cursor row
    of every menu is kept separately, by menu id, and is the only record of
    where a menu's cursor stands: a menu opens on it whether it is entered
    fresh, re-entered after a game, or reopened along the path.

    The row is kept by key, never by index, because rows come and go (Lichess,
    paired devices, installed engines, the custom time-control rows). An index
    named whichever row took the old one's place. It was also kept per depth
    of the path, so a level that wrote at the wrong depth overwrote another
    menu's cursor, and a level popped on the way out lost its own.

    Storage format in centaur.ini:
        path: "Settings/connectivity/bluetooth" (slash-separated menu names)
        rows: '{"main": "Settings", "connectivity": "Bluetooth"}' (JSON)

    Attributes:
        path_stack: Menu names from the root to the deepest open menu.
        remembered_rows: The key of the row the cursor was last on in each
            menu, by menu id.
        _nav_depth: Current navigation depth (how deep we've navigated during runtime)
        _log: Optional logger for debug output
        _section: Section name for persistence

    """

    path_stack: list[str] = field(default_factory=list)
    remembered_rows: dict[str, str] = field(default_factory=dict)
    _nav_depth: int = field(default=0, repr=False)
    _log: Any | None = field(default=None, repr=False)
    _section: str = field(default="MenuState", repr=False)
    _frozen: bool = field(default=False, repr=False)

    def freeze(self) -> None:
        """Stop persisting further navigation changes for the process lifetime.

        Called once at the start of shutdown/cleanup. On SIGTERM the process
        exits via ``sys.exit`` from the signal handler, which raises SystemExit
        and unwinds the blocked menu stack -- running every ``leave_menu`` in a
        ``finally``. Those pops would rewrite the persisted path shallower and
        shallower (Settings/connectivity/bluetooth -> Settings), destroying the
        exact position the next launch must restore to. Freezing makes ``save``
        a no-op so the deepest position -- already on disk from when the user
        entered it -- survives the teardown. In-memory mutation still proceeds
        (harmless in a dying process); only persistence is suppressed.
        """
        self._frozen = True

    def push(self, menu_name: str) -> None:
        """Push a new menu level onto the navigation stack."""
        self.path_stack.append(menu_name)
        self.save()

    def pop(self) -> str | None:
        """Pop the current menu level; return its name, or None when at the root."""
        if not self.path_stack:
            return None
        menu_name = self.path_stack.pop()
        self.save()
        return menu_name

    def remember_row(self, menu_id: str, key: str) -> None:
        """Record ``key`` as the row the cursor is on in ``menu_id``.

        Called on every cursor move, so an unchanged row is not written again.
        """
        if self.remembered_rows.get(menu_id) == key:
            return
        self.remembered_rows[menu_id] = key
        self.save()

    def remembered_row(self, menu_id: str) -> str | None:
        """Return the key of the row the cursor was last on in ``menu_id``, or None."""
        return self.remembered_rows.get(menu_id)

    def current_menu(self) -> str | None:
        """Get the name of the current menu.

        Returns:
            Current menu name, or None if at root

        """
        return self.path_stack[-1] if self.path_stack else None

    def depth(self) -> int:
        """Get the current navigation depth.

        Returns:
            Number of menus in the stack (0 = at main menu)

        """
        return len(self.path_stack)

    def path_str(self) -> str:
        """Get the path as a slash-separated string.

        Returns:
            Path string like "Settings/Players/Player1"

        """
        return "/".join(self.path_stack)

    def clear(self) -> None:
        """Clear the navigation path (return to main menu); every cursor row is kept."""
        self.path_stack.clear()
        self._nav_depth = 0
        self.save()

    def save(self) -> None:
        """Persist the current state to centaur.ini.

        Suppressed after :meth:`freeze` so the shutdown teardown unwind cannot
        overwrite the deep restore path already on disk (see ``freeze``).

        A refused write is logged and the navigation carries on: this runs on
        every menu step from the main loop, and losing the position costs only
        where the next launch opens.

        Broadcast is suppressed: no web page shows the menu position, and a
        settings_changed on every menu step made each open page refetch all
        its settings whenever the board's cursor moved.
        """
        if self._frozen:
            return
        path = self.path_str()

        try:
            save_settings(
                self._section,
                {"path": path, "rows": json.dumps(self.remembered_rows, sort_keys=True)},
                broadcast=False,
            )
        except SettingsWriteError as exc:
            log.warning("[MenuContext] Menu position not saved: %s", exc)
            return
        if self._log:
            self._log.debug("[MenuContext] Saved: path=%s", path)

    @classmethod
    def load(cls, section: str = "MenuState", log=None) -> "MenuContext":
        """Load menu state from centaur.ini.

        Args:
            section: Section name for menu state persistence
            log: Optional logger for debug output

        Returns:
            MenuContext with the saved path and cursor rows

        """
        path = load_str(section, "path", "")
        ctx = cls(
            path_stack=path.split("/") if path else [],
            remembered_rows=_parse_remembered_rows(load_str(section, "rows", "")),
            _log=log,
            _section=section,
        )

        if log:
            if path:
                log.info(f"[MenuContext] Loaded: path={path}")
            else:
                log.debug("[MenuContext] No saved menu state")

        return ctx

    def get_restore_path(self) -> list[str]:
        """Return the open menus' names from the root to the deepest, for a later restore."""
        return list(self.path_stack)

    def restore_from_path(self, path: list[str]) -> None:
        """Reset navigation to a previously captured path of menu names.

        Rewinds the runtime navigation depth to the root so a subsequent
        re-entry (e.g. _handle_settings calling enter_menu) restores level by
        level. Used to re-enter a submenu after a game is suspended back to the
        full menu, mirroring startup restoration. Each level opens on its
        remembered cursor row.
        """
        self.path_stack = list(path)
        self._nav_depth = 0
        self.save()

    def truncate_below_current(self) -> None:
        """Drop any saved path deeper than the current navigation depth.

        Called when a restore descent stops at the current level because the
        next saved container is unreachable (e.g. a dynamic item -- a paired
        device or scanned network -- that no longer exists). The lingering
        deeper tokens no longer reflect a reachable position, so they must not
        persist or hijack a subsequent navigation. A no-op when nothing is saved
        below the current depth.
        """
        if self._nav_depth < len(self.path_stack):
            self.path_stack = self.path_stack[: self._nav_depth]
            self.save()

    def next_restore_token(self) -> str | None:
        """Peek the saved menu token the current depth would descend into next.

        Returns ``path_stack[_nav_depth]`` -- the child container recorded one
        level below the current position -- or ``None`` when the saved chain is
        exhausted (the deepest recorded level has been entered) or has been
        truncated by a divergent (fresh) navigation.

        The engine uses this during restore to auto-dispatch the row that leads
        into the next saved container, replaying the full navigation path level
        by level. It only peeks; ``enter_menu`` is what consumes a level.
        """
        if self._nav_depth < len(self.path_stack):
            return self.path_stack[self._nav_depth]
        return None

    def enter_menu(self, menu_name: str) -> None:
        """Enter a submenu, handling both fresh navigation and restoration.

        Uses _nav_depth to track current position in the navigation hierarchy.
        If the saved path at _nav_depth names ``menu_name``, this is a restore
        and the level is consumed. Otherwise the saved path is cut here and
        ``menu_name`` starts a fresh navigation. Which row the menu opens on is
        not decided here: it is the menu's remembered cursor row either way.
        """
        current_depth = self._nav_depth
        self._nav_depth += 1

        if current_depth < len(self.path_stack) and self.path_stack[current_depth] == menu_name:
            if self._log:
                self._log.debug(
                    f"[MenuContext] Restoring to {menu_name} (depth now {self._nav_depth})"
                )
            return

        self.path_stack = [*self.path_stack[:current_depth], menu_name]
        self.save()
        if self._log:
            self._log.debug(f"[MenuContext] Fresh nav to {menu_name} (depth now {self._nav_depth})")

    def leave_menu(self) -> None:
        """Leave the current submenu.

        Decrements navigation depth. If we were in fresh navigation mode
        (nav_depth at end of path), also pops the path.
        """
        if self._nav_depth <= 0:
            return

        self._nav_depth -= 1

        # If we're leaving a menu that was at the end of the path, pop it
        if self._nav_depth >= len(self.path_stack) - 1 and self.path_stack:
            self.pop()

        if self._log:
            self._log.debug(f"[MenuContext] Left menu, depth now {self._nav_depth}")
