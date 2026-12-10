# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests that the package carries the Python wheels it installs.

The postinst installs the venv's dependencies as root. Fetching them from PyPI at
that moment means the code root runs is whatever the index serves that day, which
no signature covers -- the package is verified end to end and then pulls
unverified code into itself. Shipping the wheels inside the ``.deb`` moves them
under the signature that already exists, so no second integrity mechanism is
needed, and it removes a network dependency from a step that runs on first boot.

The wheelhouse holds only what Debian does not already supply. Everything in
``setup/system-provided.txt`` arrives through ``Depends`` and is visible via
``--system-site-packages``, so pip treats it as satisfied and never looks for a
wheel. That split is what keeps the wheelhouse pure-Python and therefore valid
for every board: the compiled dependencies are exactly the ones Debian ships, and
vendoring those would mean per-architecture and per-Python-version wheels.
"""

import importlib.util
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

import universalchess

PACKAGE_ROOT = Path(universalchess.__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent
REQUIREMENTS = PACKAGE_ROOT / "setup" / "requirements.txt"
PINNED_REQUIREMENTS = PACKAGE_ROOT / "setup" / "pinned" / "requirements.txt"
SYSTEM_PROVIDED = PACKAGE_ROOT / "setup" / "system-provided.txt"
BUILD_SH = REPO_ROOT / "scripts" / "build.sh"
LOCK_GENERATOR = REPO_ROOT / "scripts" / "update-wheels-lock.py"
DEBIAN_DIR = REPO_ROOT / "packaging" / "deb-root" / "DEBIAN"
POSTINST = DEBIAN_DIR / "postinst"
CONTROL = DEBIAN_DIR / "control"


def _load_lock_generator():
    """Import ``scripts/update-wheels-lock.py``, whose name is not importable.

    The hyphen makes it invalid as a module name, so it is loaded by path. The
    module body is only definitions; the entry point is guarded by ``__main__``.
    """
    spec = importlib.util.spec_from_file_location("update_wheels_lock", LOCK_GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BOARD_PYTHON = (3, 13)
OTHER_PYTHON = (3, 14)
INSTALLED_VERSION = "1.0"


def _installed_except(absent):
    """An ``importlib.metadata.version`` stand-in for an environment lacking ``absent``."""

    def installed_version(name):
        if name in absent:
            raise metadata.PackageNotFoundError(name)
        return INSTALLED_VERSION

    return installed_version


@pytest.mark.parametrize(
    ("running_python", "absent", "expected_problems"),
    [
        (BOARD_PYTHON, set(), []),
        (OTHER_PYTHON, set(), [["3.13", "3.14"]]),
        (BOARD_PYTHON, {"numpy", "spidev"}, [["numpy", "spidev"]]),
        (OTHER_PYTHON, {"requests"}, [["3.13", "3.14"], ["requests"]]),
    ],
)
def test_lock_generator_names_what_keeps_an_environment_from_standing_in_for_a_board(
    running_python, absent, expected_problems
):
    """The generator resolves only where Debian's packages are what pip sees.

    Why this test exists: the lock is the closure a board needs beyond what
    Debian supplies, so it is only right when resolved against Debian's own
    versions. The generator used to pip-install PyPI's newest release of each
    system-provided distribution as a stand-in, so the lock assumed versions no
    board had -- berserk's requests requirement was met by a newer requests than
    Bookworm ships, and no published build ever installed there.

    How a regression manifests: an environment missing a Debian-supplied
    distribution, or running another Python, yields no problem (the generator
    would resolve against the wrong set), or a problem omits the version or
    distribution that is wrong, so the message does not say what to fix.
    """
    generator = _load_lock_generator()
    generator.RESOLUTION_PYTHON = BOARD_PYTHON
    system_provided = list(_system_provided())

    problems = generator.environment_problems(
        running_python, system_provided, _installed_except(absent)
    )

    assert len(problems) == len(expected_problems), problems
    for problem, fragments in zip(problems, expected_problems, strict=True):
        for fragment in fragments:
            assert fragment in problem, (fragment, problem)
    present = [name for name in system_provided if name not in absent]
    named = [name for name in present if any(f" {name}" in problem for problem in problems)]
    assert not named, f"problems name distributions that are installed: {named}"


@pytest.mark.parametrize(("step", "args"), [("resolve", (["berserk"],)), ("verify", ())])
def test_lock_generator_resolves_in_a_venv_that_sees_debians_packages(
    step, args, tmp_path, monkeypatch
):
    """Both resolutions use ``--system-site-packages`` venvs and install no stand-ins.

    Why this test exists: a board's venv sees Debian's packages through
    ``--system-site-packages``; the lock is right only if pip resolved it seeing
    the same ones. Installing a stand-in from PyPI shadows Debian's version with
    PyPI's newest, which is how the lock came to assume versions no board had.

    Debian's own interpreter has no pip (python3-pip is not a dependency), so
    every pip command must run from the scratch venv.

    How a regression manifests: a venv is created without
    ``--system-site-packages``, the scratch pip installs anything beyond
    upgrading itself before the dry-run resolution, or a pip command runs as
    ``python3 -m pip`` on the system interpreter, which fails on Debian with
    "No module named pip".
    """
    generator = _load_lock_generator()
    calls = []

    def fake_run(argv, **_kwargs):
        argv = [str(arg) for arg in argv]
        calls.append(argv)
        if "--report" in argv:
            Path(argv[argv.index("--report") + 1]).write_text('{"install": []}')
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    getattr(generator, step)(*args, tmp_path)

    venvs = [argv for argv in calls if argv[1:3] == ["-m", "venv"]]
    assert venvs
    assert all("--system-site-packages" in argv for argv in venvs), venvs
    installs = [
        argv[1:]
        for argv in calls
        if argv[0].endswith("/bin/pip") and argv[1] == "install" and "--dry-run" not in argv
    ]
    assert installs == [["install", "--quiet", "--upgrade", "pip"]]
    system_pip = [argv for argv in calls if argv[:3] == [sys.executable, "-m", "pip"]]
    assert not system_pip, system_pip


def _system_provided() -> dict:
    """Map PyPI distribution -> Debian binary package, from system-provided.txt.

    Read from the file rather than duplicated here so the build tooling and these
    tests cannot disagree about which requirements are deliberately absent from
    the wheelhouse.
    """
    mapping = {}
    for raw in SYSTEM_PROVIDED.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        dist, _, package = line.partition(" ")
        mapping[dist.strip()] = package.strip()
    return mapping


def _normalize(name: str) -> str:
    """PEP 503 normalization: names differing only in case or -/_/. are equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_requirements() -> list:
    names = []
    for raw in REQUIREMENTS.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name = re.split(r"[<>=!~\[;]", line)[0].strip()
        if name:
            names.append(name)
    return names


