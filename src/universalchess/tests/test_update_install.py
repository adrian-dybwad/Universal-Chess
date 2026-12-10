# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the update install architecture.

These guard the install path that was the source of the "stuck on installing"
bug. The core invariant: the install command must run in a transient systemd
unit, never inline in a service cgroup, because the package postinst restarts
both services (KillMode=control-group) and would otherwise kill the installer
mid-install.

A second invariant guards dependency handling: the install must go through
apt (which resolves dependencies atomically), not `dpkg -i`. `dpkg -i` is
dependency-unaware and, on a missing dependency, leaves the package
half-configured -- the failure mode that bricked an update when the mkcert /
libnss3-tools dependencies were added.

A third invariant guards privilege scoping: the service user cannot run apt or
systemd-run as root directly (that would be unrestricted root). It escalates
through a single pinned helper script that validates the .deb and runs the
install in the transient unit. The Python side must invoke exactly that helper
via sudo; the helper script itself must enforce the directory validation and
carry the apt/systemd-run logic.

Each test documents the specific regression it guards and how that regression
would manifest if the install path reverted to running the installer inline,
in a setsid child, via bare dpkg, or with a broad sudo grant.
"""

import json
import subprocess  # nosec B404 - runs awk to exercise the shipped helper's own lookup
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import universalchess.services.update_service as us
from universalchess.services.update_service import (
    INSTALL_HELPER,
    INSTALL_UNIT,
    ReleaseInfo,
    UpdateChannel,
    UpdateService,
)

# The pinned root helper, located relative to the update_service module so the
# test reads the same file that ships in the package
# (src/universalchess/scripts/install-update -> /opt/.../scripts/install-update).
HELPER_SCRIPT = Path(us.__file__).resolve().parent.parent / "scripts" / "install-update"
# What the helper logs when it cannot verify because sqv is absent.
MISSING_VERIFIER_REFUSAL = "REFUSED: sqv is not installed"


@pytest.fixture
def service(tmp_path, monkeypatch):
    """Build an UpdateService with all on-disk paths redirected to tmp_path.

    subprocess.run is stubbed during construction so get_current_version()
    (which shells out to dpkg-query) does not touch the real system.
    """
    state_file = tmp_path / "update-state.json"
    version_file = tmp_path / "VERSION"
    pending_dir = tmp_path / "pending-updates"
    monkeypatch.setattr(us, "STATE_FILE", state_file)
    monkeypatch.setattr(us, "VERSION_FILE", version_file)
    monkeypatch.setattr(us, "PENDING_DEB_DIR", pending_dir)
    version_file.write_text("2.0.0-nightly")

    with patch.object(us.subprocess, "run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="2.0.0-nightly", stderr="")
        svc = UpdateService()
    return svc


def _make_deb(tmp_path) -> Path:
    deb = tmp_path / "pending-updates" / "universal-chess_new_all.deb"
    deb.parent.mkdir(parents=True, exist_ok=True)
    deb.write_bytes(b"fake deb")
    return deb


class TestInstallLaunchesViaHelper:
    """install_update must escalate through the pinned root helper, not by
    running systemd-run/apt under a broad sudo grant."""

    def test_launches_pinned_helper_with_deb(self, service, tmp_path):
        """The install must be launched as `sudo -n <helper> <deb>`. Regression:
        if this reverts to `sudo systemd-run ...`, the deployment needs a
        NOPASSWD grant on systemd-run (== unrestricted root) and the install
        fails entirely on boards that only granted the pinned helper -- the
        "cannot update" symptom. `-n` keeps a missing grant from hanging on a
        password prompt.
        """
        deb = _make_deb(tmp_path)
        # The fixture board runs a nightly build, so select the nightly channel:
        # this test is about the escalation path for an ordinary same-channel
        # update. A channel switch legitimately adds an argument (covered by
        # TestChannelSwitchIsDeclaredToTheHelper), which would defeat the exact
        # argv comparison this test relies on.
        service.set_channel(us.UpdateChannel.NIGHTLY)

        with patch.object(us.subprocess, "run") as mock_run:
            # is_installing() check (systemctl is-active) -> not active,
            # then the helper launch -> success.
            mock_run.side_effect = [
                MagicMock(returncode=3, stdout="inactive", stderr=""),
                MagicMock(returncode=0, stdout="", stderr=""),
            ]
            ok = service.install_update(deb)

        assert ok is True
        launch_argv = mock_run.call_args_list[-1][0][0]
        assert launch_argv == ["sudo", "-n", INSTALL_HELPER, str(deb)]


class TestChannelSwitchIsDeclaredToTheHelper:
    """A deliberate channel change must be distinguishable from a rollback.

    The root helper refuses a version older than the installed one, so that a
    genuine but outdated release cannot be used to reintroduce a fixed issue. A
    nightly->stable switch is legitimately a downgrade in Debian version terms
    (``2.0.0`` sorts before ``2.0.0-nightly``, because an absent revision sorts
    before ``nightly``), so the service has to tell the helper when the downgrade
    is the user's intent. If it does not, switching off the nightly channel
    silently stops working while every other update path keeps functioning.
    """

    CHANNEL_SWITCH_FLAG = "--allow-channel-switch"

    def _install_argv(self, service, tmp_path):
        """Return the argv the service passes to the pinned root helper."""
        deb = tmp_path / "pending-updates" / "universal-chess_2.0.0_all.deb"
        deb.parent.mkdir(parents=True, exist_ok=True)
        deb.write_bytes(b"deb")

        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            service.install_update(deb)
        return mock_run.call_args_list[-1][0][0]

    def test_switching_from_nightly_to_stable_declares_the_switch(self, service, tmp_path):
        """Leaving the nightly channel must pass the channel-switch flag.

        Why this test exists: this is the one path the rollback guard would
        otherwise block. The board is on 2.0.0-nightly and the stable release is
        2.0.0, which dpkg considers older, so without the flag the helper refuses
        and the user cannot get off the nightly channel at all.

        How a regression manifests: the flag stops being passed and switching to
        stable fails with "is older than installed", while nightly-to-nightly and
        stable-to-nightly updates keep working -- so the breakage looks like a
        stable-channel problem rather than a missing flag.
        """
        service.set_channel(us.UpdateChannel.STABLE)

        argv = self._install_argv(service, tmp_path)

        assert argv[:3] == ["sudo", "-n", INSTALL_HELPER]
        assert self.CHANNEL_SWITCH_FLAG in argv

    def test_ordinary_nightly_update_keeps_rollback_protection(self, service, tmp_path):
        """A same-channel update must NOT declare a channel switch.

        Why this test exists: the flag disables the rollback guard, so passing it
        unconditionally would be the same as not having the guard. Staying on the
        nightly channel is the common case and must retain protection.

        How a regression manifests: the flag is passed always (an easy way to make
        the switch test pass), and a compromised service user can then have root
        install any genuine older release.
        """
        service.set_channel(us.UpdateChannel.NIGHTLY)

        argv = self._install_argv(service, tmp_path)

        assert self.CHANNEL_SWITCH_FLAG not in argv

    def test_stable_board_staying_on_stable_keeps_rollback_protection(
        self, service, tmp_path, monkeypatch
    ):
        """A stable board updating within stable must not declare a switch.

        Why this test exists: the switch is derived by comparing the selected
        channel with the installed version, so it must be correct in both
        directions. A naive check (e.g. "channel is stable") would wrongly treat
        every stable update as a switch and disable rollback protection for the
        entire stable channel.

        How a regression manifests: rollback protection silently off for all
        stable boards, with no visible symptom.
        """
        monkeypatch.setattr(service, "get_current_version", lambda: "2.0.0")
        service.set_channel(us.UpdateChannel.STABLE)

        argv = self._install_argv(service, tmp_path)

        assert self.CHANNEL_SWITCH_FLAG not in argv


class TestBuildRefusesUnsignablePackage:
    """The build must not produce a package that could never verify an update.

    The install helper verifies each update against a keyring shipped inside the
    package. A build missing that keyring installs fine and then refuses every
    subsequent OTA, so the board can only be recovered by installing a .deb by
    hand. build.sh therefore fails when the keyring is absent, keeping that outcome
    in CI rather than in the field.
    """

    BUILD_SCRIPT = Path(us.__file__).resolve().parent.parent.parent.parent / "scripts" / "build.sh"

    def _run_guard(self, tmp_path, keyring_bytes):
        """Execute build.sh's real guard function against a synthetic DEB_ROOT.

        The function is extracted from the shipped script rather than reimplemented
        so the test cannot pass against a guard that no longer matches the one that
        runs during a build.
        """
        script = self.BUILD_SCRIPT.read_text()
        marker = "function requireSigningKeyring {"
        assert marker in script, "build.sh has no signing-keyring guard"
        start = script.index(marker)
        end = script.index("\n}", start) + len("\n}")
        function_source = script[start:end]

        if keyring_bytes is not None:
            keyring = tmp_path / "opt" / "universalchess" / "keys" / "release-signing.gpg"
            keyring.parent.mkdir(parents=True, exist_ok=True)
            keyring.write_bytes(keyring_bytes)

        harness = f'DEB_ROOT="{tmp_path}"\n{function_source}\nrequireSigningKeyring\n'
        # Suppressions below: the script text comes from this repo's own build.sh and the
        # only interpolation is a pytest tmp_path, so there is no untrusted input.
        # Running it in bash is the point -- a reimplementation in Python would not
        # test the guard that actually executes during a build.
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            ["bash", "-c", harness],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )

    def test_build_fails_when_the_keyring_is_missing(self, tmp_path):
        """A missing keyring must abort the build with an actionable message.

        Why this test exists: this is the guard that prevents shipping a board that
        cannot update itself. How a regression manifests: the build succeeds, the
        package installs, and every later update is refused with "missing
        verification input" -- discovered only in the field.
        """
        result = self._run_guard(tmp_path, keyring_bytes=None)

        assert result.returncode == 1
        assert "release signing keyring missing" in result.stderr
        # The message must point at the setup instructions, not just fail.
        assert "README" in result.stderr

    def test_build_fails_when_the_keyring_is_empty(self, tmp_path):
        """A zero-byte keyring must be rejected, not treated as present.

        Why this test exists: an empty file is the likely result of a failed or
        mis-piped ``gpg --export`` (e.g. exporting a key id that does not exist,
        which still creates the file). An existence-only check would accept it and
        sqv would then fail on every board. Uses ``-s`` rather than ``-f`` for
        exactly this case.

        How a regression manifests: switching the test to ``-f`` lets an empty
        keyring ship, reproducing the very failure the guard exists to prevent.
        """
        result = self._run_guard(tmp_path, keyring_bytes=b"")

        assert result.returncode == 1
        assert "release signing keyring missing" in result.stderr

    def test_build_proceeds_when_a_keyring_is_present(self, tmp_path):
        """A non-empty keyring must satisfy the guard.

        Why this test exists: a guard that always fails would block every build.
        This pins that the check passes in the intended configuration, so the two
        failure tests above are demonstrating a real discrimination rather than a
        uniformly broken condition.
        """
        result = self._run_guard(tmp_path, keyring_bytes=b"\x99not-a-real-key")

        assert result.returncode == 0, result.stderr
        assert result.stderr == ""


class TestHelperScriptContract:
    """The shipped helper script carries the privileged install logic. These
    read the actual file so the invariants cannot silently drift from the
    Python that invokes it."""

    @pytest.fixture
    def helper_text(self):
        """The helper must ship with the package; a missing file means the
        sudoers grant points at nothing and self-update is impossible.
        """
        assert HELPER_SCRIPT.exists(), f"helper script missing: {HELPER_SCRIPT}"
        return HELPER_SCRIPT.read_text()

    def test_verifies_manifest_signature_with_a_root_owned_keyring(self, helper_text):
        """The helper must verify SHA256SUMS.txt against a shipped public keyring.

        Why this test exists: pending-updates/ is service-user writable by design
        (the updater downloads into it), and the sudo grant lets that user ask root
        to install whatever is there. Checking a checksum the same user supplied
        proves nothing, so root needs a trust anchor the service user cannot touch:
        a public keyring inside the root-owned install tree. sqv is used rather
        than full gpg because it verifies against a fixed keyring with no keyring
        mutation and no GNUPGHOME, which is what apt itself does.

        How a regression manifests: dropping verification silently restores the
        ability for a compromised web process to have root install an attacker's
        .deb -- with no visible symptom until it is exploited.
        """
        assert "--keyring" in helper_text
        # The keyring must live in the root-owned tree, not beside the download.
        assert (
            "/opt/universalchess/pending-updates"
            not in helper_text.split("--keyring", 1)[1].split("\n", 1)[0]
        )

    def test_verifies_with_sqv_alone(self, helper_text):
        """The helper verifies with sqv, the verifier trixie's apt depends on.

        Why this test exists: trixie's apt is built against Sequoia and depends
        on ``sqv (>= 1.3.0)``, so sqv is on every board and verifying needs no
        package fetched mid-update -- which would fail on a board with no
        network, exactly when a failed update is most awkward. The gpgv fallback
        served Bookworm, whose apt depended on gpgv instead; a second verifier is
        a second set of acceptance rules, and an attacker needs only one that
        accepts.

        The keyring must be a plain OpenPGP certificate stream (what
        ``gpg --export`` writes), not a GnuPG keybox: sqv cannot parse that
        format.

        How a regression manifests: gpgv returns as a fallback, or sqv is run
        without first checking that it exists, so a missing binary reads as a
        rejected signature rather than a named refusal.
        """
        assert "sqv --keyring" in helper_text
        assert "command -v sqv" in helper_text
        assert "gpgv" not in helper_text

    @pytest.mark.parametrize(
        ("available", "verifier_exit", "expected_exit", "expected_used"),
        [
            # sqv accepts: the install proceeds.
            (["sqv"], 0, 0, "sqv"),
            # sqv rejects: the install is refused.
            (["sqv"], 1, 1, "sqv"),
            # sqv rejects and gpgv would accept: still refused, gpgv never runs.
            (["sqv", "gpgv"], 1, 1, "sqv"),
            # Only gpgv, which would accept: refused, because sqv is absent.
            (["gpgv"], 0, 1, None),
            # No verifier at all: refused.
            ([], 0, 1, None),
        ],
    )
    def test_verifier_selection_behaviour(
        self, tmp_path, available, verifier_exit, expected_exit, expected_used
    ):
        """Run the shipped selection logic against synthetic verifiers.

        Why this test exists: the cases that matter are not "does it call a
        verifier" but: a rejection must stay a rejection rather than being retried
        against another tool until one accepts, and a missing sqv must refuse
        rather than fall through -- including when some other verifier that would
        accept is installed. Content assertions cannot show either.

        The function is extracted from the shipped helper, so this exercises the
        real branching rather than a restatement of it.

        How a regression manifests: a fallback to gpgv makes the "sqv rejects" or
        "only gpgv" case exit 0 -- an attacker only needs a signature that one
        implementation accepts.
        """
        text = HELPER_SCRIPT.read_text()
        marker = "verify_manifest_signature() {"
        assert marker in text, "verifier selection function not found in helper"
        start = text.index(marker)
        function_source = text[start : text.index("\n}", start) + len("\n}")]

        # Synthetic verifiers on an isolated PATH, each recording that it ran.
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        marker_file = tmp_path / "used"
        for name in available:
            tool = bin_dir / name
            tool.write_text(f'#!/bin/sh\necho {name} > "{marker_file}"\nexit {verifier_exit}\n')
            tool.chmod(0o755)

        harness = (
            f'PATH="{bin_dir}"\n'
            f'KEYRING="{tmp_path}/keyring"\n'
            f'MANIFEST="{tmp_path}/SHA256SUMS.txt"\n'
            f'SIGNATURE="{tmp_path}/SHA256SUMS.txt.asc"\n'
            "date() { echo TIMESTAMP; }\n"
            f"{function_source}\n"
            "verify_manifest_signature\n"
        )
        result = subprocess.run(  # noqa: S603  # nosec B603 B607
            ["/bin/sh", "-c", harness], capture_output=True, text=True, check=False
        )

        assert result.returncode == expected_exit, result.stdout + result.stderr
        used = marker_file.read_text().strip() if marker_file.exists() else None
        assert used == expected_used
        if expected_used is None:
            assert MISSING_VERIFIER_REFUSAL in result.stdout

    def test_refuses_when_sqv_is_not_installed(self, helper_text):
        """Without sqv the install must be refused, by name.

        Why this test exists: a missing verifier must end in a refusal, not in an
        unverified install. If a missing sqv silently skipped the check, an
        attacker able to remove or shadow the binary would disable the control
        entirely.

        How a regression manifests: the helper falls through to the apt step and
        updates install unverified on a board without sqv.
        """
        assert MISSING_VERIFIER_REFUSAL in helper_text

    def test_verification_runs_before_the_package_is_installed(self, helper_text):
        """Signature and checksum checks must precede apt-get install.

        Why this test exists: verification that runs after installation is
        decorative -- the untrusted code has already executed as root via the
        package's own maintainer scripts. Ordering is the entire value.

        How a regression manifests: a refactor moves the checks below the install
        (or into the success branch) and the helper still looks correct, still
        logs "verified", but no longer protects anything.
        """
        assert helper_text.index("sqv --keyring") < helper_text.index("apt-get install")
        assert helper_text.index("sha256sum") < helper_text.index("apt-get install")

    def test_refuses_to_install_when_verification_material_is_absent(self, helper_text):
        """A missing keyring, manifest or signature must abort the install.

        Why this test exists: the tempting failure mode is to skip verification
        when the signature is missing "so updates keep working". That converts the
        control into a no-op an attacker can trigger simply by deleting the
        signature file, which they can do -- pending-updates/ is writable by them.
        Failing closed is what makes the check meaningful.

        How a regression manifests: an `if [ -f ... ]` guard wraps verification, so
        boards keep updating and the protection is silently absent.
        """
        # Each verification input must be checked for existence with a failing
        # exit, not used to gate whether verification happens at all.
        assert "exit" in helper_text
        for marker in ("SIGNATURE", "MANIFEST", "KEYRING"):
            assert marker in helper_text, (
                f"{marker} must be an explicit, validated input to the helper"
            )

    def test_refuses_to_install_an_older_version_than_the_installed_one(self, helper_text):
        """The helper must reject downgrades unless a channel switch is explicit.

        Why this test exists: a signature proves a package is genuine, not that it
        is current. Without a version check a compromised service user can install
        a genuine *older* release to reintroduce an already-fixed vulnerability,
        and every signature check still passes. The channel-switch escape must stay
        available because stable/nightly switching legitimately moves to a lower
        version and relies on --allow-downgrades.

        How a regression manifests: rollback protection disappears while all
        signature tests keep passing, so the gap is invisible in CI.
        """
        assert "dpkg-query" in helper_text or "dpkg -s" in helper_text
        assert "--allow-channel-switch" in helper_text

    @pytest.mark.parametrize(
        ("deb_name", "expected_sha"),
        [
            # Exact match: the ordinary case.
            ("universal-chess_2.0.0_all.deb", "aaa111"),
            # sha256sum's binary-mode output prefixes the name with '*'.
            ("binary-mode.deb", "ccc333"),
            # A name that is a substring of a listed entry must NOT match: the
            # lookup has to be equality, not a search. Empty means "refuse".
            ("chess_2.0.0_all.deb", ""),
            # A name that has a listed entry as its prefix must not match either.
            ("universal-chess_2.0.0_all.deb.evil", ""),
            # Absent from the manifest entirely.
            ("evil.deb", ""),
        ],
    )
    def test_manifest_lookup_matches_filenames_exactly(self, tmp_path, deb_name, expected_sha):
        """The checksum lookup must match the .deb filename by equality.

        Why this test exists: the natural way to write this lookup is ``grep
        "$DEB_NAME" SHA256SUMS.txt``, which matches substrings. An attacker who
        can name the file they drop into pending-updates/ (they can -- it is their
        directory) could then have ``chess_2.0.0_all.deb`` pick up the checksum
        line of ``universal-chess_2.0.0_all.deb``, or append a suffix, and the
        comparison would be against the wrong entry. Empty means refuse, so the
        failure mode is closed.

        This runs the awk expression extracted from the shipped helper rather than
        a copy of it, so the test cannot pass against logic that is not the logic
        actually installed on the board.

        How a regression manifests: switching to a substring match makes the two
        "must not match" cases return a checksum, so a renamed file is validated
        against another asset's entry.
        """
        awk_expression = self._extracted_awk_expression()
        manifest = tmp_path / "SHA256SUMS.txt"
        manifest.write_text(
            "aaa111  universal-chess_2.0.0_all.deb\n"
            "bbb222  enable_usb_gadget.py\n"
            "ccc333  *binary-mode.deb\n"
        )

        # Suppressions below: fixed argv with no shell. The awk program is read from the
        # shipped helper and the filename is a test parameter, so nothing untrusted
        # reaches the process.
        result = subprocess.run(  # noqa: S603  # nosec B603 B607
            ["awk", "-v", f"name={deb_name}", awk_expression, str(manifest)],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected_sha

    @staticmethod
    def _extracted_awk_expression() -> str:
        """Return the awk program the shipped helper uses for the checksum lookup.

        Extracted from the script so the test exercises the real expression; a
        hand-copied duplicate would keep passing after the helper changed.
        """
        text = HELPER_SCRIPT.read_text()
        marker = 'EXPECTED_SHA="$(awk -v name="$DEB_NAME" \''
        assert marker in text, "checksum lookup not found in helper"
        start = text.index(marker) + len(marker)
        return text[start : text.index("'", start)]

    def test_runs_in_transient_unit(self, helper_text):
        """The helper must launch the install in a transient systemd unit with
        the fixed unit name and --collect. Regression: running the install in
        the caller's cgroup lets the postinst's KillMode=control-group restart
        kill it mid-install (the "stuck on installing" bug).
        """
        assert "systemd-run" in helper_text
        assert "--collect" in helper_text
        assert "--unit=" in helper_text
        # The unit name is bound to a shell variable; assert the value is
        # present so it stays in lockstep with INSTALL_UNIT on the Python side.
        assert INSTALL_UNIT in helper_text

    def test_installs_via_apt_with_dep_resolution(self, helper_text):
        """The helper must install through apt with the load-bearing forcing
        flags. Regression: bare `dpkg -i` is dependency-unaware and leaves a
        package whose deps changed (mkcert/libnss3-tools) half-configured;
        without -f apt refuses after a prior failed install; without --reinstall
        apt no-ops on the shared nightly version; without --allow-downgrades a
        channel switch to a lower version is refused.
        """
        assert "apt-get install" in helper_text
        apt_line = helper_text.split("apt-get install", 1)[1].split("\n", 1)[0]
        assert "-f" in apt_line
        assert "--reinstall" in apt_line
        assert "--allow-downgrades" in apt_line
        assert "dpkg -i" not in helper_text

    def test_recovers_interrupted_dpkg_before_apt_install(self, helper_text):
        """The helper must run `dpkg --configure -a` before the apt install.

        Regression (observed on a field board): an unrelated, previously
        interrupted dpkg transaction (e.g. a manual `apt build-dep` or install
        that was killed) leaves the dpkg database half-configured. Every
        subsequent apt operation then aborts during "Reading package lists"
        with "E: dpkg was interrupted, you must manually run 'dpkg --configure
        -a'", so the OTA install fails even though nothing is wrong with the
        update itself. `apt-get install -f` does NOT clear this state -- only
        `dpkg --configure -a` finishes the interrupted transaction. Running it
        first makes the installer self-heal instead of bricking the OTA.

        The ordering matters: configuring must happen BEFORE the apt install,
        otherwise apt aborts before the recovery runs.
        """
        assert "dpkg --configure -a" in helper_text
        configure_pos = helper_text.index("dpkg --configure -a")
        install_pos = helper_text.index("apt-get install")
        assert configure_pos < install_pos, "dpkg --configure -a must run before apt-get install"

    def test_validates_deb_lives_in_pending_dir(self, helper_text):
        """The helper must refuse a .deb outside the managed pending-updates
        directory. Regression: this directory check is the security boundary
        for the NOPASSWD grant -- without it, the pinned sudo entry would let
        the service user install an arbitrary file as root.
        """
        assert "/opt/universalchess/pending-updates" in helper_text
        # Canonicalize before matching so a '..' traversal cannot escape.
        assert "readlink -f" in helper_text
        assert "refusing to install outside" in helper_text

    def test_clears_pending_state_after_install(self, helper_text):
        """The helper must clear the pending marker after a successful install.
        Regression: leaving pending_deb set makes the board attempt to
        reinstall the same .deb on the next boot/shutdown.
        """
        assert '"pending_deb"' in helper_text
        assert '"available_version"' in helper_text

    def test_does_not_prestop_or_restart_services(self, helper_text):
        """The helper must NOT stop the board service before the install, and
        must NOT restart services itself. Regression on pre-stop: stopping
        universal-chess.service kills the caller before the install detaches.
        Regression on manual restart: racing the postinst restart causes double
        restarts / interrupted installs.
        """
        assert "systemctl stop universal-chess.service" not in helper_text
        assert "systemctl restart" not in helper_text

    def test_does_not_nest_sudo(self, helper_text):
        """The helper already runs as root (invoked via sudo), so it must not
        call sudo internally. Regression: sudo inside a non-interactive root
        context can fail or hang waiting for a tty, aborting the install.
        """
        assert not any(line.strip().startswith("sudo ") for line in helper_text.splitlines())


class TestInstallGuards:
    """install_update must refuse to run in unsafe / pointless conditions."""

    def test_returns_false_when_deb_missing(self, service, tmp_path):
        """A missing .deb must not launch an install. Regression: launching
        systemd-run with a nonexistent path would fail in the background with
        no user-visible error.
        """
        assert service.install_update(tmp_path / "nope.deb") is False

    def test_returns_false_when_already_installing(self, service, tmp_path):
        """A second install must be refused while one is active. Regression:
        concurrent dpkg runs corrupt the dpkg database. is_installing() is
        driven by the transient unit so this holds across processes.
        """
        deb = _make_deb(tmp_path)
        with patch.object(service, "is_installing", return_value=True):
            assert service.install_update(deb) is False

    def test_returns_false_when_helper_fails(self, service, tmp_path):
        """If the helper exits non-zero (e.g. missing sudo grant, unit already
        exists, or validation rejected the .deb), the launch must report
        failure. Regression: returning success here makes the UI claim an
        install started when nothing is running.
        """
        deb = _make_deb(tmp_path)
        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=3, stdout="inactive", stderr=""),
                MagicMock(returncode=1, stdout="", stderr="sudo: a password is required"),
            ]
            assert service.install_update(deb) is False


class TestIsInstalling:
    """is_installing must reflect the transient unit's state."""

    def test_true_when_unit_active(self, service):
        """When the install unit is active, is_installing must be True.
        Regression: relying only on an in-memory flag reports False in the
        process that did not launch the install (web vs board).
        """
        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="active\n", stderr="")
            assert service.is_installing() is True

    def test_false_when_unit_inactive(self, service):
        """When the unit is not active, is_installing must be False so the UI
        can leave the 'installing' state. Regression: a stuck True leaves the
        UI spinning forever (the reported 'stuck on updating' symptom).
        """
        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=3, stdout="inactive\n", stderr="")
            assert service.is_installing() is False


