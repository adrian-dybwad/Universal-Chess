# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the legacy-CA probe listener on :8443 and the served-certificate check.

The probe listener used to wrap its listening socket in TLS, so every
handshake ran inside ``accept()`` on the one serving thread: a client that
connected and never finished its handshake held up every other browser's
probe, and the probe banner timed out. It also answered HTTP/1.0 and closed
each connection, so every probe paid for a new connection and handshake.
"""

import datetime
import http.client
import socket
import ssl
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from universalchess.tls import probe_server
from universalchess.tls.leaf import issue_self_signed_leaf
from universalchess.tls.probe_server import cors_allow_origin, probe_allowed_origins
from universalchess.tls.served import (
    ServedCertificate,
    classify_presented,
    fetch_presented_der,
    presented_der_client_context,
)

LOOPBACK = "127.0.0.1"
CLIENT_TIMEOUT_SECONDS = 3


class _ProbeManager:
    """The two CertManager calls the probe listener makes, backed by real files."""

    def __init__(self, cert_path: Path, key_path: Path):
        self._paths = (cert_path, key_path)

    def legacy_probe_paths(self) -> tuple[Path, Path]:
        return self._paths

    def legacy_probe_names(self) -> frozenset[str]:
        return frozenset({"dgtcentaur.local", "localhost", LOOPBACK})


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


def _unverified_client_context() -> ssl.SSLContext:
    """A client that completes the handshake whatever certificate is presented."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@pytest.fixture
def probe_cert(tmp_path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.UTC)
    cert = issue_self_signed_leaf(key, "dgtcentaur", ("localhost", LOOPBACK), now=now)
    cert_path = tmp_path / "legacy-ca-probe.pem"
    key_path = tmp_path / "legacy-ca-probe-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture
def probe_port(probe_cert):
    # The listener is process-wide, and /api/tls/legacy tests start it on
    # :8443; start would then report it running without listening here.
    probe_server.stop_legacy_probe_server()
    port = _free_port()
    assert probe_server.start_legacy_probe_server(
        _ProbeManager(*probe_cert), bind_host=LOOPBACK, port=port
    )
    yield port
    probe_server.stop_legacy_probe_server()


def _probe_connection(port: int) -> http.client.HTTPSConnection:
    """A keep-alive client for the probe listener on loopback."""
    return http.client.HTTPSConnection(  # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected  # loopback test client for a throwaway certificate; only the handshake and HTTP framing are under test
        LOOPBACK,
        port,
        context=_unverified_client_context(),
        timeout=CLIENT_TIMEOUT_SECONDS,
    )


def _get_probe(conn: http.client.HTTPSConnection) -> int:
    conn.request("GET", probe_server.PROBE_PATH)
    response = conn.getresponse()
    response.read()
    return response.status


class TestProbeListener:
    def test_a_client_that_never_handshakes_does_not_block_other_probes(self, probe_port):
        """A stalled client must not hold up another browser's probe.

        Why: the handshake ran on the one thread that accepts connections, so
        one connection that never sent its ClientHello stopped every later
        probe until it went away, and each waiting page timed out. How the
        regression manifests: the second client's handshake times out
        (``TimeoutError``) in place of a 204.
        """
        stalled = socket.create_connection((LOOPBACK, probe_port))
        try:
            conn = _probe_connection(probe_port)
            try:
                assert _get_probe(conn) == 204
            finally:
                conn.close()
        finally:
            stalled.close()

    def test_a_connection_is_reused_for_the_next_probe(self, probe_port):
        """Two probes over one connection both answer, on the same socket.

        Why: an HTTP/1.0 answer closes the connection, so every probe paid for
        a new TCP connection and TLS handshake on a board that does each
        handshake in the web process. How the regression manifests: the
        connection's socket is gone after the first answer (``conn.sock`` is
        None or a new socket), or the answer is HTTP/1.0 (``version`` 10).
        """
        conn = _probe_connection(probe_port)
        try:
            conn.request("GET", probe_server.PROBE_PATH)
            first = conn.getresponse()
            first.read()
            first_socket = conn.sock

            second_status = _get_probe(conn)

            assert (first.status, first.version) == (204, 11)
            assert second_status == 204
            assert first_socket is not None
            assert conn.sock is first_socket
        finally:
            conn.close()


LEAF_DER = b"leaf certificate"
PROBE_DER = b"probe certificate"
OTHER_DER = b"some other certificate"


