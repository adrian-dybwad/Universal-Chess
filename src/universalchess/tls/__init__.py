# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""TLS certificate management for Universal Chess.

Each board serves one self-signed ``CA:FALSE`` leaf that clients install and
pin. There is no certificate authority: earlier releases kept a mkcert CA key
on the device, which could sign a certificate for any domain every trusting
client would accept. nginx terminates TLS using the ``served.pem`` /
``served-key.pem`` links under ``<config_dir>/ssl/``, which point at the leaf
(``server.pem`` / ``server-key.pem``), or at the old-root-signed probe while an
upgraded board bridges (see :mod:`.manager`).

On upgrade from the CA era the root is deleted after a trust-check probe is
signed, and clients that still trust the old root are warned via the install
and cleanup pages.
"""

import logging
from pathlib import Path

from cryptography import x509

from universalchess.connectivity.mdns import MDNS_SUFFIX, current_mdns_name, short_hostname

from .change_request import (
    TLS_REQUEST_FILENAME,
    TlsChange,
    request_router_suffix,
    request_tls_change,
)
from .cleanup import CleanupStep, Platform, PlatformGuide, build_cleanup_guides
from .legacy import LegacyCaRecord
from .manager import (
    MARKER_FILENAME,
    SERVED_CERT_FILENAME,
    SERVED_KEY_FILENAME,
    SERVER_CERT_FILENAME,
    SERVER_KEY_FILENAME,
    SIGNER_VERSION,
    SSL_DIR_NAME,
    CertManager,
    CertState,
)
from .mobileconfig import generate_mobileconfig
from .probe_server import (
    DEFAULT_PROBE_PORT,
    is_probe_listening,
    probe_url_for,
    start_legacy_probe_server,
    stop_legacy_probe_server,
)
from .readiness import READY_PATH, READY_PORT, ready_url_for
from .router_suffix import (
    ROUTER_SUFFIX_FILENAME,
    InvalidRouterSuffixError,
    parse_router_suffix,
    suggested_router_suffix,
)

logger = logging.getLogger(__name__)

# Historical names kept so packaging/docs that mention the old CA layout still
# resolve when searching the tree; the files are deleted on upgrade.
CA_CERT_FILENAME = "rootCA.pem"
CA_KEY_FILENAME = "rootCA-key.pem"

__all__ = [
    "CA_CERT_FILENAME",
    "CA_KEY_FILENAME",
    "DEFAULT_PROBE_PORT",
    "MARKER_FILENAME",
    "MDNS_SUFFIX",
    "READY_PATH",
    "READY_PORT",
    "ROUTER_SUFFIX_FILENAME",
    "SERVED_CERT_FILENAME",
    "SERVED_KEY_FILENAME",
    "SERVER_CERT_FILENAME",
    "SERVER_KEY_FILENAME",
    "SIGNER_VERSION",
    "SSL_DIR_NAME",
    "TLS_REQUEST_FILENAME",
    "CertManager",
    "CertState",
    "CleanupStep",
    "InvalidRouterSuffixError",
    "LegacyCaRecord",
    "Platform",
    "PlatformGuide",
    "TlsChange",
    "build_cleanup_guides",
    "certificate_covers_current_hostname",
    "certificate_dns_names",
    "current_mdns_name",
    "ensure_certificates",
    "generate_mobileconfig",
    "get_server_cert_paths",
    "get_trust_anchor_path",
    "is_probe_listening",
    "parse_router_suffix",
    "probe_url_for",
    "ready_url_for",
    "request_router_suffix",
    "request_tls_change",
    "short_hostname",
    "start_legacy_probe_server",
    "stop_legacy_probe_server",
    "suggested_router_suffix",
]


def get_server_cert_paths(config_dir: Path) -> tuple[Path, Path]:
    """Return ``(cert_path, key_path)`` for the server certificate."""
    ssl_dir = Path(config_dir) / SSL_DIR_NAME
    return ssl_dir / SERVER_CERT_FILENAME, ssl_dir / SERVER_KEY_FILENAME


def get_trust_anchor_path(config_dir: Path) -> Path:
    """Return the path to the PEM clients install (the served leaf)."""
    return get_server_cert_paths(config_dir)[0]


# Backward-compatible alias used by older call sites / tests that asked for the CA.
get_ca_cert_path = get_trust_anchor_path


def certificate_dns_names(cert_path: Path) -> set[str]:
    """Return the set of SAN DNS names in ``cert_path``."""
    if not cert_path.exists():
        return set()
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (OSError, ValueError, x509.ExtensionNotFound):
        logger.warning("TLS: could not read SAN from %s; treating as stale", cert_path)
        return set()
    return set(san.get_values_for_type(x509.DNSName))


def certificate_covers_current_hostname(cert_path: Path) -> bool:
    """Return whether ``cert_path`` covers the current ``<hostname>.local``."""
    return current_mdns_name() in certificate_dns_names(cert_path)


def ensure_certificates(config_dir: Path, *, force: bool = False) -> tuple:
    """Ensure a hostname-matching self-signed leaf exists.

    When ``force`` is set the signer marker is cleared so the leaf is
    reissued. Returns ``(server_cert_path, server_key_path, regenerated)``.
    """
    config_dir = Path(config_dir)
    manager = CertManager(config_dir)
    if force:
        marker = config_dir / SSL_DIR_NAME / MARKER_FILENAME
        marker.unlink(missing_ok=True)
        cert_path, key_path = get_server_cert_paths(config_dir)
        cert_path.unlink(missing_ok=True)
        # Keep the key so a forced rotate can keep the same keypair when only
        # the cert file was deleted; deleting the key forces a full re-key.
        key_path.unlink(missing_ok=True)
    return manager.ensure_server_cert()
