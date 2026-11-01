"""Build an HTTPS URL on the board for the name a request arrived by."""

from __future__ import annotations

from collections.abc import Iterable


def covered_https_url(host: str, names: Iterable[str], *, port: int, path: str) -> str | None:
    """Return ``https://<name>:<port><path>`` when ``host`` is one of ``names``.

    ``host`` is the HTTP ``Host`` header (optional ``:port``, IPv6 in
    brackets). Returns None when a certificate holding ``names`` would not
    cover it: a fetch to that URL would fail on the name, and the caller would
    read the failure as "not trusted". DNS names compare case-insensitively
    (mkcert-era hostnames were often upper-case); the certificate's spelling
    is used in the URL.
    """
    hostname = host.strip()
    if hostname.startswith("["):
        end = hostname.find("]")
        if end == -1:
            return None
        hostname = hostname[1:end]
    elif hostname.count(":") == 1:
        hostname = hostname.rsplit(":", 1)[0]
    matched = next((n for n in names if n.lower() == hostname.lower()), None)
    if matched is None:
        return None
    display = f"[{matched}]" if ":" in matched else matched
    return f"https://{display}:{port}{path}"
