# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Database URI resolution for DGTCentaurMods.

Provides the database connection URI, checking config for overrides
and falling back to the default SQLite database.
"""

import os

from universalchess.paths import DB_DIR, DEFAULT_DB_FILE

# Read on every call, so it must be set before ``db.models`` is first imported:
# that import builds the process-wide engine from the URI it sees then.
DATABASE_URI_ENV = "UC_DATABASE_URI"


def _normalize_sqlite_uri(db_path: str) -> str:
    """Return a SQLAlchemy sqlite URI for the provided absolute path."""
    return f"sqlite:///{db_path}"


def get_database_uri() -> str:
    """Resolve the database URI from the environment, the config, or the default.

    Precedence:
    1) the ``UC_DATABASE_URI`` environment variable, if set and not empty
       (a SQLAlchemy URI; the test run sets it to an in-memory SQLite)
    2) centaur.ini [DATABASE].database_uri if set (accept any SQLAlchemy URI)
    3) sqlite database at /opt/universalchess/db/centaur.db

    ``Settings.read`` recovers from a missing, unreadable or corrupt config
    itself, so anything it raises is a defect and propagates. Falling back to
    the default here would send a board configured for another database to
    the default SQLite file without a word.

    Returns:
        SQLAlchemy-compatible database URI string

    """
    from_environment = os.environ.get(DATABASE_URI_ENV, "").strip()
    if from_environment:
        return from_environment
    from universalchess.board.settings import Settings

    configured = Settings.read("DATABASE", "database_uri", "").strip()

    if configured:
        if "://" in configured:
            return configured
        path = configured
        if not os.path.isabs(path):
            path = os.path.join(DB_DIR, path)
        return _normalize_sqlite_uri(path)

    return _normalize_sqlite_uri(DEFAULT_DB_FILE)
