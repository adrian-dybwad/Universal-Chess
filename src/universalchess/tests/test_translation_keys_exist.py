# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Every literal key the board code translates is in the English bundle.

Why this test exists
--------------------
``t`` returns the key itself when no bundle holds it and only logs a warning, so
a key that was never added is drawn on the panel verbatim. The Updates menu's
download splash was moved onto ``t("update.downloading")`` without the key being
added, and every board showed ``update.downloading`` while downloading. The
bundle tests compare each locale with English, so a key missing from all of
them passed.

What it cannot see: a key built at runtime (an f-string or a variable).
"""

import ast
import json
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ENGLISH_BUNDLE = PACKAGE_ROOT / "i18n" / "locale" / "en.json"
I18N_MODULE = "universalchess.i18n"

# Position of the key among each translating function's arguments.
KEY_POSITION = {"t": 0, "translate": 1}

# Not Python board code: the web app's tree, and the tests, which build keys on
# purpose to exercise missing-key handling.
SKIPPED_PARTS = {"tests", "web-app", "node_modules"}

# Read from the Updates menu; its absence is the regression this test exists for.
KNOWN_KEY = "update.downloading"


def _source_modules() -> list[Path]:
    return [
        path
        for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        if SKIPPED_PARTS.isdisjoint(path.relative_to(PACKAGE_ROOT).parts)
    ]


def _translators_imported(tree: ast.Module) -> dict[str, int]:
    """Local names bound to the i18n translators, mapped to their key position."""
    return {
        alias.asname or alias.name: KEY_POSITION[alias.name]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == I18N_MODULE
        for alias in node.names
        if alias.name in KEY_POSITION
    }


def _literal_keys(tree: ast.Module) -> list[tuple[int, str]]:
    """``(line, key)`` for each translator call whose key is a string literal."""
    translators = _translators_imported(tree)
    keys = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        position = translators.get(node.func.id)
        if position is None or len(node.args) <= position:
            continue
        key = node.args[position]
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.append((node.lineno, key.value))
    return keys


def test_every_translated_literal_key_is_in_the_english_bundle():
    """A key no bundle holds is drawn on the board as the key itself.

    How a regression manifests: the list names each ``path:line`` whose key is
    missing from ``en.json``. If ``KNOWN_KEY`` is not among the keys found, the
    scan itself stopped seeing translator calls and the empty list proves nothing.
    """
    english = json.loads(ENGLISH_BUNDLE.read_text(encoding="utf-8"))
    found = {}
    for path in _source_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for line, key in _literal_keys(tree):
            found[f"{path.relative_to(PACKAGE_ROOT).as_posix()}:{line}"] = key

    assert KNOWN_KEY in found.values()
    missing = sorted(f"{where} {key!r}" for where, key in found.items() if key not in english)
    assert missing == []
