"""Deferred imports for game manager.

This module loads slow dependencies (the SQLAlchemy database models, and SciPy
when it is installed) in a background thread to reduce startup latency on
constrained devices.

The public contract is via the `_get_*` accessors that block until the background
imports have completed (or timed out). Each returns None when its import failed:
callers then run games unsaved, or use correction guidance's fallback.
"""

import threading

from universalchess.board.logging import log

WAIT_TIMEOUT_SECONDS = 30.0


class DeferredImports:
    """Slow imports, loaded once by ``load`` and read after ``wait``.

    The database is loaded first because saving games depends on it; SciPy is
    optional and no package installs it, so a missing SciPy is the normal case.
    """

    def __init__(self) -> None:
        """Start with nothing loaded; every attribute stays None until ``load`` sets it."""
        self._ready = threading.Event()
        self.models = None
        self.linear_sum_assignment = None
        self.sessionmaker = None
        self.func = None
        self.select = None
        self.create_engine = None

    def load(self) -> None:
        """Import everything, then release waiters, even when an import raised.

        A database failure is logged with its traceback and leaves the database
        attributes None. A missing SciPy is logged at info. Any other SciPy
        failure is a broken install and raises.
        """
        try:
            self._load_database()
            self._load_scipy()
        finally:
            self._ready.set()

    def wait(self, timeout: float = WAIT_TIMEOUT_SECONDS) -> bool:
        """Block until ``load`` has finished; False when ``timeout`` seconds pass first."""
        if self._ready.is_set():
            return True
        log.debug("[GameManager] Waiting for deferred imports...")
        return self._ready.wait(timeout=timeout)

    def _load_database(self) -> None:
        try:
            from sqlalchemy import create_engine, func, select
            from sqlalchemy.orm import sessionmaker

            from universalchess.db import models
        except Exception:
            # Boundary: the import also opens and migrates the database file, so a
            # missing, locked or read-only database raises here, and games then
            # run unsaved instead of the board failing to start.
            log.exception("[GameManager] Database imports failed; games will not be saved")
            return
        self.models = models
        self.create_engine = create_engine
        self.func = func
        self.select = select
        self.sessionmaker = sessionmaker
        log.debug("[GameManager] Database imports loaded")

    def _load_scipy(self) -> None:
        try:
            from scipy.optimize import linear_sum_assignment
        except ImportError as e:
            log.info(
                "[GameManager] SciPy not installed; correction guidance uses its fallback: %s", e
            )
            return
        self.linear_sum_assignment = linear_sum_assignment
        log.debug("[GameManager] SciPy loaded")


_imports = DeferredImports()
_import_thread = threading.Thread(target=_imports.load, daemon=True)
_import_thread.start()


def _get_models():
    """Get the models module, waiting for import if needed."""
    _imports.wait()
    return _imports.models


def _get_linear_sum_assignment():
    """Get the linear_sum_assignment function, waiting for import if needed."""
    _imports.wait()
    return _imports.linear_sum_assignment


def _get_sessionmaker():
    """Get SQLAlchemy sessionmaker, waiting for import if needed."""
    _imports.wait()
    return _imports.sessionmaker


def _get_sqlalchemy_func():
    """Get SQLAlchemy func, waiting for import if needed."""
    _imports.wait()
    return _imports.func


def _get_sqlalchemy_select():
    """Get SQLAlchemy select, waiting for import if needed."""
    _imports.wait()
    return _imports.select


def _get_create_engine():
    """Get SQLAlchemy create_engine, waiting for import if needed."""
    _imports.wait()
    return _imports.create_engine


__all__ = [
    "DeferredImports",
    "_get_create_engine",
    "_get_linear_sum_assignment",
    "_get_models",
    "_get_sessionmaker",
    "_get_sqlalchemy_func",
    "_get_sqlalchemy_select",
]