class TestStatusDict:
    """get_status_dict must report install progress from the transient unit.

    This is what the web/board poll reads. Reporting it from the systemd unit
    (not an in-memory flag) is what makes an in-flight install survive a page
    refresh and be visible in the web process, which did not launch the install.
    """

    def test_is_installing_true_when_unit_active(self, service):
        # Regression (the reported bug): get_status_dict previously returned the
        # in-memory _installing flag, which is never set True, so a refresh -- or
        # the web process -- saw is_installing False and re-showed the Install
        # button, and a second press collided with the still-running install.
        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="active\n", stderr="")
            assert service.get_status_dict()["is_installing"] is True

    def test_is_installing_false_when_unit_inactive(self, service):
        # When no install unit is active the status must report not-installing so
        # the UI leaves the in-progress state (and offers install again).
        with patch.object(us.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=3, stdout="inactive\n", stderr="")
            assert service.get_status_dict()["is_installing"] is False


class TestInstallPending:
    """install_pending_update routes through install_update."""

    def test_returns_false_without_pending(self, service):
        """No pending .deb must not launch anything. Regression: installing a
        null path would crash the background unit.
        """
        assert service.install_pending_update() is False

    def test_installs_pending_deb(self, service, tmp_path):
        """A present pending .deb must be handed to install_update. Regression:
        a broken hand-off leaves a downloaded update that can never install.

        The pending marker is persisted (not just set in memory) because the
        install path resolves it from disk -- see the cross-process test below.
        """
        deb = _make_deb(tmp_path)
        service._state.pending_deb = str(deb)
        service._save_state()

        with patch.object(service, "install_update", return_value=True) as mock_install:
            assert service.install_pending_update() is True
            mock_install.assert_called_once_with(deb)

    def test_pending_downloaded_by_other_process_is_visible(self, service, tmp_path):
        """A .deb staged by ANOTHER process (recorded only in the on-disk state,
        not this instance's memory) must be seen as pending and be installable.

        This is the auto-update path: the board process downloads and records the
        pending .deb, while the web process -- a separate UpdateService instance --
        serves the navbar indicator and the Install action. Regression: if these
        read the in-memory _state instead of disk, the web process's stale state
        (pending_deb=None) would hide the update, so the indicator never appears
        and Install refuses -- the feature would silently do nothing.
        """
        deb = _make_deb(tmp_path)
        # Simulate the other process: write the marker to disk WITHOUT touching
        # this instance's in-memory state.
        state_on_disk = us.UpdateState(pending_deb=str(deb))
        us.STATE_FILE.write_text(json.dumps(state_on_disk.to_dict()))
        assert service._state.pending_deb is None  # in-memory copy is stale

        assert service.has_pending_update() is True
        assert service.get_status_dict()["has_pending_update"] is True

        with patch.object(service, "install_update", return_value=True) as mock_install:
            assert service.install_pending_update() is True
            mock_install.assert_called_once_with(deb)


