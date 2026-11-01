"""Where a browser checks it trusts the new leaf before the board switches to it.

During the bridge, 443 serves the certificate the old root signed, so nginx
serves the new leaf on its own port with a single empty response. A page that
completes a fetch to it is in a browser that already trusts the new leaf and
will keep working after the switch.
"""

from __future__ import annotations

from collections.abc import Iterable

from .hosts import covered_https_url

READY_PORT = 8444
READY_PATH = "/tls-ready"


def ready_url_for(host: str, leaf_names: Iterable[str]) -> str | None:
    """Return the readiness URL for ``host``, or None when the leaf does not cover it."""
    return covered_https_url(host, leaf_names, port=READY_PORT, path=READY_PATH)
