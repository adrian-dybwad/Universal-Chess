# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which certificate the board's own 443 presents to a new connection.

After a switch, the TLS oneshot rewrites the served links and the record and
then reloads nginx without waiting, so the record changes about half a second
before nginx presents the new certificate. A page that reloads on the record
can still get the old one. The certificate a fresh connection is given is
the only evidence that the switch finished.
"""

import enum
import socket
import ssl


class ServedCertificate(enum.Enum):
    """The certificate 443 presents; the value is what the API reports."""

    LEAF = "leaf"
    PROBE = "probe"
    UNKNOWN = "unknown"


def classify_presented(
    presented_der: bytes | None,
    *,
    leaf_der: bytes | None,
    probe_der: bytes | None,
) -> ServedCertificate:
    """Name ``presented_der`` by exact match with the certificates the board holds.

    ``None`` means nothing answered. A certificate the board does not hold is
    ``UNKNOWN``, never assumed to be either, because naming it would let the
    page reload before the switch finished.
    """
    if presented_der is None:
        return ServedCertificate.UNKNOWN
    if presented_der == leaf_der:
        return ServedCertificate.LEAF
    if presented_der == probe_der:
        return ServedCertificate.PROBE
    return ServedCertificate.UNKNOWN


def presented_der_client_context() -> ssl.SSLContext:
    """TLS client context used only to read the peer certificate bytes.

    Verification is off because only the presented bytes are read and compared
    with files the board holds; nothing received is trusted or acted on, and
    the probe chains to a root that no longer exists. ``minimum_version`` is
    TLS 1.2 so the default ``PROTOCOL_TLS_CLIENT`` floor cannot negotiate
    TLS 1.0 / 1.1 (CodeQL ``py/insecure-protocol``).
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # nosec B501 - identifies the presented certificate by exact DER match; see comment above
    return ctx


def fetch_presented_der(host: str, port: int, *, timeout_seconds: float) -> bytes:
    """Return the DER certificate a new TLS connection to ``host:port`` is given.

    Raises ``OSError`` (including ``ssl.SSLError`` and ``TimeoutError``) when
    the connection or handshake fails.
    """
    ctx = presented_der_client_context()
    with (
        socket.create_connection((host, port), timeout=timeout_seconds) as raw,
        ctx.wrap_socket(raw) as tls_socket,
    ):
        der = tls_socket.getpeercert(binary_form=True)
    if der is None:
        message = "the server presented no certificate"
        raise ssl.SSLError(message)
    return der
