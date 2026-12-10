# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for TLS leaf generation and legacy CA retirement (universalchess.tls).

These guard:
1. The field regression where the cert was issued for a hardcoded name that
   did not match ``<hostname>.local``.
2. The security model: no on-device CA; clients pin a CA:FALSE leaf.
3. Upgrade from the mkcert CA era records the removed root, signs a probe,
   and deletes the CA key so it can no longer mint arbitrary certificates.
"""

import datetime
import json
import logging
import os
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from universalchess import tls
from universalchess.tests.tls_fixtures import write_legacy_ca as _write_legacy_ca
from universalchess.tls import __main__ as tls_cli
from universalchess.tls import legacy as tls_legacy
from universalchess.tls.leaf import issue_self_signed_leaf
from universalchess.tls.manager import SIGNER_VERSION, CertManager


def _utc_now():
    return datetime.datetime.now(datetime.UTC)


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


@pytest.fixture
def fixed_hostname(monkeypatch):
    """Pin the reported hostname so SAN/coverage assertions are deterministic."""
    monkeypatch.setattr("universalchess.connectivity.mdns.socket.gethostname", lambda: "dgtcentaur")
    return "dgtcentaur"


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

    @pytest.mark.parametrize(
        "write_unusable_cert",
        [
            pytest.param(lambda path: path.write_text("not a certificate\n"), id="not-pem"),
            pytest.param(lambda path: path.write_bytes(_cert_without_san()), id="no-san"),
            pytest.param(lambda path: path.mkdir(), id="unreadable"),
        ],
    )
    def test_an_unusable_cert_is_stale_with_one_warning(
        self, tmp_path, caplog, write_unusable_cert
    ):
        """A cert that cannot be read, parsed or has no SAN reads as stale.

        Why: guards each expected failure once the handler catches only
        what reading and parsing raise, instead of every exception.

        How a regression manifests: the call raises, returns names, or logs
        anything but one warning naming the file.
        """
        cert = tmp_path / "server.pem"
        write_unusable_cert(cert)

        assert tls.certificate_dns_names(cert) == set()
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert [r.levelno for r in warnings] == [logging.WARNING]
        assert str(cert) in warnings[0].getMessage()


def _cert_without_san() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "dgtcentaur")])
    now = _utc_now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


class _HostnameDefectError(Exception):
    """A failure reading the hostname that nothing expects, standing in for a defect."""


class TestCli:
    """``python -m universalchess.tls``, run by ``universal-chess-tls.service``."""

    def test_an_invalid_hostname_exits_1_with_one_line(self, tmp_path, monkeypatch, capsys):
        """A hostname no certificate can carry is a one-line failure, exit 1.

        Why: the CLI caught every exception into one logged line, so a defect
        and a bad hostname looked the same; the expected failures now have
        their own type and stderr line.

        How a regression manifests: a non-1 exit, or stderr not naming the
        hostname.
        """
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "brett-ü"
        )

        assert tls_cli.main([str(tmp_path)]) == 1
        assert capsys.readouterr().err == "TLS: invalid certificate name: 'brett-ü'\n"

    @pytest.mark.usefixtures("fixed_hostname")
    def test_an_unwritable_config_dir_exits_1_with_one_line(self, tmp_path, capsys):
        """A config dir that cannot hold ``ssl/`` is a one-line failure, exit 1.

        Why: the filesystem failure is the CLI's other expected outcome.

        How a regression manifests: the call raises, exits 0, or prints
        nothing to stderr.
        """
        not_a_dir = tmp_path / "config"
        not_a_dir.write_text("")

        assert tls_cli.main([str(not_a_dir)]) == 1
        err = capsys.readouterr().err
        assert err.startswith("TLS: ")
        assert err.count("\n") == 1

    def test_a_defect_raises_out_of_the_cli(self, tmp_path, monkeypatch):
        """A defect is not reduced to a one-line failure.

        Why: the interpreter's traceback and exit status 1 are what the unit's
        journal needs for a defect; the catch-all printed only its message.

        How a regression manifests: ``main`` returns 1 instead of raising.
        """

        def gethostname():
            raise _HostnameDefectError

        monkeypatch.setattr("universalchess.connectivity.mdns.socket.gethostname", gethostname)

        with pytest.raises(_HostnameDefectError):
            tls_cli.main([str(tmp_path)])


class TestCoversCurrentHostname:
    @pytest.mark.usefixtures("fixed_hostname")
    def test_true_when_mdns_name_present(self, tmp_path):
        """Coverage is True only when ``<host>.local`` is in the SAN."""
        cert = tmp_path / "server.pem"
        key = tmp_path / "server-key.pem"
        _write_self_signed_leaf(cert, key, "dgtcentaur", ("localhost", "127.0.0.1"))
        assert tls.certificate_covers_current_hostname(cert) is True

    @pytest.mark.usefixtures("fixed_hostname")
    def test_false_when_mdns_name_absent(self, tmp_path):
        """A cert for a different host must report not-covered so it regenerates."""
        cert = tmp_path / "server.pem"
        key = tmp_path / "server-key.pem"
        _write_self_signed_leaf(cert, key, "dgt", ("localhost", "127.0.0.1"))
        assert tls.certificate_covers_current_hostname(cert) is False


class TestEnsureCertificates:
    @pytest.mark.usefixtures("fixed_hostname")
    def test_generates_leaf_without_ca(self, tmp_path):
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

    @pytest.mark.usefixtures("fixed_hostname")
    def test_state_reports_the_leaf_name_clients_see(self, tmp_path):
        """The state carries the leaf's common name, or None before one exists.

        Why: the removal page tells the reader which entry in their trust
        list to keep, and that entry is shown by the leaf's common name.
        Failure: the name is missing, so the page cannot say what to keep,
        or a board with no leaf reports a name it does not serve.
        """
        assert CertManager(tmp_path).state().leaf_common_name is None

        cert, _key, _regenerated = tls.ensure_certificates(tmp_path)
        leaf = x509.load_pem_x509_certificate(cert.read_bytes())
        expected = leaf.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value

        assert expected == "dgtcentaur"
        assert CertManager(tmp_path).state().leaf_common_name == expected

    @pytest.mark.usefixtures("fixed_hostname")
    def test_filenames_are_hostname_independent(self, tmp_path):
        """Cert filenames must stay ``server.pem`` so nginx paths survive a rename."""
        cert, key, _ = tls.ensure_certificates(tmp_path)
        assert cert.name == "server.pem"
        assert key.name == "server-key.pem"

    @pytest.mark.usefixtures("fixed_hostname")
    def test_skips_when_present_and_covers_hostname(self, tmp_path):
        """A valid leaf must not be regenerated (clients pin it)."""
        cert, key, _ = tls.ensure_certificates(tmp_path)
        first = cert.read_bytes()
        _, _, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is False
        assert cert.read_bytes() == first

    @pytest.mark.usefixtures("fixed_hostname")
    def test_regenerates_when_hostname_changed(self, tmp_path):
        """A leaf that no longer covers the current hostname must regenerate."""
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        cert, key = tls.get_server_cert_paths(tmp_path)
        _write_self_signed_leaf(cert, key, "dgt", ("localhost", "127.0.0.1"))
        (ssl_dir / tls.MARKER_FILENAME).write_text(SIGNER_VERSION)
        _, _, regenerated = tls.ensure_certificates(tmp_path)
        assert regenerated is True
        assert "dgtcentaur.local" in tls.certificate_dns_names(cert)

    @pytest.mark.usefixtures("fixed_hostname")
    def test_force_regenerates_even_when_valid(self, tmp_path):
        """force=True must regenerate regardless of current validity."""
        cert, _, _ = tls.ensure_certificates(tmp_path)
        first = cert.read_bytes()
        _, _, regenerated = tls.ensure_certificates(tmp_path, force=True)
        assert regenerated is True
        assert cert.read_bytes() != first

    @pytest.mark.usefixtures("fixed_hostname")
    def test_the_leaf_covers_only_the_board_names(self, tmp_path):
        """The leaf names ``<host>`` and ``<host>.local`` and nothing else.

        Why: every SAN entry is a name the board's key can impersonate on each
        device that installed the leaf. ``localhost`` and ``127.0.0.1`` let it
        pose as a service on the client's own loopback, and no client reaches
        the board by them. Runtime LAN IPs are kept out too: the mkcert path
        added detected IPs, which under pinning would rotate the trust anchor
        whenever the DHCP lease changed.

        Failure: a loopback name or any IP address is back in the SAN, or a
        board name is missing.
        """
        cert, _, _ = tls.ensure_certificates(tmp_path)
        leaf = x509.load_pem_x509_certificate(cert.read_bytes())
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value

        assert sorted(san.get_values_for_type(x509.DNSName)) == ["dgtcentaur", "dgtcentaur.local"]
        assert san.get_values_for_type(x509.IPAddress) == []

    def test_a_hostname_already_ending_in_local_is_not_doubled(self, tmp_path, monkeypatch):
        """A ``gethostname`` of ``<host>.local`` still yields ``<host>`` and ``<host>.local``.

        Why: some images report the hostname with its mDNS suffix. Failure:
        the leaf names ``<host>.local.local``, or loses the bare name.
        """
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "dgtcentaur.local"
        )

        cert, _, _ = tls.ensure_certificates(tmp_path)

        assert tls.certificate_dns_names(cert) == {"dgtcentaur", "dgtcentaur.local"}

    @pytest.mark.usefixtures("fixed_hostname")
    def test_a_leaf_issued_with_loopback_names_is_reissued_without_them(self, tmp_path):
        """A leaf from before the loopback names were dropped is replaced, keeping its key.

        Why: boards on nightly builds issued their leaf with ``localhost`` and
        ``127.0.0.1``; leaving it would keep those names trusted on every
        device. The key stays, so only the certificate changes.

        Failure: the old leaf is kept, the new one still carries a loopback
        name, or the key is replaced.
        """
        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        cert, key = tls.get_server_cert_paths(tmp_path)
        _write_self_signed_leaf(cert, key, "dgtcentaur", ("localhost", "127.0.0.1"))
        (ssl_dir / tls.MARKER_FILENAME).write_text(SIGNER_VERSION)
        old_key = key.read_bytes()

        _, _, regenerated = tls.ensure_certificates(tmp_path)

        assert regenerated is True
        assert tls.certificate_dns_names(cert) == {"dgtcentaur", "dgtcentaur.local"}
        assert key.read_bytes() == old_key


class TestLegacyCaRetirement:
    @pytest.mark.usefixtures("fixed_hostname")
    def test_upgrade_deletes_ca_records_fingerprint_and_writes_probe(self, tmp_path):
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

    @pytest.mark.usefixtures("fixed_hostname")
    def test_ensure_reowns_existing_probe_to_config_owner(self, tmp_path, monkeypatch):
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

    @pytest.mark.usefixtures("fixed_hostname")
    def test_leaf_cannot_sign_as_ca(self, tmp_path):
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
        assert leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
        assert key is not None  # key loads; used only to prove material exists


# --------------------------------------------------------------------------
# Bridge: an upgraded board keeps serving a certificate signed by the old root
# until the owner switches, so browsers that trust only that root keep working.
# --------------------------------------------------------------------------

PROBE_FILES = (tls_legacy.LEGACY_PROBE_CERT_FILENAME, tls_legacy.LEGACY_PROBE_KEY_FILENAME)
LEAF_FILES = (tls.SERVER_CERT_FILENAME, tls.SERVER_KEY_FILENAME)


def _served(ssl_dir: Path) -> tuple[str, str]:
    """Return the files nginx serves on 443, as the served links' targets."""
    return (
        os.readlink(ssl_dir / tls.SERVED_CERT_FILENAME),
        os.readlink(ssl_dir / tls.SERVED_KEY_FILENAME),
    )


