# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Device private key persistence for the TLS leaf."""

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

KEY_SIZE = 2048
PUBLIC_EXPONENT = 65537


def generate_private_key() -> rsa.RSAPrivateKey:
    """Return a fresh RSA private key using the module's size policy."""
    return rsa.generate_private_key(public_exponent=PUBLIC_EXPONENT, key_size=KEY_SIZE)


def load_or_create_private_key(key_path: Path) -> rsa.RSAPrivateKey:
    """Load the key at ``key_path`` or create it (mode 0600) if absent.

    An existing key is never rewritten: regenerating it would orphan the
    certificate clients have already pinned.
    """
    if key_path.exists():
        return serialization.load_pem_private_key(key_path.read_bytes(), password=None)

    key = generate_private_key()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    return key
