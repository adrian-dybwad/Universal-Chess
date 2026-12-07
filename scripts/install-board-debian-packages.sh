#!/bin/sh
# Install the Debian Python packages a board gets from the .deb's Depends.
#
# Hands the python3* entries of packaging/deb-root/DEBIAN/control to
# `apt-get satisfy`, so alternatives and version constraints mean what they
# mean to apt on a board: a release whose python3 is older than the package
# allows fails here. Anything a venv built with --system-site-packages then
# sees is what a board's venv sees.
#
# Used wherever Python has to see a board's packages without being on one: the
# CI test job (ci-install-board-python.sh) and the wheel-lock resolver
# (update-wheels-lock.py), which must resolve against Debian's versions.
#
# Usage: scripts/install-board-debian-packages.sh [<extra Depends entries>]
#   e.g. scripts/install-board-debian-packages.sh "python3-pytest, python3-yaml"
# Run as root from the repository root, in a debian:<release> container.

set -eu

CONTROL=packaging/deb-root/DEBIAN/control

# The Depends entries whose first alternative is a python3 package, joined back
# into a Depends string. The board's other dependencies (nginx, stockfish,
# bluez, ...) are services, not imports, so Python resolves without them.
python_depends=$(
    sed -n 's/^Depends:[[:space:]]*//p' "$CONTROL" \
        | tr ',' '\n' \
        | sed 's/^[[:space:]]*//' \
        | grep -E '^python3([[:space:](-]|$)' \
        | paste -sd ',' -
)
if [ -z "$python_depends" ]; then
    echo "no python3 entries in the Depends of $CONTROL" >&2
    exit 1
fi
if [ "$#" -gt 0 ]; then
    python_depends="$python_depends, $1"
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get satisfy -y --no-install-recommends "$python_depends"
