# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Observer notification helper.

Dispatches an event to a list of observer callbacks. Each callback is isolated so
a single failing observer cannot prevent the others from running, but failures
are logged (with traceback) rather than silently swallowed - silent swallowing
hides real bugs in observing widgets/services.

Shared by the state layer and the services' listener lists so the dispatch
behaviour is consistent everywhere. A dispatcher that must also drop a failing
callback (epaper/wifi_info) keeps its own loop, since this helper reports nothing
back.
"""

from collections.abc import Callable, Iterable

from universalchess.board.logging import log


def notify_observers(callbacks: Iterable[Callable], *args, context: str = "") -> None:
    """Invoke each callback with args, isolating and logging failures.

    Iterates a snapshot of the callbacks so an observer may safely unsubscribe
    itself during dispatch.

    Args:
        callbacks: The observer callbacks to invoke.
        *args: Positional arguments forwarded to every callback.
        context: Optional label (e.g. the event name) included in failure logs.

    """
    for callback in list(callbacks):
        try:
            callback(*args)
        except Exception:
            label = context or getattr(callback, "__name__", repr(callback))
            log.exception(f"[observers] observer failed ({label})")
