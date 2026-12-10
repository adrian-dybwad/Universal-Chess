# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which networks build-maia.sh downloads, and what it keeps.

Why these tests exist
---------------------
The Leela net was fetched from ``training.lczero.org/get_network?sha=...``,
which now answers 400, so neither a board nor the release workflow had it. It
is fetched by name from ``storage.lczero.org`` instead, and a URL that names a
file rather than a hash says nothing about the bytes served, so the download
is checked against the sha256 of the file that was tried with lc0 v0.32.1.

``build-maia.sh --weights-only`` runs here as the engine repair runs it, with a
``wget`` on PATH that records each URL and writes a placeholder file.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

import universalchess

BUILD_MAIA = Path(universalchess.__file__).resolve().parent / "scripts" / "build-maia.sh"
BASH = "/bin/bash"

LEELA_NET_URL = (
    "https://storage.lczero.org/files/networks-contrib/t1-256x10-distilled-swa-2432500.pb.gz"
)
LEELA_NET_SHA256 = "bc27a6cae8ad36f2b9a80a6ad9dabb0d6fda25b1e7f481a79bc359e14f563406"
LEELA_NET_FILE = "t1-256x10.pb.gz"
MAIA_NET_COUNT = 9
PLACEHOLDER_BYTES = b"not a network"
SCRIPT_TIMEOUT_SECONDS = 60

_FAKE_WGET = """#!/bin/bash
# Record the URL and write a placeholder where -O points.
dest=""
url=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -O) dest="$2"; shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url" >> "$WGET_URL_LOG"
printf 'not a network' > "$dest"
"""


@pytest.fixture
def weights_only_run(tmp_path):
    """Run build-maia.sh --weights-only into tmp_path with the recording wget."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_wget = bin_dir / "wget"
    fake_wget.write_text(_FAKE_WGET)
    fake_wget.chmod(fake_wget.stat().st_mode | stat.S_IXUSR)
    url_log = tmp_path / "wget-urls.txt"
    install_dir = tmp_path / "engines" / "maia"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "WGET_URL_LOG": str(url_log),
    }
    result = subprocess.run(  # noqa: S603 - runs this repo's own script with fixed arguments
        [BASH, str(BUILD_MAIA), "--weights-only", str(install_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
        check=False,
    )
    fetched = url_log.read_text().splitlines() if url_log.exists() else []
    return result, install_dir, fetched


def test_the_leela_net_is_fetched_from_the_storage_server_and_pinned(weights_only_run):
    """The Leela net comes from the file on storage.lczero.org, checked by its sha256.

    How the regression manifests: the fetched URLs list the training server's
    get_network URL, which answers 400, or no Leela URL at all; or the script no
    longer carries the hash the download is checked against.
    """
    _, _, fetched = weights_only_run
    leela_urls = [url for url in fetched if "lczero.org" in url]
    assert leela_urls == [LEELA_NET_URL]
    assert LEELA_NET_SHA256 in BUILD_MAIA.read_text()


def test_a_leela_download_that_fails_its_checksum_is_discarded(weights_only_run):
    """A Leela file whose sha256 does not match is deleted, and the install carries on.

    Why: a file served under the pinned name with other contents would be
    loaded by lc0 as the Leela engine's network. How the regression manifests:
    the placeholder is left in leela_weights/; or the run fails although every
    Maia net arrived; or the log does not say why the file was dropped.
    """
    result, install_dir, _ = weights_only_run
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert not (install_dir / "leela_weights" / LEELA_NET_FILE).exists()
    assert f"{LEELA_NET_FILE} - checksum mismatch" in output
    maia_nets = sorted((install_dir / "maia_weights").glob("maia-*.pb.gz"))
    assert len(maia_nets) == MAIA_NET_COUNT
    assert all(net.read_bytes() == PLACEHOLDER_BYTES for net in maia_nets)
