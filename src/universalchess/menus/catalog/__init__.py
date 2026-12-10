# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Shared menu catalog package.

Holds the JSON menu catalog and icon registry plus the loader/validator that
makes them available to both the e-paper board renderer and the web UI.
"""

from universalchess.menus.catalog.loader import (
    CatalogError,
    MenuCatalog,
    fill_option_runtime_placeholders,
    fill_runtime_placeholders,
    get_catalog,
    get_localized_catalog,
    load_catalog,
    localize_catalog,
    refresh_active_language,
)

__all__ = [
    "CatalogError",
    "MenuCatalog",
    "fill_option_runtime_placeholders",
    "fill_runtime_placeholders",
    "get_catalog",
    "get_localized_catalog",
    "load_catalog",
    "localize_catalog",
    "refresh_active_language",
]