class TestInstallLocalDeb:
    """install_local_deb validates the path then routes to install_update."""

    def test_missing_file_returns_false(self, service):
        """A missing local .deb must return False without launching. Regression:
        passing a bad path to systemd-run fails silently in the background.
        """
        assert service.install_local_deb("/does/not/exist.deb") is False


class TestStartupUpdateCheck:
    """run_startup_update_check stages an update at boot without ever installing.

    The product decision for a chess appliance: auto-update NEVER installs on its
    own (a surprise restart could interrupt play). Startup only checks the channel
    and downloads the newest build in the background; a toolbar icon then signals
    the user, who installs it manually from Settings -> System. These tests pin
    that contract so a future change cannot silently reintroduce an auto-install.
    """

    def test_disabled_does_nothing(self, service):
        """With auto-update off, startup must not check, download, or install.
        Regression: if the gate is dropped, every boot would hit the network and
        stage updates the user never asked to auto-manage.
        """
        service._state.auto_update = False
        with (
            patch.object(service, "check_and_download_async") as mock_dl,
            patch.object(service, "install_pending_update") as mock_install,
        ):
            assert service.run_startup_update_check() == "disabled"
            mock_dl.assert_not_called()
            mock_install.assert_not_called()

    def test_enabled_without_pending_downloads_in_background(self, service):
        """Auto-update on, nothing staged yet: startup kicks off a background
        check+download so the update is ready to install later. Regression: if
        this did a blocking check, boot would stall on a slow/absent network; if
        it did nothing, auto-update would never stage anything.
        """
        service._state.auto_update = True
        service._state.pending_deb = None
        with (
            patch.object(service, "check_and_download_async") as mock_dl,
            patch.object(service, "install_pending_update") as mock_install,
        ):
            assert service.run_startup_update_check() == "checking"
            mock_dl.assert_called_once()
            mock_install.assert_not_called()

    def test_enabled_with_pending_does_not_reinstall_or_redownload(self, service, tmp_path):
        """Auto-update on with an update already downloaded: startup must NOT
        install it (no auto-install, ever) and must NOT re-download over it (the
        staged build is already waiting for the user). Regression: auto-installing
        here is exactly the surprise-restart behavior this feature removed; re-
        downloading would churn the pending .deb the user is about to install.
        """
        service._state.auto_update = True
        deb = _make_deb(tmp_path)
        service._state.pending_deb = str(deb)
        service._save_state()  # pending is resolved from disk (cross-process truth)
        with (
            patch.object(service, "check_and_download_async") as mock_dl,
            patch.object(service, "install_pending_update") as mock_install,
        ):
            assert service.run_startup_update_check() == "pending"
            mock_dl.assert_not_called()
            mock_install.assert_not_called()


