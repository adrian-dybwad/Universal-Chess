# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests that release signing is configured the way boards expect.

Boards refuse an unsigned release, so a signing step that cannot run is a release
that cannot ship, and a step that signs with the wrong key ships a release every
board rejects. Both failures land after publication, which is why they are
asserted here. Every workflow that publishes something a board downloads (the
app release, the nightly, the prebuilt engines) signs through one script,
scripts/sign-release-checksums.sh, which these tests run with real gpg and a
throwaway key.

The CI signing key deliberately has no passphrase. Storing an encrypted key
alongside its passphrase in the same secret store protects against nothing --
whoever can read one can read the other -- while adding a way for the release to
fail. Two consecutive nightlies failed on it: first because gpg parses a
passphrase beginning with a hyphen as an option, then because the stored value
was not the passphrase at all.
"""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

import universalchess

PACKAGE_ROOT = Path(universalchess.__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
SIGNING_SCRIPT = REPO_ROOT / "scripts" / "sign-release-checksums.sh"
SHIPPED_KEYRING = (
    REPO_ROOT / "packaging" / "deb-root" / "opt" / "universalchess" / "keys" / "release-signing.gpg"
)
PUBLISHING_WORKFLOWS = ("release.yml", "nightly.yml", "build-engines.yml")
SECRET_ENV = "RELEASE_SIGNING_KEY: ${{ secrets.RELEASE_SIGNING_KEY }}"
BASH = shutil.which("bash")
GPG = shutil.which("gpg")
GPGV = shutil.which("gpgv")
GPGCONF = shutil.which("gpgconf")
SHA256SUM = shutil.which("sha256sum")
ASSETS = {"universal-chess_2.0.0_all.deb": b"package", "enable_usb_gadget.py": b"print()\n"}

needs_gpg = pytest.mark.skipif(
    None in (BASH, GPG, GPGV, GPGCONF, SHA256SUM),
    reason="bash, gpg, gpgv, gpgconf and sha256sum are needed to sign for real",
)


def _gnupg_home() -> Path:
    # Under /tmp, not pytest's tmp_path: gpg-agent's socket path must fit in
    # the 104 bytes macOS allows, which a pytest tmp_path there exceeds.
    return Path(tempfile.mkdtemp(prefix="uc-gpg-", dir="/tmp"))


def _gpg(home: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603  # nosec B603  # gpg with fixed arguments on a throwaway home
        [
            GPG,
            "--homedir",
            str(home),
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            *args,
        ],
        check=True,
        capture_output=True,
    ).stdout


def _discard(home: Path) -> None:
    subprocess.run(  # noqa: S603  # nosec B603  # stops the agent of a throwaway home
        [GPGCONF, "--homedir", str(home), "--kill", "all"], check=False, capture_output=True
    )
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    """A trusted key exported as a keyring, and a second key boards do not trust."""
    home = _gnupg_home()
    out = tmp_path_factory.mktemp("keys")
    try:
        for uid in ("Trusted Test Signing", "Untrusted Test Signing"):
            _gpg(home, "--quick-generate-key", uid, "ed25519", "sign", "never")
        keyring = out / "release-signing.gpg"
        keyring.write_bytes(_gpg(home, "--export", "Trusted Test Signing"))
        yield {
            "keyring": keyring,
            "trusted": _gpg(
                home, "--armor", "--export-secret-keys", "Trusted Test Signing"
            ).decode(),
            "untrusted": _gpg(
                home, "--armor", "--export-secret-keys", "Untrusted Test Signing"
            ).decode(),
        }
    finally:
        _discard(home)


def _sign(directory: Path, secret: str, keyring: Path) -> subprocess.CompletedProcess:
    """Run the signing script over ASSETS in ``directory`` with a fresh gpg home."""
    for name, data in ASSETS.items():
        (directory / name).write_bytes(data)
    home = _gnupg_home()
    try:
        return subprocess.run(  # noqa: S603  # nosec B603  # runs the repo's own signing script on test files
            [BASH, str(SIGNING_SCRIPT), *ASSETS],
            cwd=directory,
            env={
                "PATH": os.environ["PATH"],
                "GNUPGHOME": str(home),
                "RELEASE_SIGNING_KEY": secret,
                "KEYRING": str(keyring),
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        _discard(home)


@pytest.mark.parametrize("workflow", PUBLISHING_WORKFLOWS)
def test_every_published_release_is_signed_by_the_shared_script(workflow):
    """Each publishing workflow runs the signing script with the key secret.

    Why this test exists: boards verify every download they run against the
    signed manifest, so a workflow that publishes without it ships something
    no board installs (the app) or every board builds from source instead
    (the engines). How a regression manifests: a workflow stops calling the
    script or stops passing it the secret.
    """
    text = (WORKFLOWS_DIR / workflow).read_text()

    assert "scripts/sign-release-checksums.sh" in text
    assert SECRET_ENV in text


def test_no_workflow_signs_on_its_own():
    """The signing steps live in the script alone.

    Why this test exists: three inline copies of the key check drift apart,
    and the one that loses its fingerprint comparison publishes a release
    every board refuses. How a regression manifests: a workflow runs
    ``gpg --detach-sign`` itself.
    """
    signing = [
        path.name
        for path in sorted(WORKFLOWS_DIR.glob("*.yml"))
        if "--detach-sign" in path.read_text()
    ]

    assert signing == []


def test_signing_uses_a_key_that_needs_no_passphrase():
    """Neither the script nor a publishing workflow may use a passphrase.

    Why this test exists: the CI key is deliberately unencrypted, because an
    encrypted key stored beside its passphrase in the same secret store is no
    better protected than an unencrypted one, and the passphrase broke two
    releases in a row. Reintroducing one brings back a failure mode whose log
    output masks the offending value, making it unusually hard to diagnose.

    How a regression manifests: signing fails with "Bad passphrase" or
    "invalid option", after the package has already been built, on every release
    and nightly until someone corrects a repository secret.
    """
    offenders = []
    for path in [SIGNING_SCRIPT, *(WORKFLOWS_DIR / name for name in PUBLISHING_WORKFLOWS)]:
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if "passphrase" in line.lower() and not line.strip().startswith("#"):
                offenders.append(f"{path.name}:{number}: {line.strip()}")
    assert not offenders, (
        "the CI signing key is unencrypted by design; a passphrase adds no "
        "protection when it lives in the same secret store as the key, and has "
        f"twice blocked releases: {offenders}"
    )


@needs_gpg
def test_signing_reports_when_the_key_secret_is_missing(tmp_path, keys):
    """An absent key fails with a message naming the secret, and nothing is signed.

    Why this test exists: without the check, gpg fails further down with an
    error about having no secret key. That is accurate but points at the key
    material rather than at the repository setting that is actually missing, in
    a step where every value is masked and so offers no other clue.

    How a regression manifests: a cleared secret stops every release with an
    error that sends whoever investigates in the wrong direction, or a
    signature file is left behind.
    """
    result = _sign(tmp_path, "", keys["keyring"])

    assert result.returncode != 0
    assert "RELEASE_SIGNING_KEY secret is not configured" in result.stdout + result.stderr
    assert not (tmp_path / "SHA256SUMS.txt.asc").exists()


@needs_gpg
def test_signing_refuses_a_key_boards_do_not_trust(tmp_path, keys):
    """A key other than the shipped keyring's fails before anything is signed.

    Why this test exists: boards verify releases against the keyring inside the
    package and trust nothing else. If the CI secret ever holds a different key
    than that keyring carries, signing succeeds, the release publishes, and every
    board refuses it -- while CI stays green. Nothing else in the system
    compares the two.

    How a regression manifests: a published release that no board will install,
    discovered only from user reports, and unfixable by another release because
    the same mismatch rejects that one too.
    """
    result = _sign(tmp_path, keys["untrusted"], keys["keyring"])

    assert result.returncode != 0
    assert "is not the key boards trust" in result.stdout + result.stderr
    assert not (tmp_path / "SHA256SUMS.txt.asc").exists()


@needs_gpg
def test_signing_publishes_a_manifest_of_the_given_files_that_the_keyring_verifies(tmp_path, keys):
    """SHA256SUMS.txt lists each file's digest, and its signature verifies against the keyring.

    Why this test exists: this is what a board checks before it installs an
    update or a prebuilt engine. How a regression manifests: a file is
    missing from the manifest or listed with another digest or path, or the
    signature does not verify with the keyring boards carry.
    """
    result = _sign(tmp_path, keys["trusted"], keys["keyring"])
    manifest = tmp_path / "SHA256SUMS.txt"

    assert result.returncode == 0, result.stdout + result.stderr
    assert manifest.read_text().splitlines() == [
        f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in ASSETS.items()
    ]
    verified = subprocess.run(  # noqa: S603  # nosec B603  # gpgv against the test keyring
        [
            GPGV,
            "--keyring",
            str(keys["keyring"]),
            str(tmp_path / "SHA256SUMS.txt.asc"),
            str(manifest),
        ],
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr


def test_shipped_keyring_is_a_certificate_stream_not_a_keybox():
    """The keyring must be in the format both verifiers can read.

    Why this test exists: building the file with ``--keyring <file> --import``
    produces a GnuPG keybox, which ``gpgv`` reads and ``sqv`` cannot. Bookworm
    uses gpgv and trixie uses sqv, so a keybox verifies correctly on every board
    used to test it and fails on the newer ones -- the kind of split that gets
    discovered after release. ``gpg --export`` writes the plain certificate
    stream both accept.

    How a regression manifests: trixie boards refuse every update with a
    signature error while bookworm boards update normally, so the releases look
    fine from anywhere the format happens to be supported.
    """
    assert SHIPPED_KEYRING.exists(), (
        f"{SHIPPED_KEYRING} is missing; build.sh refuses to package without it"
    )
    data = SHIPPED_KEYRING.read_bytes()
    assert b"KBXf" not in data[:16], (
        "the keyring is a GnuPG keybox, which sqv cannot parse: trixie boards "
        "would reject every update. Rebuild it with `gpg --export`."
    )
    # First octet of an OpenPGP packet has bit 7 set; --export leads with a
    # public-key packet (tag 6), old or new format.
    assert data and data[0] in (0x98, 0x99, 0xC6), (
        "the keyring does not begin with an OpenPGP public-key packet "
        f"(first byte {data[0]:#04x}); it was not produced by `gpg --export`"
    )
