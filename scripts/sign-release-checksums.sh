#!/usr/bin/env bash
# ============================================================================
# Sign the checksums of a release's assets with the key boards trust
# ============================================================================
#
# Usage: sign-release-checksums.sh <file>...
#   Run in the directory holding the files. Writes SHA256SUMS.txt listing
#   each file's SHA-256 under the name it is published as, and
#   SHA256SUMS.txt.asc, a detached signature over it.
# Environment:
#   RELEASE_SIGNING_KEY  the armored secret key, without a passphrase
#   KEYRING              the public keyring boards verify with (default: the
#                        one packaging/deb-root ships)
#
# Every workflow that publishes something a board downloads signs through
# here: release.yml and nightly.yml (the .deb, which scripts/install-update
# verifies as root) and build-engines.yml (the engine archives, which the
# engine installer verifies before extracting). One copy, so the key checks
# below cannot drift apart between them.
#
# The key carries no passphrase. Encrypting it would mean storing the
# passphrase in the same secret store, which protects against nothing and has
# already cost two releases. See packaging/deb-root/opt/universalchess/keys/README.md.
# ============================================================================

set -euo pipefail

KEYRING="${KEYRING:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/packaging/deb-root/opt/universalchess/keys/release-signing.gpg}"

if [ "$#" -eq 0 ]; then
	echo "usage: sign-release-checksums.sh <file>..." >&2
	exit 2
fi

if [ -z "${RELEASE_SIGNING_KEY:-}" ]; then
	echo "::error::RELEASE_SIGNING_KEY secret is not configured. Boards" \
		"verify SHA256SUMS.txt against the keyring in the package and" \
		"will refuse an unsigned release. See" \
		"packaging/deb-root/opt/universalchess/keys/README.md"
	exit 1
fi

printf '%s' "${RELEASE_SIGNING_KEY}" | gpg --batch --quiet --import

# Boards accept only the key in the keyring inside the package. Were the
# secret ever to hold a different one, signing would succeed, the release
# would publish, and every board would refuse it while CI stayed green.
# Nothing downstream compares the two, so compare here.
expected="$(gpg --batch --with-colons --show-keys "${KEYRING}" |
	awk -F: '/^fpr:/{print $10; exit}')"
imported="$(gpg --batch --with-colons --list-secret-keys |
	awk -F: '/^fpr:/{print $10; exit}')"
if [ "${imported}" != "${expected}" ]; then
	echo "::error::RELEASE_SIGNING_KEY is not the key boards trust." \
		"Imported ${imported:-<none>}, but ${KEYRING} carries" \
		"${expected:-<none>}. Signing with it would publish a release" \
		"every board refuses. See that file's README to rotate keys."
	exit 1
fi
echo "Signing with ${imported}, which matches the shipped keyring."

sha256sum "$@" > SHA256SUMS.txt
gpg --batch --yes --armor --detach-sign \
	--output SHA256SUMS.txt.asc SHA256SUMS.txt
# Verify what was produced, so a broken signature fails the build here rather
# than on every board that downloads it.
gpg --batch --verify SHA256SUMS.txt.asc SHA256SUMS.txt
