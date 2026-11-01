"""Own the device leaf certificate and retire the legacy mkcert CA."""

from __future__ import annotations

import datetime
import logging
import os
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from . import legacy
from .keys import load_or_create_private_key
from .leaf import issue_self_signed_leaf, leaf_san
from .legacy import (
    LEGACY_CA_CERT_FILENAME,
    LEGACY_CA_KEY_FILENAME,
    LEGACY_CA_RECORD_FILENAME,
    LEGACY_PROBE_CERT_FILENAME,
    LEGACY_PROBE_KEY_FILENAME,
    LegacyCaRecord,
)

logger = logging.getLogger(__name__)

SSL_DIR_NAME = "ssl"
SERVER_CERT_FILENAME = "server.pem"
SERVER_KEY_FILENAME = "server-key.pem"
SIGNER_VERSION = "self-signed-leaf-v3"
MARKER_FILENAME = ".signer-version"
MDNS_SUFFIX = ".local"

# Extra names every board leaf covers besides the short hostname / .local pair.
DEFAULT_EXTRA_NAMES: tuple[str, ...] = ("localhost", "127.0.0.1")


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def short_hostname() -> str:
    """Return the device's short hostname (first label of ``gethostname``)."""
    raw = (socket.gethostname() or "").strip()
    short = raw.split(".")[0] if raw else ""
    return short or "localhost"


def current_mdns_name() -> str:
    """Return the device's primary mDNS name (``<short-hostname>.local``)."""
    return f"{short_hostname()}{MDNS_SUFFIX}"


@dataclass(frozen=True)
class CertState:
    """Trust status surfaced to the UI."""

    present: bool
    hostname: str
    trust_anchor_sha256: str | None
    not_after: datetime.datetime | None
    removed_legacy_ca: LegacyCaRecord | None
    legacy_probe_not_after: datetime.datetime | None
    legacy_notice_dismissed: bool

    @property
    def trust_anchor_sha256_display(self) -> str | None:
        if self.trust_anchor_sha256 is None:
            return None
        return legacy.colon_fingerprint(self.trust_anchor_sha256)


