#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Regenerate ``src/universalchess/setup/pinned/requirements.txt``.

The lock names every Python distribution the package must carry so the postinst
can install the venv offline, pinned to an exact version and sha256. CI builds
the wheelhouse from it with ``pip wheel --require-hashes``.

The set is the dependency closure of ``requirements.txt`` minus what Debian
supplies through the package's Depends. The subtraction is done by resolving in
a scratch venv created with ``--system-site-packages`` on Debian trixie with
those packages installed: pip sees Debian's distributions at Debian's versions,
exactly as a board's venv does, and leaves out whatever they satisfy. Standing
in PyPI's newest releases for them instead produced a lock that assumed
versions no board had.

Run after changing requirements.txt, system-provided.txt or the Depends, in a
trixie container::

    docker run --rm -v "$PWD":/repo -w /repo debian:trixie sh -c \
        'scripts/install-board-debian-packages.sh && python3 scripts/update-wheels-lock.py'

or through ``gh workflow run refresh-pinned-requirements.yml``. Requires network
access. The environment is checked at startup rather than left to whoever
invokes it: Python 3.13, the interpreter trixie ships (markers are evaluated
against the running interpreter; see ``RESOLUTION_PYTHON``), and every
distribution in ``system-provided.txt`` installed, as Debian installs it on a
board.
"""

import argparse
import json
import re

# Used only to run pip with a fixed argv list; never a shell, never a string.
import subprocess  # nosec B404
import sys
import tempfile
from importlib import metadata
from pathlib import Path

# Trixie, the board OS the package supports, ships Python 3.13. pip evaluates
# environment markers against the interpreter doing the resolving, so resolving
# under another one can drop or add a distribution gated on the version, and
# --no-index leaves the board no way to recover, so this is enforced rather
# than documented.
RESOLUTION_PYTHON = (3, 13)

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_DIR = REPO_ROOT / "src" / "universalchess" / "setup"
REQUIREMENTS = SETUP_DIR / "requirements.txt"
SYSTEM_PROVIDED = SETUP_DIR / "system-provided.txt"
# Named requirements.txt, in its own directory, so GitHub's dependency graph
# parses it: that parsing is what produces vulnerability alerts for these pins,
# and it matches by exact filename rather than by pattern.
WHEELS_LOCK = SETUP_DIR / "pinned" / "requirements.txt"

HEADER = """\
# Python wheels vendored into the .deb. GENERATED -- do not edit by hand.
#
# Regenerate with ./scripts/update-wheels-lock.py, in Debian trixie, after
# changing requirements.txt, system-provided.txt or the Depends. Editing a single
# pin here by hand, or letting a bot do it, leaves that distribution's
# transitives at their old versions and hashes, which fails a --require-hashes
# install; only a full re-resolve is coherent.
#
# The name and location are load-bearing. GitHub's dependency graph matches pip
# manifests by the exact filename "requirements.txt" and skips directories named
# like vendored code, so renaming or moving this file switches off Dependabot
# alerts for every pin below without breaking anything visible.
#
# The postinst installs the venv from these with --no-index, so root never runs
# code fetched at install time; the wheels travel inside the signed package
# instead. CI builds the wheelhouse with `pip wheel --require-hashes`, so an
# index that served a different artifact for the same version would fail the
# build rather than reach a board.
#
# This is the closure of requirements.txt minus what trixie supplies through the
# package's Depends: the distributions in system-provided.txt, and whatever
# those packages and the others in Depends bring with them.
"""


def normalize(name):
    """PEP 503 name normalization."""
    return re.sub(r"[-_.]+", "-", name).lower()


def read_requirements(path):
    names = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name = re.split(r"[<>=!~\[;]", line)[0].strip()
        if name:
            names.append(name)
    return names


def read_system_provided(path):
    names = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            names.append(line.split(" ", 1)[0].strip())
    return names


def run(argv, **kwargs):
    """Run ``argv`` and raise if it fails.

    Always a list, never a shell. The executable is this interpreter or a pip
    inside a scratch venv this script just created, and the arguments come from
    repo-tracked files.
    """
    return subprocess.run(argv, check=True, **kwargs)  # noqa: S603  # nosec


def _dotted(version) -> str:
    return ".".join(str(part) for part in version)


def environment_problems(running_python, system_provided, installed_version):
    """Return what keeps this environment from standing in for a board, or ``[]``.

    The lock is only right when pip resolves it seeing what a board's venv
    sees: trixie's interpreter, and Debian's packages through
    ``--system-site-packages``. ``installed_version`` is
    ``importlib.metadata.version``'s contract: it returns the installed version
    of a distribution, or raises ``metadata.PackageNotFoundError``.
    """
    problems = []
    if tuple(running_python) != RESOLUTION_PYTHON:
        problems.append(
            f"Python {_dotted(RESOLUTION_PYTHON)} is required, not {_dotted(running_python)}"
        )
    missing = []
    for dist in system_provided:
        try:
            installed_version(dist)
        except metadata.PackageNotFoundError:
            missing.append(dist)
    if missing:
        problems.append("Debian-supplied distributions are not installed: " + ", ".join(missing))
    return problems


def board_venv(workdir, name):
    """Create a scratch venv that sees the system's packages, as a board's does.

    Returns its pip. Upgrading pip is the only install made into it before a
    resolution: anything else would shadow a Debian package with another
    version, which is the mistake the resolution exists to avoid.
    """
    venv = workdir / name
    run([sys.executable, "-m", "venv", "--system-site-packages", str(venv)])
    pip = venv / "bin" / "pip"
    run([str(pip), "install", "--quiet", "--upgrade", "pip"])
    return pip


def resolve(roots, workdir):
    """Return [(name, version, sha256)] for everything Debian does not provide.

    Asks pip what installing ``roots`` into a board-like venv would add. pip's
    install report carries the sha256 of each artifact it would fetch, so the
    hashes come from the same resolution rather than a second lookup that could
    disagree with it.
    """
    pip = board_venv(workdir, "resolve-venv")

    report = workdir / "report.json"
    run(
        [
            str(pip),
            "install",
            "--dry-run",
            "--quiet",
            "--report",
            str(report),
            *roots,
        ]
    )

    resolved = []
    for item in json.loads(report.read_text())["install"]:
        metadata = item["metadata"]
        download = item.get("download_info", {})
        digest = download.get("archive_info", {}).get("hashes", {}).get("sha256")
        if not digest:
            raise SystemExit(
                f"no sha256 in pip's report for {metadata['name']}; refusing to "
                "write a lock entry that cannot be verified"
            )
        resolved.append((normalize(metadata["name"]), metadata["version"], digest))
    return sorted(resolved)


def verify(workdir):
    """Resolve ``requirements.txt`` offline against a wheelhouse built from the lock.

    This is the only check that catches a missing *transitive*. The unit tests
    compare the lock against requirements.txt, so they see a dependency the
    package names directly; a dependency of a dependency is absent from both and
    shows up nowhere until pip fails on a board, mid-install, with no index to
    fall back to.

    Builds the wheelhouse the way the package build does, then asks pip to
    resolve the full requirements with --no-index in a board-like venv, exactly
    as the postinst will -- so the Debian-supplied requirements must be met by
    Debian's packages too.
    """
    pip = board_venv(workdir, "verify-venv")
    wheelhouse = workdir / "wheelhouse"
    wheelhouse.mkdir()
    print("::: building wheelhouse from the lock")
    run(
        [
            str(pip),
            "wheel",
            "--require-hashes",
            "--no-deps",
            "--requirement",
            str(WHEELS_LOCK),
            "--wheel-dir",
            str(wheelhouse),
        ]
    )

    built = sorted(p.name for p in wheelhouse.glob("*.whl"))
    impure = [name for name in built if not re.search(r"-(py2\.)?py3-none-any\.whl$", name)]
    if impure:
        print(f"::: ERROR: wheelhouse contains non-universal wheels: {impure}", file=sys.stderr)
        return 1
    print(f"::: {len(built)} universal wheels built")

    print("::: resolving requirements offline, as the postinst does")
    try:
        run(
            [
                str(pip),
                "install",
                "--dry-run",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                "--requirement",
                str(REQUIREMENTS),
            ]
        )
    except subprocess.CalledProcessError:
        print(
            "::: ERROR: requirements cannot be resolved from the wheelhouse. A "
            "transitive dependency is probably missing; regenerate the lock.",
            file=sys.stderr,
        )
        return 1
    print("::: wheelhouse satisfies every requirement offline")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if the lock is out of date, without rewriting it",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="build a wheelhouse from the lock and resolve requirements offline",
    )
    args = parser.parse_args()

    provided = read_system_provided(SYSTEM_PROVIDED)
    problems = environment_problems(sys.version_info[:2], provided, metadata.version)
    if problems:
        print(
            "::: ERROR: this environment does not resolve what a trixie board installs:\n"
            + "".join(f":::   {problem}\n" for problem in problems)
            + ":::\n"
            "::: Resolve in Debian trixie with the package's Python Depends installed:\n"
            ":::\n"
            ":::   gh workflow run refresh-pinned-requirements.yml\n"
            ":::\n"
            "::: or locally:\n"
            ":::\n"
            ':::   docker run --rm -v "$PWD":/repo -w /repo debian:trixie sh -c \\\n'
            ":::     'scripts/install-board-debian-packages.sh && "
            "python3 scripts/update-wheels-lock.py'",
            file=sys.stderr,
        )
        return 1

    provided_normalized = {normalize(name) for name in provided}
    roots = [
        name
        for name in read_requirements(REQUIREMENTS)
        if normalize(name) not in provided_normalized
    ]

    if args.verify:
        with tempfile.TemporaryDirectory() as tmp:
            return verify(Path(tmp))

    print(f"::: resolving {len(roots)} root requirements against Debian's:")
    for dist in provided:
        print(f":::   {dist} {metadata.version(dist)}")

    with tempfile.TemporaryDirectory() as tmp:
        resolved = resolve(roots, Path(tmp))

    lines = [HEADER]
    for name, version, digest in resolved:
        lines.append(f"{name}=={version} \\\n    --hash=sha256:{digest}")
    content = "\n".join(lines) + "\n"

    if args.check:
        current = WHEELS_LOCK.read_text() if WHEELS_LOCK.exists() else ""
        if current != content:
            print(
                f"::: ERROR: {WHEELS_LOCK} is out of date; run ./scripts/update-wheels-lock.py",
                file=sys.stderr,
            )
            return 1
        print(f"::: {WHEELS_LOCK} is up to date")
        return 0

    WHEELS_LOCK.write_text(content)
    print(f"::: wrote {len(resolved)} pinned distributions to {WHEELS_LOCK}")
    for name, version, _ in resolved:
        print(f":::   {name}=={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
