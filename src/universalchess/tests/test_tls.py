"""Tests for TLS leaf generation and legacy CA retirement (universalchess.tls).

These guard:
1. The field regression where the cert was issued for a hardcoded name that
   did not match ``<hostname>.local``.
2. The security model: no on-device CA; clients pin a CA:FALSE leaf.
3. Upgrade from the mkcert CA era records the removed root, signs a probe,
   and deletes the CA key so it can no longer mint arbitrary certificates.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import universalchess.tls as tls
from universalchess.tls import legacy as tls_legacy
from universalchess.tls.leaf import issue_self_signed_leaf
from universalchess.tls.manager import CertManager, SIGNER_VERSION


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def _write_self_signed_leaf(cert_path: Path, key_path: Path, hostname: str, extras=()):
    """Write a real CA:FALSE leaf matching the production profile."""
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = issue_self_signed_leaf(key, hostname, extras, now=_utc_now())
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return key, leaf


def _write_legacy_ca(ssl_dir: Path, *, cn: str = "Universal Chess Test CA"):
    """Write a mkcert-style root CA + key into ``ssl_dir``."""
    ssl_dir.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = _utc_now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    (ssl_dir / tls_legacy.LEGACY_CA_CERT_FILENAME).write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
    )
    key_path = ssl_dir / tls_legacy.LEGACY_CA_KEY_FILENAME
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert, key


@pytest.fixture
def fixed_hostname(monkeypatch):
    """Pin the reported hostname so SAN/coverage assertions are deterministic."""
    monkeypatch.setattr(tls.manager.socket, "gethostname", lambda: "dgtcentaur")
    return "dgtcentaur"


class TestLocalHostnames:
    def test_includes_mdns_bare_and_loopback(self, fixed_hostname):
        """SAN helpers must expose the real ``<host>.local`` mDNS name.

        Regression: a hardcoded ``dgt.local`` omitted the real name and the
        cert failed to validate when reached as ``dgtcentaur.local``.
        """
        names = tls.local_hostnames()
        assert "dgtcentaur.local" in names
        assert "dgtcentaur" in names
        assert "localhost" in names

    def test_strips_existing_dot_local_suffix(self, monkeypatch):
        """A hostname already ending in .local must not yield ``host.local.local``."""
        monkeypatch.setattr(tls.manager.socket, "gethostname", lambda: "dgtcentaur.local")
        names = tls.local_hostnames()
        assert "dgtcentaur.local" in names
        assert "dgtcentaur.local.local" not in names


class TestCertificateDnsNames:
    def test_parses_san_dns_names(self, tmp_path):
        """SAN DNS names must be read back from a written cert."""
        cert = tmp_path / "server.pem"
        key = tmp_path / "server-key.pem"
        _write_self_signed_leaf(cert, key, "dgtcentaur", ("localhost", "127.0.0.1"))
        names = tls.certificate_dns_names(cert)
        assert "dgtcentaur.local" in names
        assert "localhost" in names

    def test_missing_file_returns_empty(self, tmp_path):
        """A missing cert yields no names rather than raising."""
        assert tls.certificate_dns_names(tmp_path / "nope.pem") == set()


class TestCoversCurrentHostname:
    def test_true_when_mdns_name_present(self, tmp_path, fixed_hostname):
        """Coverage is True only when ``<host>.local`` is in the SAN."""
        cert = tmp_path / "server.pem"
        key = tmp_path / "server-key.pem"
        _write_self_signed_leaf(cert, key, "dgtcentaur", ("localhost", "127.0.0.1"))
        assert tls.certificate_covers_current_hostname(cert) is True

    def test_false_when_mdns_name_absent(self, tmp_path, fixed_hostname):
        """A cert for a different host must report not-covered so it regenerates."""
        cert = tmp_path / "server.pem"
        key = tmp_path / "server-key.pem"
        _write_self_signed_leaf(cert, key, "dgt", ("localhost", "127.0.0.1"))
        assert tls.certificate_covers_current_hostname(cert) is False


class TestEnsureCertificates:
    def test_generates_leaf_without_ca(self, tmp_path, fixed_hostname):
        """First run must create a CA:FALSE leaf and no root CA files.

        Regression: an on-device CA key lets a compromised board mint certs for
        any name every client that installed the CA would accept.
        """
        cert, key, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is True
        assert cert.exists() and key.exists()
        assert not (tmp_path / tls.SSL_DIR_NAME / tls.CA_CERT_FILENAME).exists()
        assert not (tmp_path / tls.SSL_DIR_NAME / tls.CA_KEY_FILENAME).exists()
        leaf = x509.load_pem_x509_certificate(cert.read_bytes())
        bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value
        assert bc.ca is False
        assert "dgtcentaur.local" in tls.certificate_dns_names(cert)
        assert (tmp_path / tls.SSL_DIR_NAME / tls.MARKER_FILENAME).read_text() == SIGNER_VERSION

    def test_filenames_are_hostname_independent(self, tmp_path, fixed_hostname):
        """Cert filenames must stay ``server.pem`` so nginx paths survive a rename."""
        cert, key, _ = tls.ensure_certificates(tmp_path)
        assert cert.name == "server.pem"
        assert key.name == "server-key.pem"

    def test_skips_when_present_and_covers_hostname(self, tmp_path, fixed_hostname):
        """A valid leaf must not be regenerated (clients pin it)."""
        cert, key, _ = tls.ensure_certificates(tmp_path)
        first = cert.read_bytes()
        _, _, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is False
        assert cert.read_bytes() == first

    def test_regenerates_when_hostname_changed(self, tmp_path, fixed_hostname):
        """A leaf that no longer covers the current hostname must regenerate."""
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        cert, key = tls.get_server_cert_paths(tmp_path)
        _write_self_signed_leaf(cert, key, "dgt", ("localhost", "127.0.0.1"))
        (ssl_dir / tls.MARKER_FILENAME).write_text(SIGNER_VERSION)
        _, _, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is True
        assert "dgtcentaur.local" in tls.certificate_dns_names(cert)

    def test_force_regenerates_even_when_valid(self, tmp_path, fixed_hostname):
        """force=True must regenerate regardless of current validity."""
        cert, _, _ = tls.ensure_certificates(tmp_path)
        first = cert.read_bytes()
        _, _, regenerated = tls.ensure_certificates(tmp_path, force=True)
        assert regenerated is True
        assert cert.read_bytes() != first

    def test_no_runtime_lan_ip_in_san(self, tmp_path, fixed_hostname, monkeypatch):
        """Runtime LAN IPs must not enter the SAN (pinning would churn on DHCP).

        Regression: the mkcert path added detected IPs; under leaf pinning that
        would rotate the trust anchor whenever the lease changed.
        """
        # Even if something tried to inject IPs via gethostname resolution, the
        # leaf SAN is only hostname + configured extras.
        cert, _, _ = tls.ensure_certificates(tmp_path)
        leaf = x509.load_pem_x509_certificate(cert.read_bytes())
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
        assert ips == {"127.0.0.1"}


class TestLegacyCaRetirement:
    def test_upgrade_deletes_ca_records_fingerprint_and_writes_probe(
        self, tmp_path, fixed_hostname
    ):
        """Upgrading from mkcert must remove the CA key and keep a client warning.

        How the regression manifests: leaving rootCA-key.pem on disk after the
        leaf switch would still allow minting arbitrary certs for every client
        that previously installed the CA; skipping the probe/record would leave
        those clients with no removal guidance.
        """
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        ca_cert, _ca_key = _write_legacy_ca(ssl_dir)
        expected_sha256 = ca_cert.fingerprint(hashes.SHA256()).hex()

        cert, key, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is True
        assert not (ssl_dir / tls.CA_CERT_FILENAME).exists()
        assert not (ssl_dir / tls.CA_KEY_FILENAME).exists()
        assert cert.exists() and key.exists()

        state = CertManager(tmp_path).state()
        assert state.removed_legacy_ca is not None
        assert state.removed_legacy_ca.sha256 == expected_sha256
        assert state.legacy_probe_not_after is not None
        assert (ssl_dir / tls_legacy.LEGACY_PROBE_CERT_FILENAME).exists()
        assert (ssl_dir / tls_legacy.LEGACY_PROBE_KEY_FILENAME).exists()

        probe = x509.load_pem_x509_certificate(
            (ssl_dir / tls_legacy.LEGACY_PROBE_CERT_FILENAME).read_bytes()
        )
        bc = probe.extensions.get_extension_for_class(x509.BasicConstraints).value
        assert bc.ca is False

    def test_write_probe_chowns_key_to_config_owner(self, tmp_path, monkeypatch):
        """Probe key must be readable by the web process, not only by root.

        Why: the TLS oneshot runs as root and wrote the probe key mode 0600
        root:root, while universal-chess-web runs as the config owner (``pa``).
        That PermissionError left ``probe_listening`` false, so the banner
        fell back to the soft "if you installed it" notice instead of proving
        trust the way pi-netkit does.

        How the regression manifests: ``load_cert_chain`` fails for the web
        user; ``/api/tls/legacy`` keeps ``probe_listening: false``; a browser
        that still trusts the old CA never sees the danger banner.
        """
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        _write_legacy_ca(ssl_dir)
        root = tls_legacy.read_legacy_root(ssl_dir)
        assert root.can_sign_probe(_utc_now())

        calls: list[tuple[str, int, int]] = []

        def fake_chown(path, uid, gid):
            calls.append((str(path), uid, gid))

        monkeypatch.setattr(tls_legacy.os, "chown", fake_chown)
        parent_stat = tmp_path.stat()
        tls_legacy.write_probe(
            ssl_dir,
            root,
            x509.SubjectAlternativeName([x509.DNSName("board.local")]),
            now=_utc_now(),
        )
        key_path = ssl_dir / tls_legacy.LEGACY_PROBE_KEY_FILENAME
        cert_path = ssl_dir / tls_legacy.LEGACY_PROBE_CERT_FILENAME
        assert (str(key_path), parent_stat.st_uid, parent_stat.st_gid) in calls
        assert (str(cert_path), parent_stat.st_uid, parent_stat.st_gid) in calls

    def test_ensure_reowns_existing_probe_to_config_owner(
        self, tmp_path, fixed_hostname, monkeypatch
    ):
        """Re-running the TLS oneshot must heal a root-owned probe key.

        Why: boards that already retired the CA keep the probe files; without a
        heal path they stay root:0600 forever and the danger banner never runs.

        How the regression manifests: after deploy, ``probe_listening`` stays
        false until someone manually chowns the probe key.
        """
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        _write_legacy_ca(ssl_dir)
        tls.ensure_certificates(tmp_path)
        assert (ssl_dir / tls_legacy.LEGACY_PROBE_KEY_FILENAME).exists()

        calls: list[tuple[str, int, int]] = []

        def fake_chown(path, uid, gid):
            calls.append((str(path), uid, gid))

        monkeypatch.setattr(tls_legacy.os, "chown", fake_chown)
        parent_stat = tmp_path.stat()
        tls.ensure_certificates(tmp_path)
        key_path = ssl_dir / tls_legacy.LEGACY_PROBE_KEY_FILENAME
        assert (str(key_path), parent_stat.st_uid, parent_stat.st_gid) in calls

    def test_leaf_cannot_sign_as_ca(self, tmp_path, fixed_hostname):
        """The served leaf must refuse to act as a CA for another name.

        Why: this is the attack a trusted device root enabled — sign
        ``bank.example`` and have every client accept it.
        """
        cert_path, key_path, _ = tls.ensure_certificates(tmp_path)
        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        ku = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
        assert ku.key_cert_sign is False

        # Building an attacker cert with the leaf key as issuer is possible as
        # bytes, but a client that pinned the leaf (CA:FALSE) must not treat it
        # as a trust anchor for other names — BasicConstraints.ca is False.
        assert (
            leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            is False
        )
        assert key is not None  # key loads; used only to prove material exists
