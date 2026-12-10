# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How a downloaded release asset is checked against its release's signed manifest.

Why these tests exist
---------------------
A release publishes SHA256SUMS.txt and a detached signature over it, made with
the key whose public half every package ships. A file downloaded from that
release is trusted only when the signature verifies against that keyring and
the manifest lists the file with the digest it has. Prebuilt engines are run
on the board, so an archive that fails either check must not be installed.

``sqv`` is a stand-in script on PATH that records its arguments and exits as
told, since sqv is the boundary and is not installed where the tests run.
"""

import hashlib

import pytest

from universalchess.utils import signed_manifest

ASSET_NAME = "engines-arm64.tar.gz"
ASSET_BYTES = b"engine archive"
OTHER_DIGEST = "0" * 64
SQV_SCRIPT = '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$SQV_ARGS_FILE"\nexit "${SQV_EXIT:-0}"\n'


@pytest.fixture
def fake_sqv(tmp_path, monkeypatch):
    """Put a stand-in sqv first on PATH; return the file it writes its arguments to."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sqv = bin_dir / "sqv"
    sqv.write_text(SQV_SCRIPT)
    sqv.chmod(0o755)
    args_file = tmp_path / "sqv-args.txt"
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("SQV_ARGS_FILE", str(args_file))
    return args_file


@pytest.mark.parametrize(("sqv_exit", "verified"), [("0", True), ("1", False)])
def test_sqv_decides_whether_the_signature_verifies(
    tmp_path, monkeypatch, fake_sqv, sqv_exit, verified
):
    """The result is sqv's exit status, with the keyring, signature and manifest it was given.

    Why this test exists: the keyring is the trust anchor, so sqv must be
    told to use it and the signature must be read from the file downloaded
    beside the manifest. How a regression manifests: a failing sqv reports
    verified, or the arguments name another keyring or swap the files.
    """
    monkeypatch.setenv("SQV_EXIT", sqv_exit)
    keyring, signature, manifest = (tmp_path / name for name in ("keys.gpg", "SUMS.asc", "SUMS"))

    assert signed_manifest.sqv_verifies(manifest, signature, keyring) is verified
    assert fake_sqv.read_text().splitlines() == [
        f"--keyring={keyring}",
        f"--signature-file={signature}",
        str(manifest),
    ]


def test_a_board_without_sqv_verifies_nothing(tmp_path, monkeypatch):
    """No sqv means no verified signature, never a skipped check.

    Regression: a missing verifier is treated as success and an unsigned
    archive is installed, or the missing program raises out of the install.
    """
    monkeypatch.setenv("PATH", str(tmp_path))

    assert signed_manifest.sqv_verifies(tmp_path / "SUMS", tmp_path / "SUMS.asc") is False


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("manifest_text", "signature_verifies", "matches"),
    [
        pytest.param(f"{_digest(ASSET_BYTES)}  {ASSET_NAME}\n", True, True, id="signed-and-listed"),
        pytest.param(f"{_digest(ASSET_BYTES)}  {ASSET_NAME}\n", False, False, id="bad-signature"),
        pytest.param(f"{OTHER_DIGEST}  {ASSET_NAME}\n", True, False, id="other-digest"),
        pytest.param(
            f"{_digest(ASSET_BYTES)}  engines-armhf.tar.gz\n", True, False, id="not-listed"
        ),
        pytest.param(None, True, False, id="no-manifest"),
    ],
)
def test_a_file_matches_only_a_signed_manifest_listing_its_digest(
    tmp_path, manifest_text, signature_verifies, matches
):
    """The signature is checked over the manifest, then the file's digest against it.

    Why this test exists: a manifest is only as trustworthy as its signature,
    and a signed manifest only vouches for the files it lists. How a
    regression manifests: an archive is accepted with a signature that does
    not verify, a digest that differs, no entry, or no manifest at all; or
    the verifier is handed other files than the manifest and its signature.
    """
    asset = tmp_path / ASSET_NAME
    asset.write_bytes(ASSET_BYTES)
    manifest = tmp_path / signed_manifest.CHECKSUMS_ASSET_NAME
    signature = tmp_path / signed_manifest.CHECKSUMS_SIGNATURE_ASSET_NAME
    signature.write_text("signature")
    if manifest_text is not None:
        manifest.write_text(manifest_text)
    verified = []

    def verifier(manifest_path, signature_path):
        verified.append((manifest_path, signature_path))
        return signature_verifies

    result = signed_manifest.file_matches_signed_manifest(
        asset, ASSET_NAME, manifest, signature, signature_verifier=verifier
    )

    assert result is matches
    assert verified in ([], [(manifest, signature)])
    if manifest_text is not None:
        assert verified == [(manifest, signature)]