def _record_json(ssl_dir: Path) -> dict:
    return json.loads((ssl_dir / tls_legacy.LEGACY_CA_RECORD_FILENAME).read_text())


@pytest.fixture
def upgraded_board(tmp_path, fixed_hostname):  # noqa: ARG001 - pins the SAN hostname first
    """A config dir after the first oneshot run on a board that had the mkcert root."""
    _write_legacy_ca(tmp_path / tls.SSL_DIR_NAME)
    tls.ensure_certificates(tmp_path)
    return tmp_path


class TestLegacyBridge:
    def test_upgrade_serves_the_old_root_signed_certificate(self, upgraded_board):
        """After the upgrade, 443 serves the probe certificate, and a rerun keeps it.

        Why: browsers that trusted only the old root reject the new leaf during
        the handshake, so their cached service worker serves a dead shell and
        no response from the board can reach them. Serving the certificate the
        old root signed keeps them connected until the owner switches.
        Regression: the served links point at server.pem (stranding those
        browsers), or the second run deletes the links as unowned files.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        assert _served(ssl_dir) == PROBE_FILES
        assert CertManager(upgraded_board).state().bridge_active is True

        tls.ensure_certificates(upgraded_board)

        assert _served(ssl_dir) == PROBE_FILES
        assert all((ssl_dir / name).exists() for name in (*PROBE_FILES, *LEAF_FILES))

    @pytest.mark.usefixtures("fixed_hostname")
    def test_fresh_install_serves_the_new_leaf_and_has_no_bridge(self, tmp_path):
        """A board that never had the mkcert root serves the new leaf from the start.

        Why: the bridge exists only for browsers that trusted the old root;
        a new install has none. Regression: no served links (nginx fails to
        start) or links to probe files that do not exist.
        """
        tls.ensure_certificates(tmp_path)

        ssl_dir = tmp_path / tls.SSL_DIR_NAME
        assert _served(ssl_dir) == LEAF_FILES
        state = CertManager(tmp_path).state()
        assert state.bridge_active is False
        assert state.bridge_resumable is False
        assert not any((ssl_dir / name).exists() for name in PROBE_FILES)

    def test_end_request_switches_to_the_new_leaf_and_keeps_the_probe(self, upgraded_board):
        """An end-bridge request moves 443 to the new leaf and is consumed.

        Why: this is the owner's switch. The probe must survive it, because
        after the switch the :8443 trust check is what tells each browser to
        remove the old root, and it is what a switch back would serve again.
        Regression: links unchanged, the request left in place (the path unit
        retriggers forever), the switch not recorded (the next run reverts it),
        the probe deleted (no danger banner), or switching back not offered.
        """
        tls.request_tls_change(upgraded_board, tls.TlsChange.END_BRIDGE)
        tls.ensure_certificates(upgraded_board)

        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        assert _served(ssl_dir) == LEAF_FILES
        state = CertManager(upgraded_board).state()
        assert state.bridge_active is False
        assert state.bridge_resumable is True
        assert _record_json(ssl_dir)["bridge_ended"] is True
        assert not (upgraded_board / tls.TLS_REQUEST_FILENAME).exists()
        assert all((ssl_dir / name).exists() for name in PROBE_FILES)

        tls.ensure_certificates(upgraded_board)
        assert _served(ssl_dir) == LEAF_FILES

    def test_resume_request_restores_the_bridge(self, upgraded_board):
        """A resume request after a switch serves the probe certificate again.

        Why: a switch made before every device was ready strands the rest;
        a device that does trust the new leaf can put the bridge back.
        Regression: the links stay on the new leaf or the flag stays set.
        """
        tls.request_tls_change(upgraded_board, tls.TlsChange.END_BRIDGE)
        tls.ensure_certificates(upgraded_board)
        tls.request_tls_change(upgraded_board, tls.TlsChange.RESUME_BRIDGE)
        tls.ensure_certificates(upgraded_board)

        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        assert _served(ssl_dir) == PROBE_FILES
        assert CertManager(upgraded_board).state().bridge_active is True
        assert _record_json(ssl_dir)["bridge_ended"] is False

    def test_record_from_a_build_with_the_board_wide_dismissal_still_loads(self, upgraded_board):
        """A record that still carries ``notice_dismissed`` loads, and the flag is dropped.

        Why: upgraded boards hold records written while the board-wide
        dismissal existed. Failure: a KeyError or TypeError that stops the
        oneshot (nginx keeps a stale link), or the flag written back.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        record = _record_json(ssl_dir)
        record["notice_dismissed"] = True
        (ssl_dir / tls_legacy.LEGACY_CA_RECORD_FILENAME).write_text(json.dumps(record))

        tls.request_tls_change(upgraded_board, tls.TlsChange.END_BRIDGE)
        tls.ensure_certificates(upgraded_board)

        assert CertManager(upgraded_board).state().bridge_active is False
        assert "notice_dismissed" not in _record_json(ssl_dir)

    def test_hostname_change_ends_the_bridge_and_keeps_the_warning(
        self, upgraded_board, monkeypatch
    ):
        """After a rename, 443 serves the new leaf, and the probe and record stay.

        Why: the probe certificate's names are fixed to the old hostname and
        its signer's key is gone, so it can never cover the new name; serving
        it would fail for every browser. Clients may still trust the old root,
        so the warning must remain until the owner dismisses it, and the
        probe stays for as long as it is valid. Switching back cannot work, so
        it must not be offered. Regression: the links stay on the probe, the
        rename deletes the probe or the record, or switching back is offered.
        """
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "renamedboard"
        )
        tls.ensure_certificates(upgraded_board)

        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        state = CertManager(upgraded_board).state()
        assert _served(ssl_dir) == LEAF_FILES
        assert state.bridge_active is False
        assert state.bridge_resumable is False
        assert state.removed_legacy_ca is not None
        assert state.legacy_probe_not_after is not None
        assert all((ssl_dir / name).exists() for name in PROBE_FILES)

    def test_probe_expiry_ends_the_bridge(self, upgraded_board):
        """Once the probe certificate expires, 443 serves the new leaf.

        Why: an expired certificate fails for every browser, so the bridge
        must end on its own when nobody switched. The clock is set one day
        past the probe's notAfter. Regression: the links stay on the probe.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        probe = x509.load_pem_x509_certificate(
            (ssl_dir / tls_legacy.LEGACY_PROBE_CERT_FILENAME).read_bytes()
        )
        after_expiry = probe.not_valid_after_utc + datetime.timedelta(days=1)

        CertManager(upgraded_board, clock=lambda: after_expiry).ensure_server_cert()

        assert _served(ssl_dir) == LEAF_FILES

    def test_record_from_before_the_bridge_starts_it(self, upgraded_board):
        """A record without ``bridge_ended`` (boards upgraded by earlier nightlies) bridges.

        Why: those boards already switched 443 to the new leaf and stranded
        browsers that trust only the old root; starting the bridge reconnects
        them. Regression: a KeyError, or the links staying on the new leaf.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        record = _record_json(ssl_dir)
        del record["bridge_ended"]
        (ssl_dir / tls_legacy.LEGACY_CA_RECORD_FILENAME).write_text(json.dumps(record))
        for name in (tls.SERVED_CERT_FILENAME, tls.SERVED_KEY_FILENAME):
            (ssl_dir / name).unlink()

        tls.ensure_certificates(upgraded_board)

        assert _served(ssl_dir) == PROBE_FILES

    @pytest.mark.parametrize(
        "content",
        [
            "not json",
            '{"action": "delete_everything"}',
            "[]",
            '{"action": 7}',
            '{"action": "dismiss_notice"}',
        ],
        ids=[
            "not-json",
            "unknown-action",
            "not-an-object",
            "action-not-a-string",
            "retired-dismiss",
        ],
    )
    def test_malformed_request_is_discarded_without_effect(self, upgraded_board, content):
        """A request the oneshot cannot read changes nothing and is removed.

        Why: the file is writable by the unprivileged config owner and read
        by root, so only the two known actions may have any effect; leaving
        it would retrigger the path unit indefinitely. ``dismiss_notice`` is
        what an earlier build queued for the board-wide dismissal. Regression:
        an exception (the oneshot fails and nginx keeps a stale link), a state
        change, or the file still present.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        record_before = _record_json(ssl_dir)
        (upgraded_board / tls.TLS_REQUEST_FILENAME).write_text(content)

        tls.ensure_certificates(upgraded_board)

        assert _served(ssl_dir) == PROBE_FILES
        assert _record_json(ssl_dir) == record_before
        assert not (upgraded_board / tls.TLS_REQUEST_FILENAME).exists()

    def test_request_symlink_is_not_followed(self, upgraded_board, tmp_path_factory):
        """A request path that is a symlink is removed unread; its target is untouched.

        Why: root must not read files chosen by the unprivileged config owner.
        The target holds a valid end-bridge request, so following the link
        would switch the board. Regression: the switch happens, or the target
        file is deleted instead of the link.
        """
        target = tmp_path_factory.mktemp("elsewhere") / "request.json"
        target.write_text(json.dumps({"action": tls.TlsChange.END_BRIDGE.value}))
        (upgraded_board / tls.TLS_REQUEST_FILENAME).symlink_to(target)

        tls.ensure_certificates(upgraded_board)

        assert _served(upgraded_board / tls.SSL_DIR_NAME) == PROBE_FILES
        assert not (upgraded_board / tls.TLS_REQUEST_FILENAME).is_symlink()
        assert target.exists()

    @pytest.mark.usefixtures("fixed_hostname")
    def test_bridge_request_on_a_fresh_install_is_a_no_op(self, tmp_path):
        """Resume and end requests on a board with no removed root change nothing.

        Why: there is no old-root certificate to serve; a resume must not
        create links to probe files that do not exist. Regression: links to
        missing files (nginx fails to load) or an exception.
        """
        tls.ensure_certificates(tmp_path)
        for change in (tls.TlsChange.RESUME_BRIDGE, tls.TlsChange.END_BRIDGE):
            tls.request_tls_change(tmp_path, change)
            tls.ensure_certificates(tmp_path)

            assert _served(tmp_path / tls.SSL_DIR_NAME) == LEAF_FILES
            assert not (tmp_path / tls.TLS_REQUEST_FILENAME).exists()

    @pytest.mark.parametrize(
        "queue",
        [
            lambda config_dir: tls.request_router_suffix(config_dir, "lan"),
            lambda config_dir: tls.request_tls_change(config_dir, tls.TlsChange.REISSUE),
        ],
        ids=["router-suffix", "reissue"],
    )
    def test_certificate_changes_are_refused_during_the_bridge(self, upgraded_board, queue):
        """A suffix or reissue request while bridging leaves every file as it was.

        Why: browsers that trust only the old root reach the board through the
        probe, which covers exactly the leaf's names; a new name ends the
        bridge and strands them, and a reissue makes the leaf they were told
        to install worthless. The web refuses both with 409, and the oneshot
        refuses them too in case the bridge started after the web checked.
        Failure: the leaf or key changes, 443 leaves the probe, or the
        request file stays and retriggers the path unit.
        """
        ssl_dir = upgraded_board / tls.SSL_DIR_NAME
        cert, key = tls.get_server_cert_paths(upgraded_board)
        before = (cert.read_bytes(), key.read_bytes())

        queue(upgraded_board)
        tls.ensure_certificates(upgraded_board)

        assert (cert.read_bytes(), key.read_bytes()) == before
        assert _served(ssl_dir) == PROBE_FILES
        assert CertManager(upgraded_board).router_suffix() == ""
        assert not (upgraded_board / tls.TLS_REQUEST_FILENAME).exists()

    def test_request_is_written_whole(self, tmp_path):
        """request_tls_change leaves exactly one complete JSON file.

        Why: the path unit starts the oneshot as soon as the file appears; a
        half-written file would be read as malformed and discarded.
        Regression: a temporary file left beside it, or content that does not
        name the action.
        """
        tls.request_tls_change(tmp_path, tls.TlsChange.END_BRIDGE)

        assert [p.name for p in tmp_path.iterdir()] == [tls.TLS_REQUEST_FILENAME]
        assert json.loads((tmp_path / tls.TLS_REQUEST_FILENAME).read_text()) == {
            "action": "end_bridge"
        }


# --------------------------------------------------------------------------
# Owner certificate changes: the router DNS suffix and reissue. Both reach the
# root oneshot through the request file, like the bridge switches.
# --------------------------------------------------------------------------

BOARD_NAMES = {"dgtcentaur", "dgtcentaur.local"}


def _leaf_dns_names(config_dir: Path) -> set[str]:
    cert, _key = tls.get_server_cert_paths(config_dir)
    return tls.certificate_dns_names(cert)


def _fingerprint(config_dir: Path) -> str:
    cert, _key = tls.get_server_cert_paths(config_dir)
    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    return leaf.fingerprint(hashes.SHA256()).hex()


@pytest.fixture
def fresh_board(tmp_path, fixed_hostname):  # noqa: ARG001 - pins the SAN hostname first
    """A config dir after the first oneshot run on a board that never had the mkcert root."""
    tls.ensure_certificates(tmp_path)
    return tmp_path


class TestRouterSuffix:
    def test_a_suffix_request_adds_the_router_name_and_keeps_the_key(self, fresh_board):
        """Setting ``lan`` reissues the leaf for ``dgtcentaur.lan`` with the same key.

        Why: routers that register DHCP names let devices reach the board as
        ``<hostname>.<suffix>``, which the leaf must cover or the browser
        rejects it. Only the names change, so the key stays. Failure: the
        name is missing, a board name is lost, the key is replaced, the
        setting is not reported, or the request file stays.
        """
        _cert, key = tls.get_server_cert_paths(fresh_board)
        old_key = key.read_bytes()

        tls.request_router_suffix(fresh_board, "lan")
        _, _, regenerated = tls.ensure_certificates(fresh_board)

        manager = CertManager(fresh_board)
        assert regenerated is True
        assert _leaf_dns_names(fresh_board) == BOARD_NAMES | {"dgtcentaur.lan"}
        assert manager.leaf_names() == BOARD_NAMES | {"dgtcentaur.lan"}
        assert manager.router_suffix() == "lan"
        assert key.read_bytes() == old_key
        assert not (fresh_board / tls.TLS_REQUEST_FILENAME).exists()

    def test_a_saved_suffix_does_not_reissue_on_later_runs(self, fresh_board):
        """With the suffix saved, the next boot keeps the same leaf.

        Why: clients pin the leaf; a run that forgot the suffix would drop the
        name, and one that reissued anyway would make every device reinstall.
        Failure: ``regenerated`` is True or the certificate bytes change.
        """
        tls.request_router_suffix(fresh_board, "lan")
        cert, _, _ = tls.ensure_certificates(fresh_board)
        issued = cert.read_bytes()

        _, _, regenerated = tls.ensure_certificates(fresh_board)

        assert regenerated is False
        assert cert.read_bytes() == issued

    def test_clearing_the_suffix_removes_the_router_name(self, fresh_board):
        """An empty suffix request returns the leaf to the board names alone.

        Why: a board moved to a network without router names must be able to
        drop a name it no longer answers to. Failure: the old name stays in
        the leaf or the setting is still reported.
        """
        tls.request_router_suffix(fresh_board, "lan")
        tls.ensure_certificates(fresh_board)

        tls.request_router_suffix(fresh_board, "")
        tls.ensure_certificates(fresh_board)

        assert _leaf_dns_names(fresh_board) == BOARD_NAMES
        assert CertManager(fresh_board).router_suffix() == ""

    def test_the_router_name_follows_a_rename(self, fresh_board, monkeypatch):
        """After a rename the leaf covers ``<new hostname>.<suffix>``.

        Why: the router registers the board under its current hostname, so a
        router name for the old hostname would not reach the board. Failure:
        the leaf keeps ``dgtcentaur.lan`` or loses the router name.
        """
        tls.request_router_suffix(fresh_board, "lan")
        tls.ensure_certificates(fresh_board)
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "renamedboard"
        )

        tls.ensure_certificates(fresh_board)

        assert _leaf_dns_names(fresh_board) == {
            "renamedboard",
            "renamedboard.local",
            "renamedboard.lan",
        }

    @pytest.mark.parametrize(
        "payload",
        [
            {"action": "set_router_suffix", "router_suffix": "home.local"},
            {"action": "set_router_suffix", "router_suffix": "192.168.1.1"},
            {"action": "set_router_suffix", "router_suffix": "bad name"},
            {"action": "set_router_suffix", "router_suffix": 7},
            {"action": "set_router_suffix"},
        ],
        ids=["mdns-domain", "ip-address", "space", "not-a-string", "missing"],
    )
    def test_an_invalid_suffix_request_changes_nothing(self, fresh_board, payload):
        """A suffix request the rules refuse is removed and the leaf is untouched.

        Why: the request file is written by the unprivileged config owner and
        read by root; a value the web would reject must not reach the
        certificate, and must not make the oneshot fail (nginx would keep a
        stale link). The saved file is checked directly because reads parse
        it again and would hide a refused value written there. Failure: an
        exception, a changed leaf, a saved suffix file, or the request file
        still present.
        """
        cert, _key = tls.get_server_cert_paths(fresh_board)
        before = cert.read_bytes()
        (fresh_board / tls.TLS_REQUEST_FILENAME).write_text(json.dumps(payload))

        tls.ensure_certificates(fresh_board)

        assert cert.read_bytes() == before
        assert not (fresh_board / tls.SSL_DIR_NAME / tls.ROUTER_SUFFIX_FILENAME).exists()
        assert CertManager(fresh_board).router_suffix() == ""
        assert not (fresh_board / tls.TLS_REQUEST_FILENAME).exists()

    @pytest.mark.parametrize("content", ["home.local\n", "bad name\n", "x" * 300])
    def test_an_unusable_saved_suffix_is_ignored(self, fresh_board, content):
        """A saved suffix the rules refuse is treated as unset, so the oneshot still runs.

        Why: the saved value is the only input the leaf's names read on every
        boot; a hand-edited or corrupted file must not stop certificate
        issuance or put a refused name in the leaf. Failure: an exception from
        the oneshot or the web state, or an extra name in the leaf.
        """
        ssl_dir = fresh_board / tls.SSL_DIR_NAME
        (ssl_dir / tls.ROUTER_SUFFIX_FILENAME).write_text(content)

        tls.ensure_certificates(fresh_board)

        assert _leaf_dns_names(fresh_board) == BOARD_NAMES
        assert CertManager(fresh_board).router_suffix() == ""

    def test_a_suffix_request_is_written_whole(self, tmp_path):
        """request_router_suffix leaves exactly one complete JSON file naming the suffix.

        Why: the path unit starts the oneshot as soon as the file appears; a
        half-written file would be discarded. Failure: a temporary file left
        beside it, or content without the action or the suffix.
        """
        tls.request_router_suffix(tmp_path, "fritz.box")

        assert [p.name for p in tmp_path.iterdir()] == [tls.TLS_REQUEST_FILENAME]
        assert json.loads((tmp_path / tls.TLS_REQUEST_FILENAME).read_text()) == {
            "action": "set_router_suffix",
            "router_suffix": "fritz.box",
        }


class TestReissue:
    def test_reissue_replaces_the_key_and_the_certificate(self, fresh_board):
        """A reissue request issues a new leaf for the same names under a new key.

        Why: rotating is for a board whose key may have been copied; a new
        certificate on the old key would leave a copied key valid on every
        device that installs it. Failure: the key or fingerprint is unchanged,
        the names change, or the request file stays.
        """
        _cert, key = tls.get_server_cert_paths(fresh_board)
        old_key = key.read_bytes()
        old_fingerprint = _fingerprint(fresh_board)

        tls.request_tls_change(fresh_board, tls.TlsChange.REISSUE)
        _, _, regenerated = tls.ensure_certificates(fresh_board)

        assert regenerated is True
        assert key.read_bytes() != old_key
        assert _fingerprint(fresh_board) != old_fingerprint
        assert _leaf_dns_names(fresh_board) == BOARD_NAMES
        assert _served(fresh_board / tls.SSL_DIR_NAME) == LEAF_FILES
        assert not (fresh_board / tls.TLS_REQUEST_FILENAME).exists()

    def test_reissue_keeps_the_router_suffix(self, fresh_board):
        """A reissue on a board with a suffix keeps the router name.

        Why: rotation changes the key, not which names the board answers to.
        Failure: the router name is dropped from the new leaf.
        """
        tls.request_router_suffix(fresh_board, "lan")
        tls.ensure_certificates(fresh_board)

        tls.request_tls_change(fresh_board, tls.TlsChange.REISSUE)
        tls.ensure_certificates(fresh_board)

        assert _leaf_dns_names(fresh_board) == BOARD_NAMES | {"dgtcentaur.lan"}
