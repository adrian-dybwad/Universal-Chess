# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""HTTPS listener that presents the legacy CA probe certificate.

The device's own pages fetch ``/legacy-ca-probe`` on this port. The fetch
succeeds only in a browser that still trusts the removed root, which drives
the "remove the old CA" warning. CORS is restricted to the device's own
origins, which keeps other sites from reading the response. It does not hide
whether the handshake succeeded: a ``no-cors`` fetch from any site that knows
the board's name resolves or fails the same way.

Each connection's TLS handshake runs on that connection's own thread, with a
time limit. Wrapping the listening socket instead ran every handshake inside
``accept()`` on the one serving thread, so a client that never finished its
handshake held up every other browser's probe. Responses are HTTP/1.1 so a
browser reuses one connection for repeated probes.
"""

import logging
import ssl
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from universalchess.utils.holders import Cell

from .hosts import covered_https_url
from .manager import CertManager

logger = logging.getLogger(__name__)

PROBE_PATH = "/legacy-ca-probe"
# Dedicated port so nginx can keep terminating the app leaf on 443 while this
# listener presents the probe certificate signed by the retired root.
DEFAULT_PROBE_PORT = 8443
_DEFAULT_PORTS = {"http": 80, "https": 443}
HANDSHAKE_TIMEOUT_SECONDS = 10
# How long an idle kept-alive connection holds its thread before it is closed.
IDLE_CONNECTION_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class _RunningProbe:
    """The listener and the thread serving it, present only while it runs."""

    server: ThreadingHTTPServer
    thread: threading.Thread


_lock = threading.Lock()
_running: Cell[_RunningProbe | None] = Cell(None)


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


def cors_allow_origin(origin: str | None, allowed: frozenset[str]) -> str | None:
    """Return an allowlisted origin for ``Access-Control-Allow-Origin``, or None.

    The probe reflects CORS only for the device's own pages. Writing a request
    header into a response header is flagged as HTTP response splitting
    (CWE-113): a crafted ``Origin`` with CR/LF could inject headers if it were
    echoed verbatim. This returns the matching member of ``allowed`` (a string
    this process built from certificate SANs), never the raw header bytes, and
    refuses any value that contains CR or LF before the lookup.
    """
    if origin is None or "\r" in origin or "\n" in origin:
        return None
    for candidate in allowed:
        if candidate == origin:
            return candidate
    return None


def probe_url_for(
    host: str, names: frozenset[str], *, port: int = DEFAULT_PROBE_PORT
) -> str | None:
    """Return a probe URL when ``host`` is covered by the probe certificate.

    ``host`` is typically the HTTP ``Host`` header (optional ``:port``). After a
    rename the probe cannot be re-signed, so a name-mismatch failure must not be
    offered as a probe URL (that would look like "root removed").
    """
    return covered_https_url(host, names, port=port, path=PROBE_PATH)


def is_probe_listening() -> bool:
    """Return whether the probe listener is running."""
    return _running.get() is not None


class _PerConnectionTlsServer(ThreadingHTTPServer):
    """Accepts plain TCP and does each TLS handshake on the connection's own thread."""

    daemon_threads = True

    def __init__(self, server_address, handler_class, tls_context: ssl.SSLContext):
        self._tls_context = tls_context
        super().__init__(server_address, handler_class)

    def finish_request(self, request, client_address):
        request.settimeout(HANDSHAKE_TIMEOUT_SECONDS)
        try:
            tls_socket = self._tls_context.wrap_socket(request, server_side=True)
        except OSError as exc:
            # ssl.SSLError and TimeoutError are OSErrors: an untrusting browser
            # aborts the handshake, which is the probe working as intended.
            logger.debug("legacy-ca-probe: handshake with %s ended: %s", client_address, exc)
            return
        try:
            super().finish_request(tls_socket, client_address)
        finally:
            tls_socket.close()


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
    with _lock:
        if _running.get() is not None:
            return True
        paths = manager.legacy_probe_paths()
        if paths is None:
            return False
        cert_path, key_path = paths
        names = manager.legacy_probe_names()
        allowed = probe_allowed_origins(names, http_port=page_http_port, https_port=page_https_port)

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = IDLE_CONNECTION_TIMEOUT_SECONDS

            def do_GET(self):
                if self.path.split("?", 1)[0] != PROBE_PATH:
                    self.send_error(404)
                    return
                headers = {"Vary": "Origin", "Cache-Control": "no-store"}
                allow = cors_allow_origin(self.headers.get("Origin"), allowed)
                if allow is not None:
                    headers["Access-Control-Allow-Origin"] = allow
                self.send_response(204)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()

            def log_message(self, format, *args):
                logger.debug("legacy-ca-probe: " + format, *args)

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert_path), str(key_path))
        httpd = _PerConnectionTlsServer((bind_host, port), _Handler, ctx)

        thread = threading.Thread(
            target=httpd.serve_forever,
            name="legacy-ca-probe",
            daemon=True,
        )
        thread.start()
        _running.set(_RunningProbe(server=httpd, thread=thread))
        logger.info("TLS: legacy CA probe listening on %s:%s", bind_host, port)
        return True


def stop_legacy_probe_server() -> None:
    """Stop the probe listener if it is running."""
    with _lock:
        running = _running.get()
        if running is None:
            return
        running.server.shutdown()
        running.server.server_close()
        running.thread.join(timeout=5)
        _running.set(None)