class TestCorsAllowOrigin:
    """CORS must echo an allowlisted origin string, never raw request bytes."""

    def test_returns_the_allowlist_member_for_a_matching_origin(self):
        """A device origin must be allowed, using the frozenset's own string.

        Why this test exists: Access-Control-Allow-Origin has to match the
        browser's Origin exactly, but writing the request header into the
        response is CodeQL py/http-response-splitting. Returning the
        allowlist member keeps the bytes board-constructed.

        How the regression manifests: None for a valid origin, or the header
        value is a different object than the frozenset member.
        """
        allowed = probe_allowed_origins(["dgtcentaur.local"])
        origin = "https://dgtcentaur.local"
        assert origin in allowed
        matched = cors_allow_origin(origin, allowed)
        assert matched == origin
        assert matched is next(o for o in allowed if o == origin)

    def test_rejects_an_unknown_origin(self):
        """Origins outside the device set must not get the CORS header.

        How the regression manifests: a foreign origin is returned.
        """
        allowed = probe_allowed_origins(["dgtcentaur.local"])
        assert cors_allow_origin("https://evil.example", allowed) is None

    def test_rejects_crlf_even_when_otherwise_equal(self):
        """CR/LF in Origin must be refused before any header is written.

        Why this test exists: response splitting injects headers via CR/LF in
        a reflected value. Membership in ``allowed`` already excludes these
        (SAN-built strings have none), but the explicit check is what CodeQL
        and a future allowlist bug both need.

        How the regression manifests: a value containing \\r or \\n is returned.
        """
        allowed = frozenset({"https://dgtcentaur.local"})
        assert cors_allow_origin("https://dgtcentaur.local\r\nX-Injected: 1", allowed) is None
        assert cors_allow_origin(None, allowed) is None


class TestPresentedDerClientContext:
    def test_floors_tls_at_1_2(self):
        """The served-certificate probe must not negotiate TLS 1.0 or 1.1.

        Why this test exists: ``PROTOCOL_TLS_CLIENT`` without a floor lets
        CodeQL py/insecure-protocol flag TLSv1 / TLSv1_1. The handshake only
        reads peer certificate bytes, but the floor still belongs here.

        How the regression manifests: minimum_version below TLSv1_2.
        """
        ctx = presented_der_client_context()
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2


class TestClassifyPresented:
    @pytest.mark.parametrize(
        "presented,probe_der,expected",
        [
            # Why: these are the two states a switch moves between.
            # Regression: the page reloads on the wrong certificate.
            (LEAF_DER, PROBE_DER, ServedCertificate.LEAF),
            (PROBE_DER, PROBE_DER, ServedCertificate.PROBE),
            # Why: an expired probe has no file to compare, and the leaf is
            # still recognised. Regression: a crash, or "unknown" for the leaf.
            (LEAF_DER, None, ServedCertificate.LEAF),
            # Why: nothing answered, or 443 presents a certificate the board
            # does not hold; neither proves a switch finished. Regression:
            # "leaf" or "probe", which would reload the page too early.
            (None, PROBE_DER, ServedCertificate.UNKNOWN),
            (OTHER_DER, PROBE_DER, ServedCertificate.UNKNOWN),
        ],
    )
    def test_names_the_presented_certificate(self, presented, probe_der, expected):
        """Only an exact match with a certificate the board holds names it; see the cases."""
        assert classify_presented(presented, leaf_der=LEAF_DER, probe_der=probe_der) is expected


class TestFetchPresentedDer:
    def test_returns_the_certificate_the_listener_presents(self, probe_port, probe_cert):
        """The served-certificate check reads the exact certificate a listener presents.

        Why: after a switch the page reloads once 443 presents the target
        certificate; reading anything else (a file on disk, the record) is
        what let the page reload before nginx did. How the regression
        manifests: different bytes from the probe certificate's DER.
        """
        from cryptography import x509

        expected = x509.load_pem_x509_certificate(probe_cert[0].read_bytes()).public_bytes(
            serialization.Encoding.DER
        )

        assert (
            fetch_presented_der(LOOPBACK, probe_port, timeout_seconds=CLIENT_TIMEOUT_SECONDS)
            == expected
        )

    def test_raises_when_nothing_listens(self):
        """With nothing on the port the check raises, so the caller reports unknown.

        Why: a refused connection must not look like either certificate.
        How the regression manifests: a return value in place of ``OSError``.
        """
        with pytest.raises(OSError):
            fetch_presented_der(LOOPBACK, _free_port(), timeout_seconds=CLIENT_TIMEOUT_SECONDS)
