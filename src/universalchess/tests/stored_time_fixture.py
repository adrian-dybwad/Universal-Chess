# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fixed timestamps in the shape the database stores them.

Game and move timestamps are naive datetimes holding UTC (written by
``universalchess.utils.timeutils.utcnow_naive``). Tests that seed rows or
serialize stored values need fixed values in that same shape.
"""

import datetime


def naive_utc(*fields: int) -> datetime.datetime:
    """Return the UTC wall time ``(year, month, day, ...)`` as a stored row holds it.

    The value is built as a UTC instant and then has its zone removed, so the
    naive result is UTC by construction rather than by assumption.
    """
    return datetime.datetime(*fields, tzinfo=datetime.UTC).replace(tzinfo=None)
