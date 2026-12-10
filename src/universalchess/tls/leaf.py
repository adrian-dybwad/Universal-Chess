# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Self-signed CA:FALSE server leaf — the device's TLS identity.

Clients install and pin exactly this certificate. It has no CA bit and no
keyCertSign, so a stolen device key can impersonate only the names in its
SAN — names the attacker already controls by controlling the device — and
cannot vouch for any other site. This replaces the earlier on-device mkcert
CA, whose key could sign a certificate for any domain every trusting client
would accept.
"""

import datetime
import ipaddress
import re
from collections.abc import Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.types import (
    CertificateIssuerPrivateKeyTypes,
    CertificatePublicKeyTypes,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

# Apple platforms reject TLS server certificates whose TOTAL validity
# exceeds 825 days, even under privately installed roots. The clock-skew
# backdate is part of that total, so not_after is computed from not_before.
LEAF_VALIDITY = datetime.timedelta(days=825)
CLOCK_SKEW = datetime.timedelta(minutes=5)

_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DNS_NAME_RE = re.compile(rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*")
_MAX_DNS_NAME_LENGTH = 253


def leaf_san(hostname: str, extra_names: Sequence[str] = ()) -> x509.SubjectAlternativeName:
    """Return the SAN for ``hostname`` plus ``extra_names``, deduplicated.

    Only configured names are accepted — nothing is detected at runtime —
    because every SAN entry is a name a stolen key can impersonate and any
    runtime-derived entry would change the pinned certificate behind the
    operator's back. The board's leaf passes no extra names: ``localhost``
    and ``127.0.0.1`` would let the key pose as a service on the loopback of
    every device that installed it, and no client reaches the board by them.
    """
    _require_valid_name(hostname)
    entries: list[x509.GeneralName] = _san_for_hostname(hostname)
    for name in extra_names:
        _require_valid_name(name)
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            entries.append(x509.DNSName(name))

    unique: list[x509.GeneralName] = []
    for entry in entries:
        if entry not in unique:
            unique.append(entry)
    return x509.SubjectAlternativeName(unique)


def _san_for_hostname(hostname: str) -> list[x509.GeneralName]:
    try:
        return [x509.IPAddress(ipaddress.ip_address(hostname))]
    except ValueError:
        entries: list[x509.GeneralName] = [x509.DNSName(hostname)]
        if "." not in hostname:
            entries.append(x509.DNSName(f"{hostname}.local"))
        return entries


def is_ip_address(name: str) -> bool:
    """Return whether ``name`` is an IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def is_valid_dns_name(name: str) -> bool:
    """Return whether ``name`` is a DNS name of at most 253 characters with valid labels."""
    return len(name) <= _MAX_DNS_NAME_LENGTH and _DNS_NAME_RE.fullmatch(name) is not None


class InvalidCertificateNameError(ValueError):
    """A name -- the hostname or a configured extra -- no certificate can carry."""


def _require_valid_name(name: str) -> None:
    if not (is_ip_address(name) or is_valid_dns_name(name)):
        raise InvalidCertificateNameError(f"invalid certificate name: {name!r}")


def issue_self_signed_leaf(
    key: rsa.RSAPrivateKey,
    hostname: str,
    extra_names: Sequence[str] = (),
    *,
    now: datetime.datetime,
) -> x509.Certificate:
    """Issue the device's self-signed server certificate."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    return _sign_leaf(
        subject=name,
        issuer=name,
        subject_public_key=key.public_key(),
        san=leaf_san(hostname, extra_names),
        authority_key_id=x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
        not_before=now - CLOCK_SKEW,
        not_after=now - CLOCK_SKEW + LEAF_VALIDITY,
        signing_key=key,
    )


def issue_leaf_signed_by(
    issuer_cert: x509.Certificate,
    issuer_key: CertificateIssuerPrivateKeyTypes,
    subject_key: rsa.RSAPrivateKey,
    san: x509.SubjectAlternativeName,
    *,
    now: datetime.datetime,
) -> x509.Certificate:
    """Issue a leaf for ``subject_key`` signed by an existing root (legacy probe)."""
    common_name = next(iter(san.get_values_for_type(x509.DNSName)), None)
    if common_name is None:
        raise ValueError("leaf SAN must contain at least one DNS name")
    not_before = now - CLOCK_SKEW
    return _sign_leaf(
        subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]),
        issuer=issuer_cert.subject,
        subject_public_key=subject_key.public_key(),
        san=san,
        authority_key_id=_authority_key_id_for(issuer_cert),
        not_before=not_before,
        not_after=min(not_before + LEAF_VALIDITY, issuer_cert.not_valid_after_utc),
        signing_key=issuer_key,
    )


def _authority_key_id_for(issuer_cert: x509.Certificate) -> x509.AuthorityKeyIdentifier:
    try:
        issuer_ski = issuer_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    except x509.ExtensionNotFound:
        return x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_cert.public_key())
    return x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(issuer_ski)


def _sign_leaf(
    *,
    subject: x509.Name,
    issuer: x509.Name,
    subject_public_key: CertificatePublicKeyTypes,
    san: x509.SubjectAlternativeName,
    authority_key_id: x509.AuthorityKeyIdentifier,
    not_before: datetime.datetime,
    not_after: datetime.datetime,
    signing_key: CertificateIssuerPrivateKeyTypes,
) -> x509.Certificate:
    """Apply the single server-leaf profile shared by every issued cert."""
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(subject_public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=isinstance(subject_public_key, rsa.RSAPublicKey),
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(san, critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(subject_public_key), critical=False
        )
        .add_extension(authority_key_id, critical=False)
        .sign(signing_key, hashes.SHA256())
    )