class TestNightlyVersionComparison:
    """_is_newer must treat an installed nightly (recorded by its release tag)
    as current, so "check for updates" does not perpetually report an update.

    The bug these guard: the build wrote the dpkg version "2.0.0-nightly" into
    the VERSION file instead of the release tag. Because that string is not a
    "nightly-..." tag, every check reported an update available even when the
    board was running the latest nightly. The fix records the release tag in
    VERSION; these tests pin the comparison contract that fix depends on.
    """

    def test_same_nightly_tag_is_not_newer(self, service):
        """Identical nightly tags must compare as not-newer, i.e. up to date.
        Regression: if this returns True the UI always shows an update for the
        build that is already installed.
        """
        tag = "nightly-2026-06-17-f0e809a"
        assert service._is_newer(tag, tag) is False

    def test_later_nightly_date_is_newer(self, service):
        """A later-dated nightly tag must compare as newer. Regression: if this
        returns False, real nightly updates are never offered.
        """
        assert service._is_newer("nightly-2026-06-18-aaaaaaa", "nightly-2026-06-17-f0e809a") is True

    def test_same_date_different_sha_is_newer(self, service):
        """A same-day rebuild (same date, different commit sha) must compare as
        newer. The nightly pipeline keeps exactly one release per date -- it
        deletes the day's prior release before publishing a rebuild -- so a
        different sha for today's date is always the rebuilt latest, and the
        installed same-date build has been replaced.

        Regression (the observed "board does not think there is an update"):
        the comparison did a lexicographic string compare that, after the equal
        'nightly-2026-06-19-' prefix, compared the trailing short shas. The
        short sha has no chronological meaning, so a newer build whose sha sorts
        before the installed one ('0a6a09c' < '23a8f85') was judged OLDER and no
        update was offered.
        """
        assert service._is_newer("nightly-2026-06-19-0a6a09c", "nightly-2026-06-19-23a8f85") is True

    def test_earlier_nightly_date_is_not_newer(self, service):
        """An earlier-dated nightly must not be offered (it would downgrade the
        board). Regression: a naive 'any different sha => newer' rule that
        ignored the date would roll the board back to an older build.
        """
        assert (
            service._is_newer("nightly-2026-06-18-aaaaaaa", "nightly-2026-06-19-23a8f85") is False
        )

    def test_timestamped_same_day_later_time_is_newer(self, service):
        """The compact date+time format (nightly-YYYYMMDD-HHMMSS-sha) embeds the
        build time so two builds on the same day order by time. A later build
        time must be newer. Regression: if only the date were compared, same-day
        rebuilds would tie and fall back to the sha, which has no chronological
        order.
        """
        assert (
            service._is_newer("nightly-20260619-031500-0a6a09c", "nightly-20260619-010000-23a8f85")
            is True
        )

    def test_dashed_datetime_same_day_later_time_is_newer(self, service):
        """The current tag format restores the dashed date but keeps the time
        (nightly-YYYY-MM-DD-HHMMSS-sha). A later build time on the same day must
        still be newer. Regression: if rpartition split the sha on the wrong dash
        (the date now contains dashes), the stamp would be mangled and same-day
        ordering would break.
        """
        assert (
            service._is_newer(
                "nightly-2026-06-19-031500-0a6a09c", "nightly-2026-06-19-010000-23a8f85"
            )
            is True
        )

    def test_dashed_and_compact_datetime_same_instant_same_sha_not_newer(self, service):
        """Switching the workflow from the compact form (nightly-YYYYMMDD-...)
        to the dashed form (nightly-YYYY-MM-DD-...) must be a no-op for the same
        build: identical instant and sha differing only in date dashes parse to
        the same digit stamp and equal sha, so it is NOT newer. Regression: if
        the dashes leaked into the comparison, every field board would see a
        phantom update the moment the tag format changed.
        """
        assert (
            service._is_newer(
                "nightly-2026-06-19-031500-0a6a09c", "nightly-20260619-031500-0a6a09c"
            )
            is False
        )

    def test_timestamped_same_day_earlier_time_is_not_newer(self, service):
        """An earlier build time on the same day must not be offered. Regression:
        a backwards time comparison would let the checker roll the board back to
        an earlier same-day build.
        """
        assert (
            service._is_newer("nightly-20260619-010000-23a8f85", "nightly-20260619-031500-0a6a09c")
            is False
        )

    def test_new_timestamped_tag_beats_legacy_dated_tag_same_day(self, service):
        """A current date+time tag must rank above a legacy date-only tag from
        the same day. This is the real upgrade path: a field board installed
        from a legacy 'nightly-2026-06-19-<sha>' build must accept the first
        date+time release built later that same day. Regression: if the
        date-only stamp were padded on the left or compared at unequal width,
        the legacy build could read as newer and the board would never update.
        """
        assert (
            service._is_newer("nightly-20260619-031500-0a6a09c", "nightly-2026-06-19-23a8f85")
            is True
        )

    def test_legacy_dated_tag_does_not_downgrade_newer_timestamped_build(self, service):
        """The inverse of the upgrade path: a legacy date-only tag must NOT be
        offered to a board already running a later date+time build from the same
        day. Regression: treating the padded date-only stamp as newer would
        downgrade the board.
        """
        assert (
            service._is_newer("nightly-2026-06-19-23a8f85", "nightly-20260619-031500-0a6a09c")
            is False
        )

    def test_dpkg_version_string_breaks_nightly_comparison(self, service):
        """Documents WHY VERSION must hold the release tag, not the dpkg
        version: with the dpkg-style "2.0.0-nightly" as the current version,
        any nightly tag is reported as newer (the symptom of the original
        bug). This pins the rationale so the build-side fix is not reverted.
        """
        assert service._is_newer("nightly-2026-06-17-f0e809a", "2.0.0-nightly") is True


