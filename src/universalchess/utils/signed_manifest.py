# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Checking a downloaded release asset against its release's signed checksum manifest.

Every release a board downloads from publishes SHA256SUMS.txt, listing the
digest of each asset, and SHA256SUMS.txt.asc, a detached signature over it made
by scripts/sign-release-checksums.sh with the key whose public half every
package ships. A file is trusted only when that signature verifies against the
shipped keyring and the manifest lists the file with the digest it has: the
digest alone, published beside the file, vouches for nothing.

Used by the update service for app packages (the root install helper repeats
the check with its own copy of the keyring) and by the engine manager for
prebuilt engine archives, whose binaries the board runs.
"""

import hashlib
import hmac
import logging
import shutil
import string
import subprocess  # nosec B404  # sqv is run with a fixed argv
from collections.abc import Callable
from pathlib import Path, PurePosixPath

log = logging.getLogger(__name__)

# A sha256sum line: the digest and the name, split on the first whitespace.
MANIFEST_LINE_FIELDS = 2
SHA256_HEX_LENGTH = 64
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"
CHECKSUMS_SIGNATURE_ASSET_NAME = f"{CHECKSUMS_ASSET_NAME}.asc"
# Public half of the release signing key, installed root-owned by the package,
# so the service user cannot replace the trust anchor.
RELEASE_KEYRING = Path("/opt/universalchess/keys/release-signing.gpg")
SQV_TIMEOUT_SECONDS = 60

SignatureVerifier = Callable[[Path, Path], bool]


def parse_sha256sums(text: str, filename: str) -> str | None:
    """Return the SHA-256 hex digest listed for ``filename``, or None.

    Parses the format ``sha256sum`` emits: ``<64 hex chars><space><space or '*'
    for binary mode><name>``. Names are compared by basename so a listing that
    carries a path prefix (``./name``) still matches.

    Returns None -- never raises -- for empty, malformed, or non-matching input, so
    a corrupt checksum file becomes a clean verification failure rather than a
    crash in the calling thread.
    """
    if not text:
        return None

    target = PurePosixPath(filename).name
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != MANIFEST_LINE_FIELDS:
            continue
        digest, name = parts
        digest = digest.lower()
        if len(digest) != SHA256_HEX_LENGTH or any(
            char not in string.hexdigits.lower() for char in digest
        ):
            continue
        # Binary-mode listings prefix the name with '*'.
        if PurePosixPath(name.lstrip("*").strip()).name == target:
            return digest
    return None


def sha256_of_file(path: Path | str) -> str | None:
    """Return the SHA-256 hex digest of a file, or None if it cannot be read.

    Reads in chunks so a large download is not loaded into memory on a Pi Zero.
    """
    digest = hashlib.sha256()
    try:
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        log.error(  # noqa: TRY400 - a file that cannot be read; the message names it and why
            "[SignedManifest] Could not hash %s: %s", path, exc
        )
        return None
    return digest.hexdigest()


def sqv_verifies(
    manifest_path: Path, signature_path: Path, keyring: Path = RELEASE_KEYRING
) -> bool:
    """Whether ``signature_path`` signs ``manifest_path`` with a key in ``keyring``.

    Uses sqv, as scripts/install-update does: trixie's apt depends on it, so
    it is on every board, and it checks against a fixed keyring without
    mutating it. A missing sqv, a timeout or any failure is an unverified
    signature, never a skipped check.
    """
    sqv = shutil.which("sqv")
    if sqv is None:
        log.error("[SignedManifest] sqv is not installed; cannot verify %s", manifest_path)
        return False
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603  # fixed argv, paths this process chose
            [sqv, f"--keyring={keyring}", f"--signature-file={signature_path}", str(manifest_path)],
            capture_output=True,
            text=True,
            timeout=SQV_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.error(  # noqa: TRY400 - sqv could not run; the message names why
            "[SignedManifest] sqv failed to run: %s", exc
        )
        return False
    if result.returncode != 0:
        log.error(
            "[SignedManifest] Signature over %s does not verify: %s",
            manifest_path,
            result.stderr.strip(),
        )
        return False
    return True


def file_matches_signed_manifest(
    path: Path,
    asset_name: str,
    manifest_path: Path,
    signature_path: Path,
    *,
    signature_verifier: SignatureVerifier,
) -> bool:
    """Whether ``path`` has the digest a correctly signed manifest lists for ``asset_name``.

    The signature is checked first: until it verifies, the manifest is just
    text downloaded beside the file. Fails closed on a missing manifest, a
    signature that does not verify, an unlisted asset, an unreadable file or
    a differing digest.
    """
    try:
        manifest = manifest_path.read_text()
    except OSError as exc:
        log.error(  # noqa: TRY400 - a manifest that cannot be read; the message names it and why
            "[SignedManifest] Could not read %s: %s", manifest_path, exc
        )
        return False

    if not signature_verifier(manifest_path, signature_path):
        return False

    expected = parse_sha256sums(manifest, asset_name)
    if expected is None:
        log.error("[SignedManifest] %s is not listed in %s", asset_name, CHECKSUMS_ASSET_NAME)
        return False

    actual = sha256_of_file(path)
    if actual is None:
        return False
    if not hmac.compare_digest(actual, expected):
        log.error(
            "[SignedManifest] %s has digest %s; the signed manifest lists %s",
            asset_name,
            actual,
            expected,
        )
        return False
    return True
