# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the game manager's background import loader handles failing imports.

The loader brings in the database models and SQLAlchemy, which saving games
needs, and SciPy, which correction guidance uses when present. A failing import
is simulated with a meta-path finder that raises for one module name, so the
real import system runs and only the named module fails.
"""

import logging
import sys

import pytest
from sqlalchemy.exc import OperationalError

from universalchess.db import models
from universalchess.managers.game.deferred_imports import DeferredImports
from universalchess.tests.log_records import records_carrying

MODELS_MODULE = "universalchess.db.models"
# The top-level package, so the finder is consulted whether or not SciPy is
# installed: without it, importing scipy.optimize stops at "scipy".
SCIPY_MODULE = "scipy"


class _RaisingFinder:
    """Meta-path finder that raises ``error`` when ``module_name`` is imported."""

    def __init__(self, module_name: str, error: BaseException):
        self._module_name = module_name
        self._error = error

    def find_spec(self, fullname, _path=None, _target=None):
        if fullname == self._module_name:
            raise self._error


def _make_import_raise(monkeypatch, module_name: str, error: BaseException) -> None:
    """Make importing ``module_name``, or a module under it, raise ``error`` in this test."""
    parent_name, _, child_name = module_name.rpartition(".")
    for loaded_name in [
        name for name in sys.modules if name == module_name or name.startswith(f"{module_name}.")
    ]:
        monkeypatch.delitem(sys.modules, loaded_name)
    if parent_name in sys.modules:
        monkeypatch.delattr(sys.modules[parent_name], child_name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [_RaisingFinder(module_name, error), *sys.meta_path])


def _make_scipy_missing(monkeypatch) -> None:
    _make_import_raise(monkeypatch, SCIPY_MODULE, ModuleNotFoundError("No module named 'scipy'"))


def test_a_missing_scipy_leaves_the_fallback_and_still_loads_the_database(monkeypatch, caplog):
    """No SciPy is the shipped state: an info line, no traceback, and saving still loads.

    Why: no package or requirements file installs SciPy, so every board takes
    this path at every start; a warning there reports the normal install as a
    fault. How the regression manifests: a record at WARNING or above, a
    traceback, or no models because the database load was skipped.
    """
    _make_scipy_missing(monkeypatch)
    imports = DeferredImports()

    with caplog.at_level(logging.DEBUG):
        imports.load()

    assert imports.wait(timeout=0) is True
    assert imports.linear_sum_assignment is None
    assert imports.models is models
    assert imports.create_engine is not None
    assert imports.sessionmaker is not None
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert [r for r in caplog.records if r.exc_info] == []
    assert any("scipy" in r.getMessage().lower() for r in caplog.records)


def test_a_database_that_fails_to_load_is_logged_with_its_traceback(monkeypatch, caplog):
    """The models module creates its tables at import; a failure there is logged in full.

    Why: games then run unsaved (``create_game_db_context_if_enabled`` turns
    saving off when the imports are missing), and the traceback is the only
    record of why. How the regression manifests: no record carries the error,
    so the log says the database failed without the cause; or the error
    escapes ``load`` and the loader thread dies.
    """
    _make_scipy_missing(monkeypatch)
    failure = OperationalError(
        "CREATE TABLE game", {}, Exception("attempt to write a readonly database")
    )
    _make_import_raise(monkeypatch, MODELS_MODULE, failure)
    imports = DeferredImports()

    imports.load()

    assert imports.wait(timeout=0) is True
    assert imports.models is None
    assert imports.create_engine is None
    assert imports.sessionmaker is None
    assert len(records_carrying(caplog, failure)) == 1


def test_a_scipy_defect_raises_after_the_database_loads(monkeypatch):
    """A SciPy that is present but broken is a defect: it raises, without costing saving.

    Why: only a missing SciPy is expected; anything else its import raises
    (a NumPy binary mismatch, for one) is a broken install that must show its
    traceback. The database loads first, so saving survives it, and waiters
    are released. How the regression manifests: the error is swallowed, or
    ``wait`` never returns True, or the models are missing.
    """
    defect = ValueError("numpy.dtype size changed, may indicate binary incompatibility")
    _make_import_raise(monkeypatch, SCIPY_MODULE, defect)
    imports = DeferredImports()

    with pytest.raises(ValueError, match="binary incompatibility") as raised:
        imports.load()

    assert raised.value is defect
    assert imports.wait(timeout=0) is True
    assert imports.models is models
    assert imports.linear_sum_assignment is None
