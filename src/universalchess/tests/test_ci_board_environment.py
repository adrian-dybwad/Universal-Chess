# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""CI tests the code in the environment a board installs, not one pip assembles.

Why these tests exist
---------------------
The board test job used to run in ``python:<version>-slim`` and ``pip install``
each library unpinned, so CI tested the newest PyPI releases while a board runs
Debian's packages plus the vendored wheel lock. The gap hid real failures: no
published build ever installed on Bookworm, chess 2.0 and SQLAlchemy 2.1 broke
tests no board could reach, and a test relied on ``pgrep`` from procps, which
the package does not depend on. The job now runs in the Debian image, installs
the Python packages the ``.deb`` depends on from that release's archive, builds
the venv from the lock the way the postinst does, and runs pytest from that
venv.
"""

from __future__ import annotations

import re

import pytest

from universalchess.tests.ci_workflow import (
    REPO_ROOT,
    board_matrix_entries,
    board_test_job,
    step_scripts,
)

INSTALLER = REPO_ROOT / "scripts" / "ci-install-board-python.sh"
DEBIAN_PACKAGES_INSTALLER = REPO_ROOT / "scripts" / "install-board-debian-packages.sh"
POSTINST = REPO_ROOT / "packaging" / "deb-root" / "DEBIAN" / "postinst"
INSTALLER_PATH_IN_WORKFLOW = "scripts/ci-install-board-python.sh"
BOARD_VENV = "/opt/board-venv"


def _postinst_pip_install_flags() -> str:
    """Return the flags the postinst passes to the venv's ``pip install``."""
    match = re.search(r'/bin/pip" install (--[^"$]*)"\$WHEELS_DIR"', POSTINST.read_text())
    assert match, "postinst no longer installs the venv with a recognisable pip command"
    return match.group(1).strip()


def test_the_board_job_runs_in_the_debian_image_of_each_release_it_names():
    """Each matrix entry names a Debian release and the Python that release ships.

    Failure: the container is not ``debian:${{ matrix.debian }}`` (a
    ``python:*-slim`` image again, whose libraries come from PyPI), an entry
    lacks its release or Python version, or no step asserts that the release's
    interpreter is the version the entry claims -- so the matrix label could
    drift from what actually ran.
    """
    job = board_test_job()
    assert job["container"] == "debian:${{ matrix.debian }}"
    entries = board_matrix_entries()
    assert entries
    for entry in entries:
        assert set(entry) == {"debian", "python-version"}, entry
    assert any(
        "matrix.python-version" in script and "sys.version_info" in script
        for script in step_scripts(job)
    ), "no step checks the release's python3 against matrix.python-version"


@pytest.mark.parametrize(
    ("description", "pattern"),
    [
        ("a direct pip install", r"\bpip3? install\b"),
        ("a pip module install", r"-m pip install\b"),
    ],
)
def test_the_board_job_installs_nothing_from_pypi_beyond_the_lock(description, pattern):
    """The job's only installer is the board installer; no step pip-installs.

    Failure: a step runs ``pip install`` itself, which resolves against PyPI
    and tests a library version no board has (the ``description`` names the
    form found).
    """
    scripts = step_scripts(board_test_job())
    offending = [script for script in scripts if re.search(pattern, script)]
    assert not offending, f"{description} in the board job: {offending}"
    assert any(INSTALLER_PATH_IN_WORKFLOW in script for script in scripts)


def test_the_board_job_runs_pytest_from_the_board_venv():
    """pytest runs with the venv the installer built, so it sees the board's packages.

    Failure: a pytest step runs some other interpreter (a bare ``pytest`` on
    PATH), so the tests import a different set of packages than the board's
    venv holds.
    """
    pytest_scripts = [script for script in step_scripts(board_test_job()) if "pytest" in script]
    assert pytest_scripts
    for script in pytest_scripts:
        assert f"{BOARD_VENV}/bin/python -m pytest" in script, script
    install_scripts = [
        script for script in step_scripts(board_test_job()) if INSTALLER_PATH_IN_WORKFLOW in script
    ]
    assert all(BOARD_VENV in script for script in install_scripts)


def test_the_installer_takes_its_debian_packages_from_the_package_depends():
    """apt resolves the ``.deb``'s own Depends entries, constraints included.

    Failure: the Debian-package step lists packages of its own, which drift
    from the control file, or drops the version constraints -- so CI could pass
    on a release whose python3 is older than the package allows -- or the board
    installer stops running that step.
    """
    debian_packages = DEBIAN_PACKAGES_INSTALLER.read_text()
    assert "packaging/deb-root/DEBIAN/control" in debian_packages
    assert "apt-get satisfy" in debian_packages
    assert DEBIAN_PACKAGES_INSTALLER.name in INSTALLER.read_text()


def test_the_installer_builds_the_venv_the_way_the_postinst_does():
    """The venv sees the system packages and installs offline from the lock's wheels.

    Failure: the installer's venv or pip flags differ from the postinst's --
    without ``--system-site-packages`` the Debian packages are invisible, and
    without ``--no-index`` pip could fetch what the lock does not name.
    """
    installer = INSTALLER.read_text()
    assert "python3 -m venv --system-site-packages" in POSTINST.read_text()
    assert "python3 -m venv --system-site-packages" in installer
    assert f'/bin/pip" install {_postinst_pip_install_flags()}' in installer
    assert "--require-hashes" in installer
    assert "src/universalchess/setup/pinned/requirements.txt" in installer
    assert "src/universalchess/setup/requirements.txt" in installer
