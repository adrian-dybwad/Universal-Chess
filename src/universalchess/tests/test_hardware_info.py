# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for board.hardware_info: chip parsing, version parsing, and the
Bluetooth advertising health classifier.

Why these tests exist:
  The System card's Bluetooth advertising verdict is derived from the Broadcom
  chip stepping, the kernel version, AND whether BlueZ is still the build that
  sends the over-long MGMT command. The field investigation proved BCM43430B0's
  BlueZ LE advertising broken on 6.18 with BlueZ 5.82-1.1+rpt1 and fine on
  6.12; BCM43430A1 fine. Raspberry Pi later shipped 5.82-1.1+rpt2 with the
  advertising-length fix, so chip+kernel alone is a false "affected" (observed
  on a live board whose self-heal probe left stock BlueZ in place). These tests
  pin the parser to real kernel-log shapes and pin the classifier to those
  proven points -- and, just as importantly, to return "unknown" (never a
  guess) for combinations that were never observed.

How a regression manifests:
  - If the chip regex loses the stepping preference, ``parse_wireless_chip``
    returns "BCM43430" instead of "BCM43430B0" and the affected board would be
    mislabeled "no known issue".
  - If the classifier widens its "ok"/"affected" rules, an unverified
    chip+kernel pair would assert a verdict the evidence does not support.
