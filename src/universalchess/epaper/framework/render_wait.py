# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Waiting for a frame the e-paper scheduler has queued.

Kept apart from ``manager.py``, which imports the panel drivers, so menu and app
code can wait on a render without importing hardware modules.
"""

import logging
from concurrent.futures import Future

log = logging.getLogger(__name__)


def wait_for_render(promise: Future | None, timeout_seconds: float, description: str) -> bool:
    """Wait up to ``timeout_seconds`` for ``promise``; return whether it resolved.

    The scheduler resolves every render future with a status string ("full",
    "partial", "coalesced", "shutdown", ...) and never with an exception, so a
    timeout is the only way the wait fails. A late frame is routine on e-paper:
    the caller goes on and the frame lands when it does. Any other exception is
    a defect and propagates.

    Args:
        promise: The future a display call returned, or None when it queued
            nothing.
        timeout_seconds: How long to wait.
        description: What is rendering, for the timeout's debug log.

    """
    if promise is None:
        return False
    try:
        promise.result(timeout=timeout_seconds)
    except TimeoutError:
        log.debug("%s did not render within %ss; continuing", description, timeout_seconds)
        return False
    return True
