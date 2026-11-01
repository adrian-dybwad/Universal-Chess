"""HTTPS listener that presents the legacy CA probe certificate.

The device's own pages fetch ``/legacy-ca-probe`` on this port. The fetch
succeeds only in a browser that still trusts the removed root, which drives
the "remove the old CA" warning. CORS is restricted to the device's own
origins so third-party sites cannot fingerprint visitors by that trust.
"""

from __future__ import annotations

import logging
import ssl
import threading
from collections.abc import Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from .manager import CertManager

logger = logging.getLogger(__name__)

PROBE_PATH = "/legacy-ca-probe"
# Dedicated port so nginx can keep terminating the app leaf on 443 while this
# listener presents the probe certificate signed by the retired root.
DEFAULT_PROBE_PORT = 8443
_DEFAULT_PORTS = {"http": 80, "https": 443}

_lock = threading.Lock()
_server: Optional[ThreadingHTTPServer] = None
_thread: Optional[threading.Thread] = None
_listening = False


def probe_allowed_origins(
    names: Iterable[str],
    *,
    http_port: int = 80,
    https_port: int = 443,
) -> frozenset[str]:
    """Return the HTTP and HTTPS origins of the device's own pages.

    Both the original casing and a lower-case form are included: browsers send
    ``Origin`` with the host as typed in the URL, while certificate SANs may
    preserve the board's uppercase hostname from ``socket.gethostname``.
    """
    origins: set[str] = set()
    for name in names:
        variants = {name, name.lower()}
        for variant in variants:
            host = f"[{variant}]" if ":" in variant else variant
            for scheme, port in (("http", http_port), ("https", https_port)):
                suffix = "" if port == _DEFAULT_PORTS[scheme] else f":{port}"
                origins.add(f"{scheme}://{host}{suffix}")
    return frozenset(origins)


def probe_url_for(host: str, names: frozenset[str], *, port: int = DEFAULT_PROBE_PORT) -> str | None:
    """Return a probe URL when ``host`` is covered by the probe certificate.

    ``host`` is typically the HTTP ``Host`` header (optional ``:port``). After a
    rename the probe cannot be re-signed, so a name-mismatch failure must not be
    offered as a probe URL (that would look like "root removed").
    """
    hostname = host.strip()
    if hostname.startswith("["):
        end = hostname.find("]")
        if end == -1:
            return None
        hostname = hostname[1:end]
    elif hostname.count(":") == 1:
        hostname = hostname.rsplit(":", 1)[0]
    # DNS names are case-insensitive; mkcert-era hosts were often UPPERCASE.
    matched = next((n for n in names if n.lower() == hostname.lower()), None)
    if matched is None:
        return None
    display = f"[{matched}]" if ":" in matched else matched
    return f"https://{display}:{port}{PROBE_PATH}"


def is_probe_listening() -> bool:
    return _listening


def start_legacy_probe_server(
    manager: CertManager,
    *,
    bind_host: str = "0.0.0.0",  # noqa: S104  # nosec B104 - LAN browsers fetch the probe; it answers 204 on PROBE_PATH and 404 on every other path
    port: int = DEFAULT_PROBE_PORT,
    page_http_port: int = 80,
    page_https_port: int = 443,
) -> bool:
    """Start the probe listener if a probe certificate exists.

    Returns True when the listener is running after this call.
    """
    global _server, _thread, _listening
    with _lock:
        if _listening:
            return True
        paths = manager.legacy_probe_paths()
        if paths is None:
            return False
        cert_path, key_path = paths
        names = manager.legacy_probe_names()
        allowed = probe_allowed_origins(
            names, http_port=page_http_port, https_port=page_https_port
        )

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 — BaseHTTPRequestHandler API
                if self.path.split("?", 1)[0] != PROBE_PATH:
                    self.send_error(404)
                    return
                headers = {"Vary": "Origin", "Cache-Control": "no-store"}
                origin = self.headers.get("Origin")
                if origin in allowed:
                    headers["Access-Control-Allow-Origin"] = origin
                self.send_response(204)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A003
                logger.debug("legacy-ca-probe: " + format, *args)

        httpd = ThreadingHTTPServer((bind_host, port), _Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert_path), str(key_path))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

        thread = threading.Thread(
            target=httpd.serve_forever,
            name="legacy-ca-probe",
            daemon=True,
        )
        thread.start()
        _server = httpd
        _thread = thread
        _listening = True
        logger.info("TLS: legacy CA probe listening on %s:%s", bind_host, port)
        return True


def stop_legacy_probe_server() -> None:
    """Stop the probe listener if it is running."""
    global _server, _thread, _listening
    with _lock:
        if _server is None:
            return
        _server.shutdown()
        _server.server_close()
        if _thread is not None:
            _thread.join(timeout=5)
        _server = None
        _thread = None
        _listening = False