"""

import unittest

from universalchess.board import hardware_info as hw
from universalchess.board import profile
from universalchess.managers import bluez_patch_status

# Real kernel-log fragments (trimmed) from the two boards in the investigation.
# The B0 board's BT init line carries the stepping; the brcmfmac line carries
# only the bare family -- the parser must prefer the stepping line.
_LOG_B0 = (
    "Bluetooth: hci0: BCM: chip id 115\n"
    "Bluetooth: hci0: BCM43430B0\n"
    "brcmfmac: brcmf_fw_alloc_request: using brcm/brcmfmac43430-sdio.bin for "
    "chip BCM43430/2\n"
)
_LOG_A1 = "Bluetooth: hci0: BCM: chip id 94\nBluetooth: hci0: BCM43430A1\n"
# A log where only the brcmfmac family line is present (no BT stepping line).
_LOG_BARE_ONLY = "brcmfmac: brcmf_c_preinit_dcmds: Firmware: BCM43430/2 wl0\n"

# Proven-faulty Raspberry Pi BlueZ (the investigation baseline) and the
# first package that backported the advertising-length fix.
_BLUEZ_FAULTY = "5.82-1.1+rpt1"
_BLUEZ_FIXED_RPT2 = "5.82-1.1+rpt2"
_KERNEL_618 = "6.18.34+rpt-rpi-v7"
_KERNEL_618_DGT64 = "6.18.39+rpt-rpi-v8"


def _dpkg_status(bluez_version: str = _BLUEZ_FAULTY) -> str:
    # A minimal two-stanza dpkg status snippet. The trailing "bluez-tools"
    # stanza guards against a substring false-match when querying "bluez".
    return (
        "Package: firmware-brcm80211\n"
        "Status: install ok installed\n"
        "Version: 1:20250410-1+rpt1\n"
        "\n"
        "Package: bluez\n"
        "Status: install ok installed\n"
        f"Version: {bluez_version}\n"
        "\n"
        "Package: bluez-tools\n"
        "Status: install ok installed\n"
        "Version: 0.2.0-1\n"
    )


_DPKG_STATUS = _dpkg_status()


class WirelessChipParseTests(unittest.TestCase):
    def test_prefers_stepping_over_bare_family(self):
        # Regression: the affected verdict depends on the A1/B0 stepping. If the
        # bare "BCM43430" matched first, the B0 board would be misclassified.
        self.assertEqual(hw.parse_wireless_chip(_LOG_B0), "BCM43430B0")

    def test_parses_older_a1_stepping(self):
        # The known-good chip must be reported with its stepping too.
        self.assertEqual(hw.parse_wireless_chip(_LOG_A1), "BCM43430A1")

    def test_falls_back_to_bare_family_when_no_stepping(self):
        # When only the brcmfmac family line exists, report the family rather
        # than nothing, so the card still shows a chip.
        self.assertEqual(hw.parse_wireless_chip(_LOG_BARE_ONLY), "BCM43430")

    def test_returns_none_when_absent(self):
        # No fabrication: an empty/irrelevant log yields None, which the
        # classifier turns into "unknown" rather than a guessed verdict.
        self.assertIsNone(hw.parse_wireless_chip(""))
        self.assertIsNone(hw.parse_wireless_chip("nothing wireless here"))


class DpkgVersionParseTests(unittest.TestCase):
    def test_reads_exact_package_version(self):
        # Guards the wifi-firmware row, a key part of the affected combination.
        self.assertEqual(
            hw.parse_dpkg_version(_DPKG_STATUS, "firmware-brcm80211"),
            "1:20250410-1+rpt1",
        )

    def test_exact_name_match_not_substring(self):
        # "bluez" must not match the "bluez-tools" stanza; a substring match
        # would return the wrong (0.2.0) version.
        self.assertEqual(hw.parse_dpkg_version(_DPKG_STATUS, "bluez"), "5.82-1.1+rpt1")

    def test_missing_package_returns_none(self):
        self.assertIsNone(hw.parse_dpkg_version(_DPKG_STATUS, "not-installed"))
        self.assertIsNone(hw.parse_dpkg_version("", "bluez"))

    def test_removed_but_not_purged_package_reports_no_version(self):
        # Why: dpkg keeps a stanza -- with its Version -- for a package that was
        # removed without being purged, so a stanza is not evidence that the
        # files are on the board. This matters because the firmware row now picks
        # the first *installed* package from a candidate list: an Orange Pi lists
        # firmware-brcm80211 without having it, and a version read from that
        # leftover stanza would name Broadcom firmware that is not present and
        # hide the package actually supplying the radio's firmware.
        #
        # How a regression manifests: the row reports a version for firmware the
        # board does not have, which is worse than the blank it used to show.
        status = (
            "Package: firmware-brcm80211\n"
            "Status: deinstall ok config-files\n"
            "Version: 1:20250410-1+rpt1\n"
        )
        self.assertIsNone(hw.parse_dpkg_version(status, "firmware-brcm80211"))


class WifiFirmwarePackageTests(unittest.TestCase):
    """Which firmware package the Wi-Fi firmware row should report.

    The row read one hardcoded Broadcom package, so it was blank on every board
    that is not a Raspberry Pi. An Orange Pi Zero 2W running Armbian carries the
    radio firmware in ``armbian-firmware`` -- the driver loads
    ``/lib/firmware/uwe5622/wcnmodem.bin`` and that package owns the tree -- while
    listing ``firmware-brcm80211`` as merely known to dpkg.
    """

    # Versions as dpkg reports them on the two boards this covers.
    _ARMBIAN_VERSION = "26.11.0-trunk.19"
    _BRCM_VERSION = "1:20250410-1+rpt1"

    def _stanza(self, package: str, status: str, version: str) -> str:
        return f"Package: {package}\nStatus: {status}\nVersion: {version}\n\n"

    def test_reports_the_installed_armbian_package_on_an_orange_pi(self):
        # The reported case: only armbian-firmware is installed, so it is the
        # answer and the row can finally name a version. Manifests as a blank row.
        status = self._stanza("armbian-firmware", "install ok installed", self._ARMBIAN_VERSION)
        self.assertEqual(
            hw.find_wifi_firmware_package(status),
            ("armbian-firmware", self._ARMBIAN_VERSION),
        )

    def test_prefers_the_broadcom_package_when_it_is_installed(self):
        # Why: on a Raspberry Pi the Broadcom package IS the radio's firmware, and
        # a generic tree package may sit beside it. Order must keep the shipping
        # board reporting the specific package. Manifests as a Pi suddenly
        # reporting a generic firmware version instead of its own.
        status = self._stanza(
            "armbian-firmware", "install ok installed", self._ARMBIAN_VERSION
        ) + self._stanza("firmware-brcm80211", "install ok installed", self._BRCM_VERSION)
        self.assertEqual(
            hw.find_wifi_firmware_package(status),
            ("firmware-brcm80211", self._BRCM_VERSION),
        )

    def test_skips_a_preferred_package_that_is_not_installed(self):
        # Why: this is the exact state of the Orange Pi -- firmware-brcm80211
        # known to dpkg but not installed, ahead of the package that is. Ranking
        # by name alone would report Broadcom firmware the board does not have.
        # The leftover stanza carries a Version, so only the status distinguishes
        # them.
        #
        # How a regression manifests: the row names firmware-brcm80211 on a board
        # with no Broadcom radio and no Broadcom firmware installed.
        status = self._stanza(
            "firmware-brcm80211", "deinstall ok config-files", self._BRCM_VERSION
        ) + self._stanza("armbian-firmware", "install ok installed", self._ARMBIAN_VERSION)
        self.assertEqual(
            hw.find_wifi_firmware_package(status),
            ("armbian-firmware", self._ARMBIAN_VERSION),
        )

    def test_no_firmware_package_installed_reports_nothing(self):
        # Why: with no candidate installed the row must stay blank rather than
        # naming a package at a guessed version. Empty input is the dev-host case
        # (no dpkg status file at all).
        self.assertEqual(hw.find_wifi_firmware_package(""), (None, None))
        self.assertEqual(
            hw.find_wifi_firmware_package(
                self._stanza("bluez", "install ok installed", "5.82-1.1")
            ),
            (None, None),
        )


class KernelTupleParseTests(unittest.TestCase):
    def test_parses_major_minor(self):
        self.assertEqual(hw.parse_kernel_tuple(_KERNEL_618), (6, 18))
        self.assertEqual(hw.parse_kernel_tuple("6.12.47+rpt-rpi-v7"), (6, 12))

    def test_unparseable_returns_none(self):
        # Drives the classifier to "unknown" instead of a mis-parse.
        self.assertIsNone(hw.parse_kernel_tuple(""))
        self.assertIsNone(hw.parse_kernel_tuple("weird-kernel"))


class BluezExtAdvFixClassifyTests(unittest.TestCase):
    """Pins which BlueZ packages are known to send (or not send) the over-long
    MGMT_OP_ADD_EXT_ADV_DATA command. The advertising verdict must not treat
    chip+kernel as sufficient once a fixed BlueZ is installed.
    """

    def test_rpi_rpt1_is_faulty(self):
        # The investigation baseline. If this ever classifies as fixed, an
        # unhealed board would silently drop the "affected" warning.
        self.assertIs(hw.classify_bluez_ext_adv_fix(_BLUEZ_FAULTY), False)

    def test_rpi_rpt2_carries_the_fix(self):
        # Raspberry Pi 5.82-1.1+rpt2 backported 2a6968b (changelog: "Fix sending
        # extra bytes with MGMT_OP_ADD_EXT_ADV_DATA"). Classifying this as
        # faulty is the false warning on a live B0 / 6.18.39 board whose
        # self-heal probe left stock BlueZ in place.
        self.assertIs(hw.classify_bluez_ext_adv_fix(_BLUEZ_FIXED_RPT2), True)

    def test_later_rpi_rpt_is_also_fixed(self):
        # A later +rptN of the same 5.82-1.1 line keeps the backport.
        self.assertIs(hw.classify_bluez_ext_adv_fix("5.82-1.1+rpt3"), True)

    def test_debian_582_without_backport_is_faulty(self):
        # Debian 5.82-1.1 has no advertising-length patch (its changelog is the
        # mpris-proxy NMU). Same buggy 5.82 source as rpt1.
        self.assertIs(hw.classify_bluez_ext_adv_fix("5.82-1.1"), False)

    def test_upstream_585_carries_the_fix(self):
        self.assertIs(hw.classify_bluez_ext_adv_fix("5.85-1"), True)

    def test_unclassified_or_missing_is_none(self):
        # Older BlueZ (e.g. 5.66) was never part of the investigation; None
        # keeps the health classifier from inventing affected/ok.
        self.assertIsNone(hw.classify_bluez_ext_adv_fix("5.66-1"))
        self.assertIsNone(hw.classify_bluez_ext_adv_fix(None))
        self.assertIsNone(hw.classify_bluez_ext_adv_fix(""))


class WirelessHealthTests(unittest.TestCase):
    """Each case maps to a proven data point or an explicitly-unverified one."""

    def test_b0_on_618_with_faulty_bluez_is_affected(self):
        # The proven failure: B0 + kernel 6.18 + BlueZ 5.82-1.1+rpt1 breaks LE
        # advertising (RegisterAdvertisement rejected). The summary must name the
        # chip, the faulty BlueZ, and the known-good remedies, and stay scoped
        # to Bluetooth -- it must NOT claim a Wi-Fi hotspot failure, which was
        # never observed.
        health, summary = hw.assess_wireless_health(
            "BCM43430B0", _KERNEL_618, bluez_version=_BLUEZ_FAULTY
        )
        self.assertEqual(health, hw.HEALTH_AFFECTED)
        self.assertIn("BCM43430B0", summary)
        self.assertIn(_BLUEZ_FAULTY, summary)
        self.assertIn("6.12", summary)  # names the known-good kernel
        self.assertIn("Bluetooth", summary)
        self.assertNotIn("Wi-Fi", summary)

    def test_b0_on_618_with_rpi_fixed_bluez_is_ok(self):
        # The live false-positive: BCM43430B0 on 6.18.39+rpt-rpi-v8 with
        # BlueZ 5.82-1.1+rpt2. Chip+kernel still match the old rule, but this
        # BlueZ carries the fix and the self-heal probe does not patch. Must
        # read "ok", not "affected".
        health, summary = hw.assess_wireless_health(
            "BCM43430B0",
            _KERNEL_618_DGT64,
            bluez_version=_BLUEZ_FIXED_RPT2,
        )
        self.assertEqual(health, hw.HEALTH_OK)
        self.assertIn(_BLUEZ_FIXED_RPT2, summary)
        self.assertIn("Bluetooth", summary)

    def test_b0_on_618_with_patched_stack_is_ok(self):
        # dpkg can still say 5.82-1.1+rpt1 while bluetoothd is our rebuilt
        # binary. The running daemon has the fix, so advertising works; the
        # BlueZ-stack row is what warns about the substitution. Classifying
        # this as affected would keep a red advertising badge on a healed board.
        health, _ = hw.assess_wireless_health(
            "BCM43430B0",
            _KERNEL_618,
            bluez_version=_BLUEZ_FAULTY,
            bluez_stack=bluez_patch_status.STACK_PATCHED,
        )
        self.assertEqual(health, hw.HEALTH_OK)

    def test_b0_on_618_without_bluez_version_is_unknown(self):
        # Chip+kernel match the broken combo, but BlueZ was not read. Warning
        # "affected" here is the false positive the version check exists to
        # stop: the card must not assert a fault that needs a broken BlueZ.
        health, _ = hw.assess_wireless_health("BCM43430B0", _KERNEL_618)
        self.assertEqual(health, hw.HEALTH_UNKNOWN)

    def test_b0_on_612_is_ok(self):
        # Same die, known-good kernel: this is the fix state, must read "ok"
        # even with the faulty BlueZ package (older kernels tolerate the extra
        # bytes).
        health, _ = hw.assess_wireless_health(
            "BCM43430B0", "6.12.75+rpt-rpi-v7", bluez_version=_BLUEZ_FAULTY
        )
        self.assertEqual(health, hw.HEALTH_OK)

    def test_b0_on_intermediate_kernel_is_unknown(self):
        # 6.13-6.17 were never observed; assert no false "ok"/"affected".
        health, _ = hw.assess_wireless_health(
            "BCM43430B0", "6.15.0+rpt-rpi-v7", bluez_version=_BLUEZ_FAULTY
        )
        self.assertEqual(health, hw.HEALTH_UNKNOWN)

    def test_a1_is_ok_regardless_of_kernel(self):
        # The older stepping had no reported fault on any observed kernel.
        health, _ = hw.assess_wireless_health(
            "BCM43430A1", _KERNEL_618, bluez_version=_BLUEZ_FAULTY
        )
        self.assertEqual(health, hw.HEALTH_OK)

    def test_unknown_chip_is_unknown(self):
        # No chip identified -> no verdict (not a silent "ok").
        health, _ = hw.assess_wireless_health(None, _KERNEL_618, bluez_version=_BLUEZ_FAULTY)
        self.assertEqual(health, hw.HEALTH_UNKNOWN)

    def test_b0_with_unparseable_kernel_is_unknown(self):
        # B0 fitted but kernel unreadable -> cannot decide; must be "unknown".
        health, _ = hw.assess_wireless_health("BCM43430B0", "", bluez_version=_BLUEZ_FAULTY)
        self.assertEqual(health, hw.HEALTH_UNKNOWN)


# ---------------------------------------------------------------------------
# OS identity (distro pretty name + Lite/Desktop/Server edition)
# ---------------------------------------------------------------------------

# Raspberry Pi OS 64-bit still ships Debian's os-release (ID=debian, no VARIANT).
# Lite vs Desktop is not in that file; pi-gen writes the image stage to
# /etc/rpi-issue, and the desktop image installs raspberrypi-ui-mods.
_OS_RELEASE_RPI_DEBIAN = (
    'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n'
    'NAME="Debian GNU/Linux"\n'
    'VERSION_ID="12"\n'
    'VERSION="12 (bookworm)"\n'
    "VERSION_CODENAME=bookworm\n"
    "ID=debian\n"
)
_OS_RELEASE_RASPBIAN = (
    'PRETTY_NAME="Raspbian GNU/Linux 12 (bookworm)"\n'
    'NAME="Raspbian GNU/Linux"\n'
    'VERSION="12 (bookworm)"\n'
    "ID=raspbian\n"
)
_OS_RELEASE_ARMBIAN_SERVER = (
    'PRETTY_NAME="Armbian 25.8.1 bookworm"\n'
    'NAME="Debian GNU/Linux"\n'
    'VERSION="12 (bookworm)"\n'
    "ID=debian\n"
    'VARIANT="Server"\n'
    "VARIANT_ID=server\n"
)
_OS_RELEASE_ARMBIAN_DESKTOP = (
    'PRETTY_NAME="Armbian 25.8.1 bookworm"\n'
    'NAME="Debian GNU/Linux"\n'
    'VERSION="12 (bookworm)"\n'
    "ID=debian\n"
    'VARIANT="Desktop"\n'
    "VARIANT_ID=desktop\n"
)
_RPI_ISSUE_LITE = (
    "Raspberry Pi reference 2024-11-19\n"
    "Generated using pi-gen, https://github.com/RPi-Distro/pi-gen, "
    "deadbeef, stage2\n"
)
_RPI_ISSUE_DESKTOP = (
    "Raspberry Pi reference 2024-11-19\n"
    "Generated using pi-gen, https://github.com/RPi-Distro/pi-gen, "
    "deadbeef, stage4\n"
)
_RPI_ISSUE_FULL = (
    "Raspberry Pi reference 2024-11-19\n"
    "Generated using pi-gen, https://github.com/RPi-Distro/pi-gen, "
    "deadbeef, stage5\n"
)


def _dpkg_stanza(package: str, installed: bool = True, version: str = "1") -> str:
    status = "install ok installed" if installed else "deinstall ok config-files"
    return f"Package: {package}\nStatus: {status}\nVersion: {version}\n"


def _raspi_lite_dpkg() -> str:
    return _dpkg_stanza("raspi-config") + "\n" + _dpkg_stanza("raspberrypi-sys-mods")


def _raspi_desktop_dpkg() -> str:
    return _raspi_lite_dpkg() + "\n" + _dpkg_stanza("raspberrypi-ui-mods")


class OsReleaseParseTests(unittest.TestCase):
    def test_reads_quoted_and_bare_keys(self):
        # Why: os-release mixes quoted PRETTY_NAME with bare ID= lines. A parser
        # that kept the quotes would show them on the System card.
        parsed = hw.parse_os_release(_OS_RELEASE_RPI_DEBIAN)
        self.assertEqual(parsed["PRETTY_NAME"], "Debian GNU/Linux 12 (bookworm)")
        self.assertEqual(parsed["ID"], "debian")
        self.assertEqual(parsed["VERSION"], "12 (bookworm)")

    def test_skips_comments_and_blank_lines(self):
        text = "# comment\n\nID=debian\nPRETTY_NAME='Debian GNU/Linux'\n"
        parsed = hw.parse_os_release(text)
        self.assertEqual(parsed["ID"], "debian")
        self.assertEqual(parsed["PRETTY_NAME"], "Debian GNU/Linux")

    def test_empty_or_garbage_is_an_empty_dict(self):
        # No fabrication: unreadable/missing os-release must not invent keys.
        self.assertEqual(hw.parse_os_release(""), {})
        self.assertEqual(hw.parse_os_release("not a key value file"), {})


class DeriveOsIdentityTests(unittest.TestCase):
    """Lite vs Desktop is not a single file; these cases pin the priority.

    Raspberry Pi OS 64-bit identifies as Debian and omits VARIANT. Armbian
    declares VARIANT. A Debian server has neither. The card must not call a
    generic Debian install "Lite".
    """

    def test_empty_sources_yield_nothing(self):
        pretty, variant = hw.derive_os_identity("", "", "", "")
        self.assertIsNone(pretty)
        self.assertIsNone(variant)

    def test_raspberry_pi_os_lite_from_pi_gen_stage2(self):
        # Why: Lite images have no VARIANT and no raspberrypi-ui-mods. The
        # pi-gen stage in /etc/rpi-issue is the image edition. A regression
        # that skipped rpi-issue would show Debian with no Lite/Desktop, or
        # worse label a Lite board Desktop from graphical.target after someone
        # enabled a display manager.
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RPI_DEBIAN,
            _raspi_lite_dpkg(),
            "multi-user.target",
            _RPI_ISSUE_LITE,
        )
        self.assertEqual(pretty, "Raspberry Pi OS 12 (bookworm)")
        self.assertEqual(variant, "Lite")

    def test_raspberry_pi_os_desktop_from_ui_mods(self):
        # Why: the desktop image installs raspberrypi-ui-mods. That package is
        # the current-state signal: a Lite board that later gained a desktop
        # must show Desktop, not the original stage2.
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RPI_DEBIAN,
            _raspi_desktop_dpkg(),
            "graphical.target",
            _RPI_ISSUE_LITE,
        )
        self.assertEqual(pretty, "Raspberry Pi OS 12 (bookworm)")
        self.assertEqual(variant, "Desktop")

    def test_raspberry_pi_os_full_from_pi_gen_stage5(self):
        # Why: stage5 is the "Full" image (desktop + recommended software).
        # ui-mods is also installed, so package presence alone would collapse
        # Full into Desktop and hide the edition the image actually is.
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RPI_DEBIAN,
            _raspi_desktop_dpkg(),
            "graphical.target",
            _RPI_ISSUE_FULL,
        )
        self.assertEqual(pretty, "Raspberry Pi OS 12 (bookworm)")
        self.assertEqual(variant, "Full")

    def test_raspberry_pi_os_desktop_from_pi_gen_stage4_without_ui_mods(self):
        # A stripped desktop image still carries stage4 in rpi-issue.
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RPI_DEBIAN,
            _raspi_lite_dpkg(),
            "multi-user.target",
            _RPI_ISSUE_DESKTOP,
        )
        self.assertEqual(variant, "Desktop")

    def test_raspbian_id_rewrites_pretty_name(self):
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RASPBIAN,
            _raspi_lite_dpkg(),
            "multi-user.target",
            "",
        )
        self.assertEqual(pretty, "Raspberry Pi OS 12 (bookworm)")
        self.assertEqual(variant, "Lite")

    def test_removed_ui_mods_does_not_count_as_desktop(self):
        # Why: dpkg keeps a stanza after remove-without-purge. Counting it
        # would label a Lite board Desktop after the desktop was taken off.
        dpkg = _raspi_lite_dpkg() + "\n" + _dpkg_stanza("raspberrypi-ui-mods", installed=False)
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_RPI_DEBIAN, dpkg, "multi-user.target", _RPI_ISSUE_LITE
        )
        self.assertEqual(variant, "Lite")

    def test_armbian_variant_server(self):
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_ARMBIAN_SERVER, "", "multi-user.target", ""
        )
        self.assertEqual(pretty, "Armbian 25.8.1 bookworm")
        self.assertEqual(variant, "Server")

    def test_armbian_variant_desktop(self):
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_ARMBIAN_DESKTOP, "", "graphical.target", ""
        )
        self.assertEqual(pretty, "Armbian 25.8.1 bookworm")
        self.assertEqual(variant, "Desktop")

    def test_armbian_variant_outranks_desktop_packages(self):
        # Why: the distro declared Server. A dependency that pulled lightdm
        # must not relabel the image Desktop.
        dpkg = _dpkg_stanza("lightdm")
        pretty, variant = hw.derive_os_identity(
            _OS_RELEASE_ARMBIAN_SERVER, dpkg, "graphical.target", ""
        )
        self.assertEqual(variant, "Server")

    def test_generic_debian_with_gnome_is_desktop(self):
        os_release = (
            'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nVERSION="12 (bookworm)"\nID=debian\n'
        )
        pretty, variant = hw.derive_os_identity(
            os_release, _dpkg_stanza("gnome-session"), "graphical.target", ""
        )
        self.assertEqual(pretty, "Debian GNU/Linux 12 (bookworm)")
        self.assertEqual(variant, "Desktop")

    def test_generic_debian_server_is_not_called_lite(self):
        # Why: "Lite" is a Raspberry Pi OS edition name. A headless Debian
        # install is not Lite; inventing that word would misidentify the OS.
        os_release = (
            'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nVERSION="12 (bookworm)"\nID=debian\n'
        )
        pretty, variant = hw.derive_os_identity(os_release, "", "multi-user.target", "")
        self.assertEqual(pretty, "Debian GNU/Linux 12 (bookworm)")
        self.assertIsNone(variant)

    def test_graphical_target_is_desktop_when_nothing_else_speaks(self):
        os_release = 'PRETTY_NAME="Ubuntu 24.04.2 LTS"\nID=ubuntu\n'
        pretty, variant = hw.derive_os_identity(os_release, "", "graphical.target", "")
        self.assertEqual(pretty, "Ubuntu 24.04.2 LTS")
        self.assertEqual(variant, "Desktop")

    def test_variant_id_used_when_variant_absent(self):
        os_release = 'PRETTY_NAME="Armbian 25.8.1 bookworm"\nID=debian\nVARIANT_ID=minimal\n'
        pretty, variant = hw.derive_os_identity(os_release, "", "", "")
        self.assertEqual(pretty, "Armbian 25.8.1 bookworm")
        self.assertEqual(variant, "Minimal")


class CollectHardwareInfoTests(unittest.TestCase):
    """End-to-end assembly through an injected (fake) source -- no Pi needed."""

    @staticmethod
    def _source(
        kernel_release,
        kernel_log,
        display_status=None,
        bluez_patch=None,
        dpkg_status=None,
        declared_wireless_chip=None,
        os_release="",
        rpi_issue="",
        systemd_default_target="",
    ):
        # bluez_patch defaults to "no marker" (unknown) so the common cases do
        # not have to specify it; the stack-specific tests pass a real marker.
        # declared_wireless_chip defaults to None -- the board profile makes no
        # claim -- so only the fallback tests opt into one.
        # os_release / rpi_issue / systemd_default_target default empty so the
        # wireless tests do not have to invent an OS; the OS row then stays None.
        status_text = _DPKG_STATUS if dpkg_status is None else dpkg_status
        return hw.HardwareInfoSource(
            pi_model=lambda: "Raspberry Pi Zero W Rev 1.1",
            kernel_release=lambda: kernel_release,
            kernel_log=lambda: kernel_log,
            dpkg_status=lambda: status_text,
            display_status=lambda: display_status,
            bluez_patch=lambda: (
                bluez_patch if bluez_patch is not None else bluez_patch_status.unknown_status()
            ),
            declared_wireless_chip=lambda: declared_wireless_chip,
            os_release=lambda: os_release,
            rpi_issue=lambda: rpi_issue,
            systemd_default_target=lambda: systemd_default_target,
        )

    def test_profile_names_the_chip_when_the_kernel_log_does_not(self):
        # Why: the chip was only ever read out of the kernel log as a Broadcom
        # part, so every Allwinner board reported no chip -- an Orange Pi Zero 2W
        # showed a blank row and, with nothing to assess, an unknown Bluetooth
        # advertising verdict. The board profile's declared part is the fallback.
        #
        # How a regression manifests: the row is blank again on any board whose
        # kernel does not print a BCM part.
        info = hw.collect_hardware_info(
            self._source(
                "6.18.45-current-sunxi64",
                "sunxi kernel log with no Broadcom part in it",
                declared_wireless_chip="UWE5622",
            )
        )
        self.assertEqual(info.wireless_chip, "UWE5622")

    def test_kernel_log_stepping_outranks_the_declared_part(self):
        # Why: the log carries the A1-vs-B0 stepping and the profile can only
        # name a family, and the stepping is the input the advertising verdict
        # turns on -- so a declared part must never displace it. Asserted through
        # the verdict as well as the field, since preferring the coarser name
        # would silently turn "affected" into "no known issue".
        #
        # How a regression manifests: an affected board stops being told, because
        # its profile answered first with a name that matches no known fault.
        info = hw.collect_hardware_info(
            self._source(_KERNEL_618, _LOG_B0, declared_wireless_chip="BCM43430")
        )
        self.assertEqual(info.wireless_chip, "BCM43430B0")
        self.assertEqual(info.hotspot_health, hw.HEALTH_AFFECTED)

    def test_no_log_part_and_no_declared_part_stays_unidentified(self):
        # Why: with neither source able to name the hardware, the field must stay
        # None so the card shows nothing rather than a fabricated part -- a
        # guessed name would drive a wrong advertising verdict.
        info = hw.collect_hardware_info(
            self._source("6.18.45-current-sunxi64", "no chip named here")
        )
        self.assertIsNone(info.wireless_chip)
        self.assertEqual(info.hotspot_health, hw.HEALTH_UNKNOWN)

    def test_armbian_board_reports_its_own_firmware_package(self):
        # Why: the assembled info -- not just the parser -- has to carry the
        # package through, since the card renders the name beside the version to
        # say which firmware it is. On this board dpkg knows firmware-brcm80211
        # without it being installed, so both fields must come from
        # armbian-firmware.
        #
        # How a regression manifests: the Wi-Fi firmware row is blank on an Orange
        # Pi, or names Broadcom firmware the board does not carry.
        status = (
            "Package: firmware-brcm80211\n"
            "Status: purge ok not-installed\n"
            "\n"
            "Package: armbian-firmware\n"
            "Status: install ok installed\n"
            "Version: 26.11.0-trunk.19\n"
        )
        info = hw.collect_hardware_info(
            self._source(
                "6.18.45-current-sunxi64",
                "no chip named here",
                dpkg_status=status,
                declared_wireless_chip=profile.WIRELESS_CHIP_UWE5622,
            )
        )
        self.assertEqual(info.wifi_firmware_package, "armbian-firmware")
        self.assertEqual(info.wifi_firmware_version, "26.11.0-trunk.19")
        self.assertEqual(info.wireless_chip, profile.WIRELESS_CHIP_UWE5622)

    def test_affected_board_full_contract(self):
        # Verifies the whole to_dict shape for the affected board, so the React
        # card cannot read an undefined field and the verdict is wired through.
        # display_status None -> "unknown": the board has not reported yet.
        info = hw.collect_hardware_info(self._source(_KERNEL_618, _LOG_B0))
        self.assertEqual(
            info.to_dict(),
            {
                "pi_model": "Raspberry Pi Zero W Rev 1.1",
                "kernel_release": "6.18.34+rpt-rpi-v7",
                "wireless_chip": "BCM43430B0",
                "wifi_firmware_version": "1:20250410-1+rpt1",
                "wifi_firmware_package": "firmware-brcm80211",
                "bluez_version": "5.82-1.1+rpt1",
                # No marker supplied -> "unknown" (never a fabricated "stock").
                "bluez_stack": bluez_patch_status.STACK_UNKNOWN,
                "bluez_stack_summary": info.bluez_stack_summary,
                "hotspot_health": hw.HEALTH_AFFECTED,
                "hotspot_summary": info.hotspot_summary,
                "display_model": hw.DISPLAY_MODEL,
                "display_controller": hw.DISPLAY_CONTROLLER,
                "display_driver": hw.DISPLAY_DRIVER,
                "display_resolution": "128 x 296",
                "display_status": hw.DISPLAY_UNKNOWN,
                "display_detail": info.display_detail,
                "display_busy_timeout": False,
                "display_active_controller": None,
                "os_pretty_name": None,
                "os_variant": None,
            },
        )
        self.assertEqual(info.hotspot_health, hw.HEALTH_AFFECTED)

    def test_os_identity_wired_through_assembly(self):
        # Why: the System card reads os_pretty_name / os_variant off the same
        # HardwareInfo contract as the chip rows. If collect_hardware_info never
        # calls derive_os_identity, the OS row stays a dash on every board.
        info = hw.collect_hardware_info(
            self._source(
                _KERNEL_618,
                _LOG_B0,
                os_release=_OS_RELEASE_RPI_DEBIAN,
                rpi_issue=_RPI_ISSUE_LITE,
                systemd_default_target="multi-user.target",
                dpkg_status=_DPKG_STATUS + "\n" + _raspi_lite_dpkg(),
            )
        )
        self.assertEqual(info.os_pretty_name, "Raspberry Pi OS 12 (bookworm)")
        self.assertEqual(info.os_variant, "Lite")
        self.assertEqual(info.to_dict()["os_pretty_name"], info.os_pretty_name)
        self.assertEqual(info.to_dict()["os_variant"], "Lite")

    def test_rpi_fixed_bluez_on_618_assembles_ok(self):
        # End-to-end of the live false-positive: B0 + 6.18.39 + BlueZ
        # 5.82-1.1+rpt2 must not produce hotspot_health=affected, because the
        # React card would keep a red "Known issue" badge after stock BlueZ
        # already advertises. Manifests as this assembly still reporting
        # HEALTH_AFFECTED despite the rpt2 dpkg stanza.
        info = hw.collect_hardware_info(
            self._source(
                _KERNEL_618_DGT64,
                _LOG_B0,
                dpkg_status=_dpkg_status(_BLUEZ_FIXED_RPT2),
                bluez_patch=bluez_patch_status.stock_status(),
            )
        )
        self.assertEqual(info.bluez_version, _BLUEZ_FIXED_RPT2)
        self.assertEqual(info.hotspot_health, hw.HEALTH_OK)
        self.assertIn(_BLUEZ_FIXED_RPT2, info.hotspot_summary)

    def test_patched_stack_wired_through_assembly(self):
        # The patched-BlueZ marker must reach the card's flat contract so the
        # System Information row can render the warning. If collect_hardware_info
        # drops the bluez_patch source, the row would fall back to "unknown" and
        # the warning would silently disappear (the exact bug this move must not
        # reintroduce elsewhere).
        marker = bluez_patch_status.make_status(
            active=bluez_patch_status.STACK_PATCHED,
            base_version="5.82-1.1+rpt1",
        )
        info = hw.collect_hardware_info(
            self._source("6.18.34+rpt-rpi-v7", _LOG_B0, bluez_patch=marker)
        )
        self.assertEqual(info.bluez_stack, bluez_patch_status.STACK_PATCHED)
        self.assertIn("5.82-1.1+rpt1", info.bluez_stack_summary)
        self.assertIn("bluez_stack", info.to_dict())
        self.assertIn("bluez_stack_summary", info.to_dict())

    def test_healthy_board_reports_ok(self):
        # The A1/older board assembles an "ok" verdict end-to-end.
        info = hw.collect_hardware_info(self._source("6.12.47+rpt-rpi-v7", _LOG_A1))
        self.assertEqual(info.wireless_chip, "BCM43430A1")
        self.assertEqual(info.hotspot_health, hw.HEALTH_OK)
        self.assertEqual(info.display_resolution, "128 x 296")

    def test_display_status_ok_wired_through(self):
        # A board that reported a successful panel init must surface "ok" so the
        # card shows the panel working.
        info = hw.collect_hardware_info(
            self._source("6.12.47+rpt-rpi-v7", _LOG_A1, {"initialized": True})
        )
        self.assertEqual(info.display_status, hw.DISPLAY_OK)

    def test_display_status_failed_carries_board_error(self):
        # The V1 / unresponsive-panel case: the board's error message must reach
        # the card so "Not responding" has a concrete cause, not a generic line.
        info = hw.collect_hardware_info(
            self._source(
                "6.12.47+rpt-rpi-v7",
                _LOG_A1,
                {"initialized": False, "error": "BUSY timeout after 5.0s"},
            )
        )
        self.assertEqual(info.display_status, hw.DISPLAY_FAILED)
        self.assertIn("BUSY timeout after 5.0s", info.display_detail)

    def test_busy_timeout_and_active_controller_wired_through(self):
        # The V1 recovery case: UC8151D timed out (busy_timeout True, gating the
        # web IL3820 opt-in) and the SSD1680 driver took over. Both must reach
        # the card; if busy_timeout is dropped the opt-in would never appear.
        info = hw.collect_hardware_info(
            self._source(
                "6.12.47+rpt-rpi-v7",
                _LOG_A1,
                {
                    "initialized": True,
                    "busy_timeout": True,
                    "active_controller": "SSD1680",
                },
            )
        )
        self.assertTrue(info.display_busy_timeout)
        self.assertEqual(info.display_active_controller, "SSD1680")
        # The card's "Display driver" row must reflect the controller that
        # actually drove the panel, not the configured UC8151D default --
        # otherwise the System card would claim epd2in9d/UC8151D/V2 on a V1 board
        # that is being driven by the SSD1680 fallback.
        self.assertEqual(info.display_controller, "SSD1680")
        self.assertEqual(info.display_driver, "epd2in9_ssd1680")
        self.assertEqual(info.display_model, hw.DISPLAY_MODEL_SSD1680)
        self.assertNotIn("V2", info.display_model)

    def test_busy_timeout_defaults_false_when_absent(self):
        # An older/partial record without the field must default to False (opt-in
        # hidden), never raise or default-True.
        info = hw.collect_hardware_info(
            self._source("6.12.47+rpt-rpi-v7", _LOG_A1, {"initialized": True})
        )
        self.assertFalse(info.display_busy_timeout)
        self.assertIsNone(info.display_active_controller)

    def test_uc8151d_active_reports_default_driver(self):
        # The healthy V2 path: UC8151D drove the panel, so the card shows the
        # default driver/controller. Guards against the resolver mapping the
        # default controller to the wrong driver module.
        info = hw.collect_hardware_info(
            self._source(
                "6.12.47+rpt-rpi-v7",
                _LOG_A1,
                {"initialized": True, "active_controller": "UC8151D"},
            )
        )
        self.assertEqual(info.display_controller, "UC8151D")
        self.assertEqual(info.display_driver, "epd2in9d")

    def test_unreported_controller_falls_back_to_default_driver(self):
        # No status record yet (board has not reported): the row must show the
        # configured default rather than a blank, so the card is never empty.
        info = hw.collect_hardware_info(self._source("6.12.47+rpt-rpi-v7", _LOG_A1))
        self.assertEqual(info.display_controller, hw.DISPLAY_CONTROLLER)
        self.assertEqual(info.display_driver, hw.DISPLAY_DRIVER)


class SummarizeBluezStackTests(unittest.TestCase):
    """Maps the install-time self-heal marker to the card's (stack, summary).

    Why this exists: the patched-BlueZ warning was moved off the board's
    Bluetooth menu and the web Connectivity card into the System Information
    card, which reads it from this classifier. The warning must appear only when
    the board actually runs a substituted binary, and must never falsely claim
    "stock" when the marker is absent (that would silently drop the warning).
    """

    def test_patched_marker_is_a_warning_with_base_and_reason(self):
        # The real device state: the self-heal installed a rebuilt bluetoothd.
        # Regression: if the summary loses the "security updates" clause the
        # operator would not learn the substituted binary forgoes distro
        # patches; if it loses the base version the row cannot name the build.
        marker = bluez_patch_status.make_status(
            active=bluez_patch_status.STACK_PATCHED,
            base_version="5.82-1.1+rpt1",
            reason="kernel 6.18 ext-adv-data length validation rejects stock BlueZ 5.82",
        )
        stack, summary = hw.summarize_bluez_stack(marker)
        self.assertEqual(stack, bluez_patch_status.STACK_PATCHED)
        self.assertIn("5.82-1.1+rpt1", summary)
        self.assertIn("security updates", summary)
        self.assertIn("kernel 6.18", summary)  # the marker's reason is appended

    def test_patched_without_base_version_still_warns(self):
        # A patched marker missing base_version must still classify as patched
        # (the warning is driven by "active", not by the optional base string).
        stack, summary = hw.summarize_bluez_stack(
            bluez_patch_status.make_status(active=bluez_patch_status.STACK_PATCHED)
        )
        self.assertEqual(stack, bluez_patch_status.STACK_PATCHED)
        self.assertNotIn("based on BlueZ", summary)

    def test_stock_marker_is_not_a_warning(self):
        # A confirmed stock binary is the healthy case: classified stock, and the
        # summary must not carry the patched-stack warning wording.
        stack, summary = hw.summarize_bluez_stack(bluez_patch_status.stock_status())
        self.assertEqual(stack, bluez_patch_status.STACK_STOCK)
        self.assertNotIn("security updates", summary)

    def test_missing_marker_is_unknown_not_stock(self):
        # No marker (self-heal never ran on this image) must degrade to
        # "unknown", NOT "stock": asserting stock would hide a real patch and is
        # a fabricated value the marker never confirmed.
        for absent in (None, {}, [], "corrupt"):
            stack, _ = hw.summarize_bluez_stack(absent)
            self.assertEqual(stack, bluez_patch_status.STACK_UNKNOWN)


class ResolveActiveDisplayTests(unittest.TestCase):
    """Maps the board-reported active controller to (controller, driver, model)."""

    def test_ssd1680_maps_to_v1_driver_and_model(self):
        # The V1 fallback: SSD1680 must resolve to its own driver module AND the
        # V1 panel model, so the card stops claiming the UC8151D/epd2in9d/V2
        # defaults on a panel the SSD1680 driver is actually driving.
        self.assertEqual(
            hw.resolve_active_display("SSD1680"),
            ("SSD1680", "epd2in9_ssd1680", hw.DISPLAY_MODEL_SSD1680),
        )

    def test_uc8151d_maps_to_default_driver_and_model(self):
        self.assertEqual(
            hw.resolve_active_display("UC8151D"),
            (hw.DISPLAY_CONTROLLER, hw.DISPLAY_DRIVER, hw.DISPLAY_MODEL),
        )

    def test_none_falls_back_to_default(self):
        # Board has not reported yet -> show the configured default, not a blank.
        self.assertEqual(
            hw.resolve_active_display(None),
            (hw.DISPLAY_CONTROLLER, hw.DISPLAY_DRIVER, hw.DISPLAY_MODEL),
        )

    def test_unknown_controller_falls_back_to_default(self):
        # An unrecognized controller string must not produce a fabricated driver
        # or model; fall back to the known default instead.
        self.assertEqual(
            hw.resolve_active_display("MYSTERY1234"),
            (hw.DISPLAY_CONTROLLER, hw.DISPLAY_DRIVER, hw.DISPLAY_MODEL),
        )

    def test_replacement_panel_reports_its_controller_driver_and_model(self):
        # Why: a replacement glass is identified by the panel key in the
        # status file; its controller is the chip, not the part number. A
        # regression shows "GDEW029I6FD" as the controller, labels GDEY029T94
        # a Centaur V1 panel because both are SSD1680, or falls through to the
        # Centaur V2 name.
        cases = (
            (
                "UC8151D",
                "gdew029i6fd",
                ("UC8151D", "epd2in9d", 'Good Display GDEW029I6FD 2.9" flexible (UC8151D)'),
            ),
            (
                "SSD1680",
                "gdey029t94",
                ("SSD1680", "epd2in9_ssd1680", 'Good Display GDEY029T94 2.9" (SSD1680)'),
            ),
            (
                "SSD1680",
                "gdey029z95",
                ("SSD1680", "epd2in9_ssd1680", 'Good Display GDEY029Z95 2.9" tri-color (SSD1680)'),
            ),
            (
                "SSD1685",
                "gdey029t71h",
                ("SSD1685", "epd2in9_ssd1685", 'Good Display GDEY029T71H 2.9" (SSD1685)'),
            ),
            (
                "JD79667",
                "gdey029f51h",
                (
                    "JD79667",
                    "epd2in9_jd7966x",
                    'Good Display GDEY029F51H 2.9" four-color (JD79667)',
                ),
            ),
            (
                "JD79661",
                "gdey029f52",
                ("JD79661", "epd2in9_jd7966x", 'Good Display GDEY029F52 2.9" four-color (JD79661)'),
            ),
        )
        for controller, panel, expected in cases:
            with self.subTest(panel=panel):
                self.assertEqual(hw.resolve_active_display(controller, panel), expected)

    def test_centaur_controllers_keep_their_names_when_no_panel_is_recorded(self):
        # Why: a status file from before the panel key existed has only the
        # controller. How a regression manifests: SSD1680 stops resolving to
        # the V1 panel, or an unknown chip is given a replacement glass's name.
        self.assertEqual(
            hw.resolve_active_display("SSD1680", None),
            ("SSD1680", "epd2in9_ssd1680", hw.DISPLAY_MODEL_SSD1680),
        )
        self.assertEqual(
            hw.resolve_active_display("SSD1685", None),
            (hw.DISPLAY_CONTROLLER, hw.DISPLAY_DRIVER, hw.DISPLAY_MODEL),
        )

    def test_replacement_panel_reports_its_native_size(self):
        # The System card reports the glass size, not the 128x296 chess
        # framebuffer. A regression keeps "128 x 296" for a panel whose RAM
        # is 168x384.
        info = hw.collect_hardware_info(
            CollectHardwareInfoTests._source(
                "6.12.47+rpt-rpi-v7",
                _LOG_A1,
                {"initialized": True, "active_controller": "SSD1685", "panel": "gdey029t71h"},
            )
        )
        self.assertEqual(info.display_resolution, "168 x 384")
        self.assertEqual(info.display_model, 'Good Display GDEY029T71H 2.9" (SSD1685)')
        self.assertEqual(info.display_controller, "SSD1685")

    def test_v1_and_v2_models_differ(self):
        # Guards the actual user-visible fix: the V1 panel must not be labeled a
        # V2 panel. If the two model strings ever collapse, the card would again
        # mislabel an SSD1680 panel as "DGT Centaur V2 panel".
        self.assertNotEqual(hw.DISPLAY_MODEL_SSD1680, hw.DISPLAY_MODEL)
        self.assertIn("V1", hw.DISPLAY_MODEL_SSD1680)
        self.assertIn("V2", hw.DISPLAY_MODEL)


class DeriveDisplayStatusTests(unittest.TestCase):
    """Maps the board-written record to the closed (status, detail) union."""

    def test_none_record_is_unknown(self):
        # No record -> the board has not reported; the card must not claim "ok".
        status, _ = hw.derive_display_status(None)
        self.assertEqual(status, hw.DISPLAY_UNKNOWN)

    def test_initialized_true_is_ok(self):
        status, _ = hw.derive_display_status({"initialized": True})
        self.assertEqual(status, hw.DISPLAY_OK)

    def test_initialized_false_is_failed(self):
        # The simulated/real broken panel: not initialized -> "failed".
        status, detail = hw.derive_display_status({"initialized": False, "error": ""})
        self.assertEqual(status, hw.DISPLAY_FAILED)
        # Falls back to a default cause when the board gave no error string.
        self.assertIn("BUSY", detail)


class DisplayStatusFileRoundTripTests(unittest.TestCase):
    """write_display_status -> read_display_status across the on-disk boundary,
    the actual cross-process channel between the board and web processes."""

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._original = hw.DISPLAY_STATUS_FILE
        hw.DISPLAY_STATUS_FILE = f"{self._tmp.name}/display_status.json"
        self.addCleanup(self._restore)

    def _restore(self):
        hw.DISPLAY_STATUS_FILE = self._original

    def test_missing_file_reads_as_none(self):
        # Before the board writes, the web side must read None (-> "unknown"),
        # never a stale or fabricated success.
        self.assertIsNone(hw.read_display_status())

    def test_write_failure_then_read_round_trips(self):
        # The exact broken-panel path: board writes initialized=False + error,
        # web reads it back intact and derives "failed".
        hw.write_display_status(initialized=False, error="BUSY timeout after 5.0s")
        record = hw.read_display_status()
        self.assertIsNotNone(record)
        self.assertFalse(record["initialized"])
        self.assertEqual(record["error"], "BUSY timeout after 5.0s")
        status, detail = hw.derive_display_status(record)
        self.assertEqual(status, hw.DISPLAY_FAILED)
        self.assertIn("BUSY timeout after 5.0s", detail)

    def test_write_truncates_prior_record(self):
        # A success after a prior failure must fully replace it, so a stale
        # failure from an earlier boot never lingers and mislabels the panel.
        hw.write_display_status(initialized=False, error="old failure")
        hw.write_display_status(initialized=True)
        record = hw.read_display_status()
        self.assertTrue(record["initialized"])
        self.assertIsNone(record["error"])

    def test_busy_timeout_and_controller_round_trip(self):
        # The SSD1680-recovery write must persist busy_timeout (gates the web
        # opt-in) and the active controller, and read them back intact.
        hw.write_display_status(initialized=True, busy_timeout=True, controller="SSD1680")
        record = hw.read_display_status()
        self.assertTrue(record["busy_timeout"])
        self.assertEqual(record["active_controller"], "SSD1680")

    def test_busy_timeout_defaults_false_on_write(self):
        # A plain success (V2 panel) must record busy_timeout False so the web UI
        # keeps the IL3820 opt-in hidden.
        hw.write_display_status(initialized=True)
        record = hw.read_display_status()
        self.assertFalse(record["busy_timeout"])
        self.assertIsNone(record["active_controller"])


if __name__ == "__main__":
    unittest.main()