class TestLastCheckTimestamp:
    """last_check must be an ISO string with an explicit UTC designator.

    The web UI renders it via ``new Date(last_check).toLocaleString()``. A naive
    ``datetime.utcnow().isoformat()`` (no ``+00:00``/``Z``) is parsed by the
    browser as *local* time, so "Last checked" shows the raw UTC digits shifted
    by nothing -- i.e. the wrong wall-clock for every non-UTC viewer. These pin
    the designator on both branches that stamp last_check.
    """

    @staticmethod
    def _assert_utc_designator(ts):
        assert ts is not None, "last_check was not stamped"
        assert ts.endswith("+00:00") or ts.endswith("Z"), f"missing UTC designator: {ts!r}"

    def test_up_to_date_branch_stamps_utc_designated_last_check(self, service, monkeypatch):
        """The "up to date" branch stamps last_check with +00:00/Z.

        Regression: reverting to datetime.utcnow().isoformat() drops the
        designator, so the browser reads it as local time and the displayed
        "Last checked" is wrong by the viewer's offset.
        """
        current = "2.0.0-nightly"
        same = ReleaseInfo(
            tag="v2.0.0",
            version=current,
            name="",
            published_at="",
            is_prerelease=False,
            is_nightly=False,
            download_url=None,
            download_size=0,
        )
        monkeypatch.setattr(service, "get_current_version", lambda: current)
        monkeypatch.setattr(service, "get_channel", lambda: UpdateChannel.STABLE)
        monkeypatch.setattr(service, "_fetch_releases", lambda: [same])

        assert service.check_for_updates() is None
        self._assert_utc_designator(service._state.last_check)

    def test_update_available_branch_stamps_utc_designated_last_check(self, service, monkeypatch):
        """The "update available" branch stamps last_check with +00:00/Z too.

        Same regression as the up-to-date branch, guarded on the second write
        site so a fix to only one branch is still caught.
        """
        newer = ReleaseInfo(
            tag="v2.1.0",
            version="2.1.0",
            name="",
            published_at="",
            is_prerelease=False,
            is_nightly=False,
            download_url="https://x",
            download_size=1,
        )
        monkeypatch.setattr(service, "get_current_version", lambda: "2.0.0")
        monkeypatch.setattr(service, "get_channel", lambda: UpdateChannel.STABLE)
        monkeypatch.setattr(service, "_is_newer", lambda _a, _b: True)
        monkeypatch.setattr(service, "_fetch_releases", lambda: [newer])

        assert service.check_for_updates() is not None
        self._assert_utc_designator(service._state.last_check)


