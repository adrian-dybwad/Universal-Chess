# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Log-record queries shared by the failure-handling tests."""


def records_carrying(caplog, error: BaseException) -> list:
    """Records logged with ``error`` as their exception, i.e. with its traceback."""
    return [r for r in caplog.records if r.exc_info and r.exc_info[1] is error]
