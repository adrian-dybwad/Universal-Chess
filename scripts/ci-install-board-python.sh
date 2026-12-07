#!/bin/sh
# Build the board's Python environment in a Debian container, for CI.
#
# A board runs Debian's python3-* packages plus the wheels vendored from the
# lock, installed offline into a venv that sees the system packages. CI used to
# pip-install every library from PyPI instead, so it tested releases no board
# had: no published build ever installed on Bookworm, and CI passed throughout.
# This installs what the package installs, from the container's own release:
#
#   1. Debian's packages, through install-board-debian-packages.sh.
#   2. The wheelhouse from the lock, the way build.sh builds the .deb's.
#   3. The venv, with the postinst's own venv and pip commands.
#
# The test tooling comes from the same archive, so nothing the job installs is
# resolved against PyPI at run time.
#
# Usage: scripts/ci-install-board-python.sh <venv-dir>
# Run as root from the repository root, in a debian:<release> container.

set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: $0 <venv-dir>" >&2
    exit 2
fi
VENV_DIR=$1

LOCK=src/universalchess/setup/pinned/requirements.txt
REQ_VENV=src/universalchess/setup/requirements.txt

"$(dirname "$0")/install-board-debian-packages.sh" "python3-pytest, python3-yaml"

wheels=$(mktemp -d)
python3 -m venv --system-site-packages "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip wheel \
    --require-hashes \
    --no-deps \
    --requirement "$LOCK" \
    --wheel-dir "$wheels"
"$VENV_DIR/bin/pip" install --no-index --find-links "$wheels" -r "$REQ_VENV"
rm -rf "$wheels"
