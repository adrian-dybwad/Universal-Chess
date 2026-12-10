# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Run an optional step while the web app starts, without letting it stop the app.

The web app does a few things while it is imported that the API does not depend
on, such as reconciling the USB gadget mode or starting the legacy-CA probe
listener. A failure in one must not stop the app from serving, but an expected
failure and a defect must stay distinguishable in the log.
"""

import logging
from collections.abc import Callable


def run_start_up_step[T](
    step: Callable[[], T],
    *,
    failure_message: str,
    logger: logging.Logger,
    expected: tuple[type[BaseException], ...] = (),
) -> T | None:
    """Run ``step`` and return its value, or None if it raised.

    An exception in ``expected`` is one warning, ``failure_message: <cause>``.
    Anything else is a defect and is logged as an error with its traceback.
    """
    try:
        return step()
    except expected as exc:
        logger.warning("%s: %s", failure_message, exc)
    except Exception:
        # Boundary: an optional step at start; the web app must still serve.
        logger.exception(failure_message)
    return None