def _lock_entries() -> dict:
    """Map normalized distribution name -> (version, [hashes]) from the lock.

    Parses pip's requirements syntax: backslash-continued lines, ``#`` comments
    and ``--hash=`` options.
    """
    assert PINNED_REQUIREMENTS.exists(), (
        f"{PINNED_REQUIREMENTS} is missing; the package would ship no wheels to install from"
    )
    text = PINNED_REQUIREMENTS.read_text()
    text = re.sub(r"\\\s*\n", " ", text)

    entries = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("--"):
            continue
        tokens = line.split()
        spec = tokens[0]
        hashes = [t.split("=", 1)[1] for t in tokens[1:] if t.startswith("--hash=")]
        name, _, version = spec.partition("==")
        entries[_normalize(name)] = (version, hashes)
    return entries


def _declared_depends() -> set:
    text = CONTROL.read_text()
    match = re.search(r"^Depends:(.*?)(?=^\S|\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, f"no Depends field in {CONTROL}"
    names = set()
    for clause in match.group(1).split(","):
        for alternative in clause.split("|"):
            name = alternative.split("(")[0].strip()
            if name:
                names.add(name)
    return names


def test_system_provided_packages_are_all_declared_in_depends():
    """Every Debian package in system-provided.txt must really be in ``Depends``.

    Why this test exists: the map is what licenses leaving a requirement out of
    the wheelhouse. If it claims Debian supplies something the package does not
    actually depend on, the wheel is omitted and nothing provides the module, so
    the install fails on the board with no index to fall back to.

    How a regression manifests: removing a python3-* entry from Depends while
    leaving it here produces a package whose postinst cannot resolve that
    requirement offline -- a failed install on every board, discovered only after
    release. This fails in CI instead.
    """
    depends = _declared_depends()
    missing = sorted(
        f"{dist} -> {package}"
        for dist, package in _system_provided().items()
        if package not in depends
    )
    assert not missing, (
        "system-provided.txt claims these come from Debian, but the control file "
        f"does not depend on them: {missing}"
    )


def test_wheels_lock_covers_every_requirement_not_supplied_by_debian():
    """Each requirement must be vendored, or explicitly supplied by Debian.

    Why this test exists: the postinst installs with ``--no-index``, so a
    requirement that is neither in the wheelhouse nor provided by a Debian
    package cannot be resolved at all. Adding a dependency without deciding where
    it comes from is the easy mistake, and its cost lands at install time on a
    device rather than here.

    How a regression manifests: pip reports "No matching distribution found" and
    the postinst fails, leaving the package half-configured on every board that
    installs it.

    This checks direct requirements only. A missing *transitive* still resolves
    here and fails on the board, which is why the build workflow also resolves
    requirements offline against the real wheelhouse.
    """
    locked = _lock_entries()
    provided = {_normalize(name) for name in _system_provided()}

    unresolvable = [
        dist
        for dist in _declared_requirements()
        if _normalize(dist) not in locked and _normalize(dist) not in provided
    ]
    assert not unresolvable, (
        "these requirements are neither vendored in the pinned lock nor listed in "
        f"system-provided.txt, so an offline install cannot resolve them: "
        f"{unresolvable}"
    )


def test_every_wheels_lock_entry_is_pinned_to_a_version_and_a_hash():
    """Lock entries must carry both ``==version`` and at least one sha256 hash.

    Why this test exists: the wheelhouse is built by CI from this file, so it is
    the point where an unverified artifact would enter a package that boards
    trust because it is signed. A version without a hash means CI accepts
    whatever the index returns for that version; a range means it accepts a
    different version entirely.

    How a regression manifests: silently. The build succeeds and the package is
    signed, so the artifact inherits trust it was never checked for -- the exact
    gap vendoring is meant to close.
    """
    unpinned = []
    for name, (version, hashes) in _lock_entries().items():
        if not version:
            unpinned.append(f"{name}: no ==version")
        elif not hashes:
            unpinned.append(f"{name}=={version}: no --hash")
        elif not all(h.startswith("sha256:") for h in hashes):
            unpinned.append(f"{name}=={version}: non-sha256 hash {hashes}")
    assert not unpinned, f"pinned lock entries are not fully pinned: {unpinned}"


def test_build_refuses_to_produce_a_package_without_a_wheelhouse():
    """``build.sh`` must abort when no wheels were collected.

    Why this test exists: the postinst installs with ``--no-index`` and fails
    when the wheelhouse is absent, so a package built without one is a package
    that cannot install at all. That belongs in the build, next to the equivalent
    guard for the signing keyring, rather than being discovered by whoever
    installs the release.

    How a regression manifests: a wheel-collection step that quietly no-ops (a
    network blip, a renamed path) yields a package that fails during postinst on
    every board, after the release has already been published.
    """
    text = BUILD_SH.read_text()
    assert "requireVendoredWheels" in text, (
        "build.sh must define and call a guard that refuses to build without the "
        "vendored wheelhouse"
    )
    assert re.search(r"requireVendoredWheels\b", text.split("function stage")[1]), (
        "requireVendoredWheels must be invoked during staging, like requireSigningKeyring"
    )


def test_postinst_installs_only_from_the_vendored_wheelhouse():
    """The postinst must install with ``--no-index`` and no PyPI fallback.

    Why this test exists: the point of vendoring is that root never runs code
    fetched at install time. A fallback branch that reaches PyPI when the
    wheelhouse looks absent restores exactly that exposure, and would do so
    silently on precisely the boards where something is already wrong.

    How a regression manifests: no visible failure -- installs keep working by
    quietly downloading from the index again, so the guarantee is gone while
    every symptom that would reveal it is absent.
    """
    text = POSTINST.read_text()

    assert '--no-index --find-links "$WHEELS_DIR"' in text, (
        "postinst must install requirements from the vendored wheelhouse"
    )

    network_installs = [
        line.strip()
        for line in text.splitlines()
        if re.search(r"pip['\"]?\s+install", line)
        and "--no-index" not in line
        and not line.strip().startswith("#")
    ]
    assert network_installs == [], (
        f"postinst still has pip installs that can reach the network: {network_installs}"
    )
