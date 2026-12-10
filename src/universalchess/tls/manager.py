# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Own the device leaf certificate and retire the legacy mkcert CA.

Bridge: a board that had the mkcert root keeps serving, on 443, the probe
certificate that root signed, until the owner switches. Browsers that trust
only the old root reject the new leaf during the handshake, so no page, header
or service-worker update from the board can reach them; the bridge keeps them
connected while the banner guides installing the new leaf. nginx loads the
``served`` links, which point at the probe files during the bridge and at the
leaf otherwise. The bridge ends when the owner switches, when the probe
expires, or when a rename leaves the probe's names behind; the probe itself is
kept until it expires, so the trust check keeps warning.

Owner changes: a router DNS suffix (see :mod:`.router_suffix`) adds
``<hostname>.<suffix>`` to the leaf with the same key, and a reissue replaces
the key and the leaf. Both are refused while the bridge is active.
"""

import dataclasses
import datetime
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from universalchess.connectivity.mdns import short_hostname

from . import legacy
from .change_request import TlsChange, TlsRequest, take_tls_change
from .hosts import in_display_order
from .keys import load_or_create_private_key
from .leaf import issue_self_signed_leaf, leaf_san
from .legacy import (
    LEGACY_CA_CERT_FILENAME,
    LEGACY_CA_KEY_FILENAME,
    LEGACY_CA_RECORD_FILENAME,
    LEGACY_PROBE_CERT_FILENAME,
    LEGACY_PROBE_KEY_FILENAME,
    LegacyCaRecord,
    LegacyCaRemoval,
)
from .router_suffix import (
    ROUTER_SUFFIX_FILENAME,
    InvalidRouterSuffixError,
    load_router_suffix,
    parse_router_suffix,
    save_router_suffix,
)

logger = logging.getLogger(__name__)

SSL_DIR_NAME = "ssl"
SERVER_CERT_FILENAME = "server.pem"
SERVER_KEY_FILENAME = "server-key.pem"
SERVED_CERT_FILENAME = "served.pem"
SERVED_KEY_FILENAME = "served-key.pem"

# How each bridge change updates the stored removal.
_BRIDGE_CHANGE_FIELDS: dict[TlsChange, dict[str, bool]] = {
    TlsChange.END_BRIDGE: {"bridge_ended": True},
    TlsChange.RESUME_BRIDGE: {"bridge_ended": False},
}
# Changes that replace the leaf. Refused during the bridge: browsers that trust
# only the old root reach the board through the probe, which covers exactly the
# leaf's names, and are being told to install the current leaf.
_CERTIFICATE_CHANGES = frozenset({TlsChange.SET_ROUTER_SUFFIX, TlsChange.REISSUE})
SIGNER_VERSION = "self-signed-leaf-v3"
MARKER_FILENAME = ".signer-version"


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _common_name(cert: x509.Certificate) -> str | None:
    names = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return str(names[0].value) if names else None


@dataclass(frozen=True)
class CertState:
    """Trust status surfaced to the UI."""

    present: bool
    hostname: str
    # The name trust lists show for the leaf, so a page can say which entry to keep.
    leaf_common_name: str | None
    trust_anchor_sha256: str | None
    not_after: datetime.datetime | None
    removed_legacy_ca: LegacyCaRecord | None
    legacy_probe_not_after: datetime.datetime | None
    bridge_active: bool
    # The owner switched, and a switch back would serve the probe again.
    bridge_resumable: bool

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
        clock: Callable[[], datetime.datetime] = _utc_now,
    ) -> None:
        self._config_dir = Path(config_dir)
        self._hostname = hostname if hostname is not None else short_hostname()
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

        request = take_tls_change(self._config_dir)
        self._apply_certificate_change(request, now)
        cert_path, key_path = self._paths()
        regenerated = False
        if not self._leaf_is_current(cert_path, key_path, now):
            self._issue_leaf(cert_path, key_path, now)
            regenerated = True
        self._write_marker()
        self._apply_bridge_change(request)
        self._link_served(bridge=self._bridge_active(now))
        self._delete_all_except(self._owned_filenames())
        return cert_path, key_path, regenerated

    def state(self) -> CertState:
        """Report the served certificate and any removed legacy root."""
        now = self._clock()
        cert = self._served_certificate()
        removal = legacy.load_record(self._ssl_dir())
        probe = legacy.load_probe(self._ssl_dir(), now) if removal else None
        return CertState(
            present=cert is not None and self._paths()[1].exists(),
            hostname=self._hostname,
            leaf_common_name=_common_name(cert) if cert else None,
            trust_anchor_sha256=(cert.fingerprint(hashes.SHA256()).hex() if cert else None),
            not_after=cert.not_valid_after_utc if cert else None,
            removed_legacy_ca=removal.record if removal else None,
            legacy_probe_not_after=probe.not_valid_after_utc if probe else None,
            bridge_active=self._bridge_active(now),
            bridge_resumable=self._bridge_resumable(now),
        )

    def router_suffix(self) -> str:
        """Return the router DNS suffix the leaf adds, or ``""`` when none is set.

        See :mod:`.router_suffix`.
        """
        return load_router_suffix(self._ssl_dir(), self._hostname)

    def leaf_names(self) -> frozenset[str]:
        """The DNS names and IP addresses the new leaf covers."""
        san = self._san()
        dns = san.get_values_for_type(x509.DNSName)
        ips = (str(ip) for ip in san.get_values_for_type(x509.IPAddress))
        return frozenset((*dns, *ips))

    def leaf_names_in_display_order(self) -> list[str]:
        """Return the leaf's names in the order a user reads them.

        See :func:`.hosts.in_display_order`.
        """
        return in_display_order(self.leaf_names())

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
        return {
            cert_path.name,
            key_path.name,
            SERVED_CERT_FILENAME,
            SERVED_KEY_FILENAME,
            MARKER_FILENAME,
            ROUTER_SUFFIX_FILENAME,
        } | self._legacy_filenames()

    def _apply_certificate_change(self, request: TlsRequest | None, now: datetime.datetime) -> None:
        """Save a requested router suffix, or delete the key and leaf for a reissue.

        Runs before the leaf check, which then issues the leaf the change calls for.
        """
        if request is None or request.change not in _CERTIFICATE_CHANGES:
            return
        if self._bridge_active(now):
            logger.warning("TLS: refused %s: the bridge is active", request.change.value)
            return
        if request.change is TlsChange.REISSUE:
            for path in self._paths():
                path.unlink(missing_ok=True)
            logger.warning("TLS: reissue requested; replacing the key and leaf")
            return
        try:
            suffix = parse_router_suffix(request.router_suffix, self._hostname)
        except InvalidRouterSuffixError as exc:
            logger.warning("TLS: discarded router suffix request: %s", exc)
            return
        save_router_suffix(self._ssl_dir(), suffix)
        logger.warning("TLS: router suffix set to %r", suffix)

    def _apply_bridge_change(self, request: TlsRequest | None) -> None:
        if request is None or request.change not in _BRIDGE_CHANGE_FIELDS:
            return
        change = request.change
        ssl_dir = self._ssl_dir()
        removal = legacy.load_record(ssl_dir)
        if removal is None:
            logger.info("TLS: ignored %s: no legacy root was removed", change.value)
            return
        legacy.save_record(ssl_dir, dataclasses.replace(removal, **_BRIDGE_CHANGE_FIELDS[change]))
        logger.warning("TLS: applied %s", change.value)

    def _bridge_active(self, now: datetime.datetime) -> bool:
        removal = legacy.load_record(self._ssl_dir())
        return removal is not None and not removal.bridge_ended and self._bridge_possible(now)

    def _bridge_resumable(self, now: datetime.datetime) -> bool:
        removal = legacy.load_record(self._ssl_dir())
        return removal is not None and removal.bridge_ended and self._bridge_possible(now)

    def _bridge_possible(self, now: datetime.datetime) -> bool:
        """True when the probe is valid and covers exactly the names the leaf covers."""
        probe = legacy.load_probe(self._ssl_dir(), now)
        if probe is None:
            return False
        san = probe.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return set(san) == set(self._san())

    def _link_served(self, *, bridge: bool) -> None:
        """Point the served links nginx loads at the probe (bridge) or the leaf.

        Each link is replaced by renaming a new link over it, so nginx never
        reads a missing path if it reloads in between.
        """
        ssl_dir = self._ssl_dir()
        if bridge:
            targets = (LEGACY_PROBE_CERT_FILENAME, LEGACY_PROBE_KEY_FILENAME)
        else:
            targets = (SERVER_CERT_FILENAME, SERVER_KEY_FILENAME)
        for link_name, target in zip(
            (SERVED_CERT_FILENAME, SERVED_KEY_FILENAME), targets, strict=True
        ):
            link = ssl_dir / link_name
            if link.is_symlink() and os.readlink(link) == target:
                continue
            staged = ssl_dir / f".{link_name}.tmp"
            staged.unlink(missing_ok=True)
            os.symlink(target, staged)
            os.replace(staged, link)
            logger.warning("TLS: %s now serves %s", link_name, target)

    def _retire_legacy_root(self, now: datetime.datetime) -> None:
        ssl_dir = self._ssl_dir()
        root = legacy.read_legacy_root(ssl_dir)
        if legacy.load_record(ssl_dir) is None:
            legacy.save_record(
                ssl_dir,
                LegacyCaRemoval(record=root.record, bridge_ended=False),
            )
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
        return leaf_san(self._hostname, self._extra_names())

    def _extra_names(self) -> tuple[str, ...]:
        suffix = self.router_suffix()
        return (f"{self._hostname}.{suffix}",) if suffix else ()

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
            served = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        except x509.ExtensionNotFound:
            return False
        return set(served) == set(self._san())

    def _issue_leaf(self, cert_path: Path, key_path: Path, now: datetime.datetime) -> None:
        key = load_or_create_private_key(key_path)
        leaf = issue_self_signed_leaf(key, self._hostname, self._extra_names(), now=now)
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
