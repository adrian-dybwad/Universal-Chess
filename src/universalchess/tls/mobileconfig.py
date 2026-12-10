# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Apple .mobileconfig carrying the device leaf clients pin."""

import base64
import uuid
from html import escape
from pathlib import Path

from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509 import load_pem_x509_certificate


def generate_mobileconfig(
    cert_path: Path,
    *,
    display_name: str = "Universal Chess",
    identifier_prefix: str = "com.universalchess",
    profile_cert_filename: str = "UniversalChess.cer",
) -> bytes:
    """Build an unsigned Apple profile embedding the served certificate.

    The profile carries exactly the device's own certificate, so trusting it
    pins this board and nothing else.
    """
    if not cert_path.exists():
        raise FileNotFoundError(f"Certificate not found: {cert_path}")

    cert = load_pem_x509_certificate(cert_path.read_bytes())
    cert_der_b64 = base64.b64encode(cert.public_bytes(Encoding.DER)).decode("ascii")
    payload_uuid = str(uuid.uuid4()).upper()
    profile_uuid = str(uuid.uuid4()).upper()
    safe_display = escape(display_name)
    safe_filename = escape(profile_cert_filename)

    profile_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>PayloadContent</key>
    <array>
        <dict>
            <key>PayloadCertificateFileName</key>
            <string>{safe_filename}</string>
            <key>PayloadContent</key>
            <data>{cert_der_b64}</data>
            <key>PayloadDescription</key>
            <string>Adds the {safe_display} device certificate to enable trusted HTTPS.</string>
            <key>PayloadDisplayName</key>
            <string>{safe_display}</string>
            <key>PayloadIdentifier</key>
            <string>{escape(identifier_prefix)}.cert.{payload_uuid}</string>
            <key>PayloadType</key>
            <string>com.apple.security.root</string>
            <key>PayloadUUID</key>
            <string>{payload_uuid}</string>
            <key>PayloadVersion</key>
            <integer>1</integer>
        </dict>
    </array>
    <key>PayloadDescription</key>
    <string>Install this profile to trust {safe_display} for secure HTTPS connections.</string>
    <key>PayloadDisplayName</key>
    <string>{safe_display} TLS Certificate</string>
    <key>PayloadIdentifier</key>
    <string>{escape(identifier_prefix)}.profile.{profile_uuid}</string>
    <key>PayloadRemovalDisallowed</key>
    <false/>
    <key>PayloadType</key>
    <string>Configuration</string>
    <key>PayloadUUID</key>
    <string>{profile_uuid}</string>
    <key>PayloadVersion</key>
    <integer>1</integer>
</dict>
</plist>"""

    return profile_xml.encode("utf-8")