class CertManager:
    """Own the device key, its self-signed leaf, and the ``ssl/`` directory."""

    def __init__(
        self,
        config_dir: Path,
        *,
        hostname: str | None = None,
        extra_names: Sequence[str] = DEFAULT_EXTRA_NAMES,
        clock: Callable[[], datetime.datetime] = _utc_now,
    ) -> None:
        self._config_dir = Path(config_dir)
        self._hostname = hostname if hostname is not None else short_hostname()
        self._extra_names = tuple(extra_names)
        self._clock = clock

    def ensure_server_cert(self) -> tuple[Path, Path, bool]:
        """Make ``ssl/`` hold a valid leaf for the configured names and nothing else.

        Returns ``(cert_path, key_path, regenerated)``.
        """
        now = self._clock()
        ssl_dir = self._ssl_dir()
        ssl_dir.mkdir(parents=True, exist_ok=True)
        upgrading = self._read_marker() != SIGNER_VERSION

        if legacy.has_legacy_ca_files(ssl_dir):
            self._retire_legacy_root(now)
        if upgrading:
            self._delete_all_except(self._legacy_filenames())
        if legacy.load_probe(ssl_dir, now) is None:
            legacy.delete_probe(ssl_dir)
        else:
            # Heal root-owned probe keys from earlier oneshots so the web
            # process can start the trust-check listener.
            legacy.reown_probe_to_config_owner(ssl_dir)

        cert_path, key_path = self._paths()
        regenerated = False
        if not self._leaf_is_current(cert_path, key_path, now):
            self._issue_leaf(cert_path, key_path, now)
            regenerated = True
        self._write_marker()
        self._delete_all_except(self._owned_filenames())
        return cert_path, key_path, regenerated

    def state(self) -> CertState:
        """Report the served certificate and any removed legacy root."""
        now = self._clock()
        cert = self._served_certificate()
        loaded = legacy.load_record(self._ssl_dir())
        probe = legacy.load_probe(self._ssl_dir(), now) if loaded else None
        return CertState(
            present=cert is not None and self._paths()[1].exists(),
            hostname=self._hostname,
            trust_anchor_sha256=(
                cert.fingerprint(hashes.SHA256()).hex() if cert else None
            ),
            not_after=cert.not_valid_after_utc if cert else None,
            removed_legacy_ca=loaded[0] if loaded else None,
            legacy_probe_not_after=probe.not_valid_after_utc if probe else None,
            legacy_notice_dismissed=loaded[1] if loaded else False,
        )

    def dismiss_legacy_notice(self) -> None:
        """Persist dismissal of the general removal notice."""
        loaded = legacy.load_record(self._ssl_dir())
        if loaded is None:
            raise LookupError("no removed legacy root to dismiss a notice for")
        legacy.save_record(self._ssl_dir(), loaded[0], notice_dismissed=True)

    def trust_anchor_path(self) -> Path:
        """Path to the PEM clients install (the served leaf)."""
        return self._paths()[0]

    def trust_anchor_pem(self) -> str | None:
        path = self.trust_anchor_path()
        return path.read_text() if path.exists() else None

    def trust_anchor_der(self) -> bytes | None:
        cert = self._served_certificate()
        return cert.public_bytes(serialization.Encoding.DER) if cert else None

    def legacy_probe_paths(self) -> tuple[Path, Path] | None:
        """Return probe cert/key paths when a live probe exists."""
        ssl_dir = self._ssl_dir()
        if legacy.load_probe(ssl_dir, self._clock()) is None:
            return None
        return (
            ssl_dir / LEGACY_PROBE_CERT_FILENAME,
            ssl_dir / LEGACY_PROBE_KEY_FILENAME,
        )

    def legacy_probe_names(self) -> frozenset[str]:
        probe = legacy.load_probe(self._ssl_dir(), self._clock())
        if probe is None:
            return frozenset()
        san = probe.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        dns = san.get_values_for_type(x509.DNSName)
        ips = (str(ip) for ip in san.get_values_for_type(x509.IPAddress))
        return frozenset((*dns, *ips))

    def _ssl_dir(self) -> Path:
        return self._config_dir / SSL_DIR_NAME

    def _paths(self) -> tuple[Path, Path]:
        ssl_dir = self._ssl_dir()
        return ssl_dir / SERVER_CERT_FILENAME, ssl_dir / SERVER_KEY_FILENAME

    def _legacy_filenames(self) -> set[str]:
        return {
            LEGACY_CA_RECORD_FILENAME,
            LEGACY_PROBE_CERT_FILENAME,
            LEGACY_PROBE_KEY_FILENAME,
        }

    def _owned_filenames(self) -> set[str]:
        cert_path, key_path = self._paths()
        return {cert_path.name, key_path.name, MARKER_FILENAME} | self._legacy_filenames()

    def _retire_legacy_root(self, now: datetime.datetime) -> None:
        ssl_dir = self._ssl_dir()
        root = legacy.read_legacy_root(ssl_dir)
        if legacy.load_record(ssl_dir) is None:
            legacy.save_record(ssl_dir, root.record, notice_dismissed=False)
            if root.can_sign_probe(now):
                legacy.write_probe(ssl_dir, root, self._san(), now=now)
            logger.warning(
                "TLS: removed legacy CA (cn=%s sha256=%s probe=%s)",
                root.record.common_name,
                root.record.sha256,
                root.can_sign_probe(now),
            )
        else:
            logger.warning(
                "TLS: removed additional legacy CA files (cn=%s sha256=%s)",
                root.record.common_name,
                root.record.sha256,
            )
        for name in (LEGACY_CA_CERT_FILENAME, LEGACY_CA_KEY_FILENAME):
            (ssl_dir / name).unlink(missing_ok=True)

    def _delete_all_except(self, keep: set[str]) -> None:
        for path in self._ssl_dir().iterdir():
            if path.name not in keep and path.is_file():
                path.unlink()

    def _san(self) -> x509.SubjectAlternativeName:
        return leaf_san(self._hostname, self._extra_names)

    def _served_certificate(self) -> x509.Certificate | None:
        cert_path, _ = self._paths()
        if not cert_path.exists():
            return None
        try:
            return x509.load_pem_x509_certificate(cert_path.read_bytes())
        except ValueError:
            return None

    def _leaf_is_current(self, cert_path: Path, key_path: Path, now: datetime.datetime) -> bool:
        if not (cert_path.exists() and key_path.exists()):
            return False
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        except ValueError:
            logger.warning("TLS: leaf unreadable at %s; reissuing", cert_path)
            return False
        key = load_or_create_private_key(key_path)
        if cert.public_key().public_numbers() != key.public_key().public_numbers():
            return False
        if now >= cert.not_valid_after_utc:
            return False
        try:
            served = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
        except x509.ExtensionNotFound:
            return False
        return set(served) == set(self._san())

    def _issue_leaf(self, cert_path: Path, key_path: Path, now: datetime.datetime) -> None:
        key = load_or_create_private_key(key_path)
        leaf = issue_self_signed_leaf(
            key, self._hostname, self._extra_names, now=now
        )
        cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        os.chmod(cert_path, 0o644)
        logger.info(
            "TLS: leaf issued hostname=%s sha256=%s not_after=%s",
            self._hostname,
            leaf.fingerprint(hashes.SHA256()).hex(),
            leaf.not_valid_after_utc.isoformat(),
        )

    def _marker_path(self) -> Path:
        return self._ssl_dir() / MARKER_FILENAME

    def _read_marker(self) -> str | None:
        marker = self._marker_path()
        return marker.read_text().strip() if marker.is_file() else None

    def _write_marker(self) -> None:
        self._marker_path().write_text(SIGNER_VERSION)
