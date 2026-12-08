# Release signing keyring

This directory ships the **public** half of the release signing key, as a binary
GnuPG keyring named `release-signing.gpg`. It is installed root-owned to
`/opt/universalchess/keys/release-signing.gpg`.

## What it is for

`scripts/install-update` runs as root through a passwordless sudo grant and
installs a `.deb` that the update service downloaded into
`/opt/universalchess/pending-updates/`. That directory is writable by the service
user, so nothing in it can be trusted on its own — including the checksum
manifest. Verifying a checksum supplied by the same party that supplied the
package proves nothing.

This keyring is the trust anchor that fixes that. It lives in the root-owned
install tree, so the service user cannot replace it. The helper uses it to verify
a detached signature over `SHA256SUMS.txt`, and only then compares the package's
SHA-256 against that now-trusted manifest.

The helper verifies with `sqv` rather than with full `gpg`: it checks against a
fixed keyring without mutating it and needs no `GNUPGHOME`, which is the same job
apt does. Trixie's `apt` is built against Sequoia and depends on `sqv`, so the
package's `sqv` dependency is already satisfied and an update never has to fetch
a verifier over the network to verify itself.

The engine installer uses the same keyring for prebuilt engines. Each engines
release publishes `SHA256SUMS.txt` and its signature beside the archives, and
the installer extracts an archive only after `sqv` verifies that signature
against this keyring and the manifest lists the archive's digest; otherwise it
builds the engine from source (`utils/signed_manifest.py`). Every release is
signed by `scripts/sign-release-checksums.sh`, which the release, nightly and
engines workflows all call.

## Required setup

The private key is **not** in this repository and must never be committed.

1. Generate a signing key (once), on a machine you control:

   ```sh
   gpg --batch --pinentry-mode loopback --passphrase '' \
     --quick-generate-key "Universal Chess Release Signing" ed25519 sign never
   ```

   The key deliberately has **no passphrase**. Encrypting it would mean storing
   the passphrase in GitHub Actions secrets beside the key it unlocks, so anyone
   who could read one could read the other — no protection gained, and a signing
   step that fails in ways the log cannot explain, because every value in it is
   masked. What does protect the key is that it is used for nothing else, signs
   only release manifests, and can be rotated by shipping a new keyring.

2. Export the public certificate into this directory:

   ```sh
   gpg --export "Universal Chess Release Signing" \
     > packaging/deb-root/opt/universalchess/keys/release-signing.gpg
   ```

   **Use `--export` exactly as above.** It writes a plain OpenPGP certificate
   stream, which `sqv` reads. Do *not* build the file with
   `gpg --no-default-keyring --keyring <file> --import`: modern GnuPG creates a
   *keybox* there, and `sqv` cannot parse that format — so every board would
   refuse every update. Confirm the format before committing:

   ```sh
   file packaging/deb-root/opt/universalchess/keys/release-signing.gpg
   # want: "OpenPGP Public Key"   NOT: "GPG keybox database"
   ```

3. Export the private key and store it as the GitHub Actions secret
   `RELEASE_SIGNING_KEY`. There is no passphrase secret:

   ```sh
   gpg --armor --export-secret-keys "Universal Chess Release Signing" \
     | gh secret set RELEASE_SIGNING_KEY --repo <owner>/<repo>
   ```

4. Keep an offline backup of the private key. Losing it means boards running a
   release signed by it can no longer verify newer releases, and recovering
   requires a manually installed `.deb` to replace the keyring.

## The fingerprint check in CI

The signing script compares the fingerprint of the imported key against the one in
this keyring and refuses to sign on a mismatch. Nothing later in the pipeline
relates the two: signing with the wrong key succeeds, publishes, and leaves every
board refusing the update while CI reports success. The mismatch would surface
only as boards quietly ceasing to update, and a corrective release signed by the
same key would be refused in turn.

So if the secret is replaced, step 2 must be repeated in the same change. The two
are a pair.

## Why the build fails without it

`scripts/build.sh` refuses to build a package when this keyring is missing. A
package without it would install successfully and then be unable to verify any
future update, so every subsequent OTA would be refused — a board that can no
longer update itself, recoverable only by hand. Failing at build time keeps that
failure in CI instead of in the field.

## Rotating the key

Add the new public key to the keyring **before** signing with it, and ship that
release first. Boards must already trust the new key by the time a release signed
only by it arrives:

```sh
gpg --export "old-key-id" "new-key-id" \
  > packaging/deb-root/opt/universalchess/keys/release-signing.gpg
```

Once every supported board is on a release carrying both keys, the old one can be
dropped.