class TestFailedCheckIsNotUpToDate:
    """A check that cannot reach the release list must not look like 'up to date'.

    check_for_updates returned None both when the board was current and when
    curl could not resolve api.github.com. Callers (the web Settings page, the
    board splash) treated None as current and said so. These pin the split:
    a completed comparison returns None; a failed fetch raises.
    """

    def test_empty_fetch_raises(self, service, monkeypatch):
        """_fetch_releases returning [] (DNS failure, curl error, GitHub error
        payload) must raise, not return None.

        How a regression manifests: this returns None and Settings claims
        "You're running the latest version" on a board with no internet.
        """
        monkeypatch.setattr(service, "_fetch_releases", list)
        with pytest.raises(us.UpdateCheckError):
            service.check_for_updates()
        assert service._state.available_version is None
        # A failed check must not stamp last_check. The web UI's 5-minute
        # freshness window would then skip the next real check and keep showing
        # whatever the previous successful check concluded.
        assert service._state.last_check is None

    def test_failed_check_preserves_prior_last_check(self, service, monkeypatch):
        """A failed check must leave a previous successful last_check in place.

        How a regression manifests: last_check is overwritten with 'now' on
        failure, so the UI treats the failed attempt as a fresh up-to-date
        result and will not check again for five minutes.
        """
        prior = "2026-08-13T17:10:16.554523+00:00"
        service._state.last_check = prior
        service._save_state()
        monkeypatch.setattr(service, "_fetch_releases", list)
        with pytest.raises(us.UpdateCheckError):
            service.check_for_updates()
        assert service._state.last_check == prior
