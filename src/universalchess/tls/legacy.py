# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Retiring the on-device CA from earlier Universal Chess releases.

mkcert-era boards kept a root CA and its private key on the device. That key
could sign a certificate for any domain accepted by every client that
installed the root. Upgrading removes it, and everything it issued, from the
device.

Deleting the files does not remove the root from client trust stores, so the
upgrade also keeps a ``LegacyCaRecord`` (public fingerprints for cleanup
guidance) and a trust-check probe leaf signed by the old root just before its
key is deleted.
"""

import datetime
import json
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.types import CertificateIssuerPrivateKeyTypes
from cryptography.x509.oid import NameOID

from .keys import generate_private_key
from .leaf import issue_leaf_signed_by

LEGACY_CA_CERT_FILENAME = "rootCA.pem"
LEGACY_CA_KEY_FILENAME = "rootCA-key.pem"
LEGACY_CA_RECORD_FILENAME = "legacy-ca-removed.json"
LEGACY_PROBE_CERT_FILENAME = "legacy-ca-probe.pem"
LEGACY_PROBE_KEY_FILENAME = "legacy-ca-probe-key.pem"


@dataclass(frozen=True)
class LegacyCaRecord:
    """The removed root, as users need it to find and remove it."""

    common_name: str | None
    sha256: str | None
    sha1: str | None

    @property
    def sha256_display(self) -> str | None:
        """SHA-256 as upper-case colon-separated pairs, as OS dialogs show it."""
        return colon_fingerprint(self.sha256) if self.sha256 else None


def colon_fingerprint(hex_digest: str) -> str:
    """Format a hex digest as ``AB:CD:...``."""
    upper = hex_digest.upper()
    return ":".join(upper[i : i + 2] for i in range(0, len(upper), 2))


@dataclass(frozen=True)
class LegacyRoot:
    """What could be read from the on-disk legacy root before deletion."""

    record: LegacyCaRecord
    certificate: x509.Certificate | None
    signing_key: CertificateIssuerPrivateKeyTypes | None

    def can_sign_probe(self, now: datetime.datetime) -> bool:
        """True when the root parsed, its key matches, and it has not expired."""
        if self.certificate is None or self.signing_key is None:
            return False
        if now >= self.certificate.not_valid_after_utc:
            return False
        return _spki(self.signing_key.public_key()) == _spki(self.certificate.public_key())


def has_legacy_ca_files(ssl_dir: Path) -> bool:
    return (ssl_dir / LEGACY_CA_CERT_FILENAME).exists() or (
        ssl_dir / LEGACY_CA_KEY_FILENAME
    ).exists()


def read_legacy_root(ssl_dir: Path) -> LegacyRoot:
    """Read the legacy root and key; unreadable parts become None."""
    certificate = _load_certificate(ssl_dir / LEGACY_CA_CERT_FILENAME)
    signing_key = _load_private_key(ssl_dir / LEGACY_CA_KEY_FILENAME)
    if certificate is None:
        record = LegacyCaRecord(common_name=None, sha256=None, sha1=None)
    else:
        names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        record = LegacyCaRecord(
            common_name=str(names[0].value) if names else None,
            sha256=certificate.fingerprint(hashes.SHA256()).hex(),
            sha1=certificate.fingerprint(hashes.SHA1()).hex(),  # noqa: S303  # nosec B303  # nosemgrep: python.cryptography.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1  # the thumbprint Windows certutil and certmgr identify a root by; displayed and matched, never used for integrity
        )
    return LegacyRoot(record=record, certificate=certificate, signing_key=signing_key)


def write_probe(
    ssl_dir: Path,
    root: LegacyRoot,
    san: x509.SubjectAlternativeName,
    *,
    now: datetime.datetime,
) -> None:
    """Sign and store the trust-check probe with a fresh key (mode 0600).

    Ownership follows the config directory (``ssl_dir.parent``), not root.
    The TLS oneshot often runs as root while the probe listener runs inside
    the web process as the config owner; a root-only key makes
    ``load_cert_chain`` fail and the banner never proves trust.
    """
    if not root.can_sign_probe(now):
        raise ValueError("legacy root cannot sign a trust-check probe")
    probe_key = generate_private_key()
    probe = issue_leaf_signed_by(root.certificate, root.signing_key, probe_key, san, now=now)
    key_path = ssl_dir / LEGACY_PROBE_KEY_FILENAME
    cert_path = ssl_dir / LEGACY_PROBE_CERT_FILENAME
    key_path.write_bytes(
        probe_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(probe.public_bytes(serialization.Encoding.PEM))
    reown_probe_to_config_owner(ssl_dir)


def reown_probe_to_config_owner(ssl_dir: Path) -> None:
    """Make probe cert/key owned by whoever owns the config directory.

    Safe no-op when not privileged enough to chown (e.g. unit tests as the
    same user, or a non-root caller). Server leaf keys stay root-owned for
    nginx; only the probe is loaded by the unprivileged web process.
    """
    try:
        owner = ssl_dir.parent.stat()
    except OSError:
        return
    for name in (LEGACY_PROBE_KEY_FILENAME, LEGACY_PROBE_CERT_FILENAME):
        path = ssl_dir / name
        if not path.exists():
            continue
        try:
            os.chown(path, owner.st_uid, owner.st_gid)
        except PermissionError:
            return


def load_probe(ssl_dir: Path, now: datetime.datetime) -> x509.Certificate | None:
    """Return the probe certificate if present and not yet expired."""
    probe = _load_certificate(ssl_dir / LEGACY_PROBE_CERT_FILENAME)
    if probe is None or not (ssl_dir / LEGACY_PROBE_KEY_FILENAME).exists():
        return None
    return probe if now < probe.not_valid_after_utc else None


def delete_probe(ssl_dir: Path) -> None:
    for name in (LEGACY_PROBE_CERT_FILENAME, LEGACY_PROBE_KEY_FILENAME):
        (ssl_dir / name).unlink(missing_ok=True)


@dataclass(frozen=True)
class LegacyCaRemoval:
    """The removed root and the owner's decision about it.

    ``bridge_ended`` is False until the owner switches 443 to the new leaf.
    Records written before the bridge existed have no such key and load as
    False, which starts the bridge on boards that had already switched.
    Records from builds with a board-wide notice dismissal also carry
    ``notice_dismissed``; it is ignored on load and not written back.
    """

    record: LegacyCaRecord
    bridge_ended: bool


def save_record(ssl_dir: Path, removal: LegacyCaRemoval) -> None:
    record = removal.record
    (ssl_dir / LEGACY_CA_RECORD_FILENAME).write_text(
        json.dumps(
            {
                "common_name": record.common_name,
                "sha256": record.sha256,
                "sha1": record.sha1,
                "bridge_ended": removal.bridge_ended,
            }
        )
    )


def load_record(ssl_dir: Path) -> LegacyCaRemoval | None:
    """Return the stored removal, or None when no root was removed."""
    path = ssl_dir / LEGACY_CA_RECORD_FILENAME
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    record = LegacyCaRecord(
        common_name=data["common_name"],
        sha256=data["sha256"],
        sha1=data["sha1"],
    )
    return LegacyCaRemoval(
        record=record,
        bridge_ended=bool(data.get("bridge_ended", False)),
    )


def _spki(public_key) -> bytes:
    return public_key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _load_certificate(path: Path) -> x509.Certificate | None:
    if not path.exists():
        return None
    try:
        return x509.load_pem_x509_certificate(path.read_bytes())
    except ValueError:
        return None


def _load_private_key(path: Path) -> CertificateIssuerPrivateKeyTypes | None:
    if not path.exists():
        return None
    try:
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        return None
