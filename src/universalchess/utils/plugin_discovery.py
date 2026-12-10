# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Plugin discovery shared by the coach and agent registries.

A plugin kind is a base class whose concrete subclasses come from two sources:
every public module of a built-in package, and every public ``*.py`` file in a
user directory. Each subclass is instantiated once and registered under its
``id``; a user plugin sharing an id with a built-in replaces it, because user
files load second.

Security note: loading a user file executes it with the application's
privileges -- the same trust level as installing an engine binary. Only the
device owner can place files in the user directory.

Discovery is the boundary around plugin code: a module that fails to import or
a class whose constructor raises can raise anything, so it is skipped and logged
with its traceback -- the only place a user plugin's author can learn which file
and line failed -- and the remaining plugins still register. A class with a
blank id raised nothing; it is skipped with a warning.
"""

import importlib
import importlib.util
import logging
import pkgutil
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

__all__ = ["PluginKind", "discover_plugins"]


@dataclass(frozen=True)
class PluginKind[PluginT]:
    """What distinguishes one kind of plugin from another.

    Attributes:
        base: The plugin base class; only its subclasses register.
        excluded: Framework classes that subclass ``base`` but are not plugins
            (``base`` itself, abstract transports); never instantiated.
        builtin_package: The package whose public modules hold the built-ins.
        user_module_prefix: Prefix for the module names user files load under,
            so two kinds' files with the same stem stay distinct modules.
        label: Log prefix naming the kind, e.g. ``"[Coaches]"``.

    """

    base: type[PluginT]
    excluded: tuple[type, ...]
    builtin_package: ModuleType
    user_module_prefix: str
    label: str


def discover_plugins[PluginT](
    kind: PluginKind[PluginT], *, user_dir: str | None, log: logging.Logger
) -> dict[str, PluginT]:
    """Discover, instantiate and index the plugins of one kind by id.

    Args:
        kind: The plugin kind to discover.
        user_dir: The directory of user plugin files, or None to load built-ins
            only. A path that is not a directory loads no user plugins.
        log: Logger for skipped plugins; failures are logged with their traceback.

    Returns:
        A fresh dict mapping plugin id to its instance.

    """
    registry: dict[str, PluginT] = {}
    for module in _builtin_modules(kind, log):
        _register_classes_in(module, registry, kind, log)
    if user_dir is not None:
        for module in _user_modules(kind, user_dir, log):
            _register_classes_in(module, registry, kind, log)
    return registry


def _builtin_modules(kind: PluginKind, log: logging.Logger) -> list[ModuleType]:
    """Import every public module of the kind's package, skipping (logged) any that fail."""
    package = kind.builtin_package
    modules = []
    for module_info in pkgutil.iter_modules(package.__path__):
        name = module_info.name
        if name.startswith("_"):
            continue
        try:
            modules.append(importlib.import_module(f"{package.__name__}.{name}"))
        except Exception:
            # Plugin boundary: a broken built-in must not remove the other plugins.
            log.exception("%s Failed to import built-in '%s'", kind.label, name)
    return modules


def _user_modules(kind: PluginKind, user_dir: str, log: logging.Logger) -> list[ModuleType]:
    """Load every public ``*.py`` in ``user_dir`` in name order, skipping (logged) failures."""
    directory = Path(user_dir)
    if not user_dir or not directory.is_dir():
        return []
    modules = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"{kind.user_module_prefix}{path.stem}", path
            )
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)  # executes user code by design
        except Exception:
            # Plugin boundary: a user file runs arbitrary code and may raise anything.
            log.exception("%s Failed to load user plugin '%s'", kind.label, path.name)
            continue
        modules.append(module)
    return modules


def _register_classes_in[PluginT](
    module: ModuleType, registry: dict[str, PluginT], kind: PluginKind, log: logging.Logger
) -> None:
    """Instantiate each plugin class ``module`` defines or exposes and index it by id.

    A blank id cannot be selected or persisted, so such a class is skipped rather
    than registered under an empty key.
    """
    for value in vars(module).values():
        if not (isinstance(value, type) and issubclass(value, kind.base)):
            continue
        if value in kind.excluded:
            continue
        try:
            plugin = value()
        except Exception:
            # Plugin boundary: a plugin constructor is plugin code and may raise anything.
            log.exception("%s Failed to instantiate %s", kind.label, value.__name__)
            continue
        plugin_id = getattr(plugin, "id", "")
        if not plugin_id:
            log.warning("%s Skipping %s: missing id", kind.label, value.__name__)
            continue
        registry[plugin_id] = plugin
