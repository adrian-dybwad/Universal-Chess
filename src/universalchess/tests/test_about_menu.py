#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the board's System -> Info readout.

Why these tests exist:
  Info replaced an icon menu of non-selectable buttons (Version, CPU, Memory,
  Storage, Uptime) that looked pressable, did nothing when pressed, and left out
  most of what the web System Information card shows -- the host name included.
  The readout is now a paged list of (name, value) fields built by a pure
  function, so these tests pin, through that function: the field order (mirroring the web
  card), the exact formatting of every value, the radio gating the web card
  applies, the em dash for unread values, the warning details that only appear
  for an alarming state, and that a failed telemetry or hardware read degrades to
  fewer fields rather than raising -- the on-board menu must never crash because
  a sensor read failed.
"""

import logging

import pytest

from universalchess.board import boot_report
from universalchess.board import hardware_info as hw
from universalchess.board.hardware_info import HardwareInfo
from universalchess.board.system_info import DiskSnapshot, MemorySnapshot, SystemInfo
from universalchess.board.wireless_capability import WirelessCapability
from universalchess.epaper.info_dialog import InfoDialogWidget
from universalchess.managers import bluez_patch_status
from universalchess.menus import about_menu
from universalchess.menus.catalog.loader import load_catalog
from universalchess.tests.log_records import records_carrying

GIB = 1024**3
EM_DASH = "\u2014"
VERSION = "2.0.0"

SAMPLE_SYSTEM_INFO = SystemInfo(
    hostname="dgt-test",
    cpu_percent=37.5,
    cpu_temperature_celsius=48.3,
    memory=MemorySnapshot(used_bytes=3 * GIB, total_bytes=8 * GIB, percent=37.5),
    disk=DiskSnapshot(used_bytes=10 * GIB, total_bytes=32 * GIB, percent=31.25),
    uptime_seconds=90061.0,
    load_average_1m=0.42,
)

SAMPLE_HARDWARE_INFO = HardwareInfo(
    pi_model="Raspberry Pi Zero 2 W Rev 1.0",
    kernel_release="6.12.47+rpt-rpi-v8",
    wireless_chip="BCM43430B0",
    wifi_firmware_version="1:20240709-2~bpo12+1+rpt3",
    wifi_firmware_package="firmware-brcm80211",
    bluez_version="5.82-1.1+rpt2",
    bluez_stack=bluez_patch_status.STACK_STOCK,
    bluez_stack_summary="Stock distribution bluetoothd.",
    hotspot_health=hw.HEALTH_OK,
    hotspot_summary="BCM43430B0 on kernel 6.12.47: no Bluetooth advertising issue expected.",
    display_model='Waveshare 2.9" e-Paper',
    display_controller="UC8151D",
    display_driver="epd2in9d",
    display_resolution="128 x 296",
    display_status=hw.DISPLAY_OK,
    display_detail="Panel initialized and responding.",
    display_busy_timeout=False,
    display_active_controller="UC8151D",
    os_pretty_name="Raspberry Pi OS (bookworm)",
    os_variant="Lite",
)

BOTH_RADIOS = WirelessCapability(has_wifi=True, has_bluetooth=True, pi_model=None)

TELEMETRY_LABELS = ["Hostname", "CPU", "Memory", "Storage", "Uptime", "Load (1m)"]
WIRELESS_LABELS = ["Wi-Fi / BT chip", "Wi-Fi firmware"]
BLUETOOTH_LABELS = ["BlueZ", "BlueZ stack", "BT advertising"]
HARDWARE_LABELS = [
    "Device",
    "OS",
    "Kernel",
    *WIRELESS_LABELS,
    *BLUETOOTH_LABELS,
    "Display",
    "Display driver",
    "Resolution",
    "Display status",
]


def _build(**overrides) -> list[tuple[str, str]]:
    """Build the Info fields from the full sample, with ``overrides`` applied."""
    arguments = {
        "version": VERSION,
        "system_info": SAMPLE_SYSTEM_INFO,
        "hardware_info": SAMPLE_HARDWARE_INFO,
        "wireless": BOTH_RADIOS,
        "shutdown_was_incomplete": False,
    }
    arguments.update(overrides)
    return about_menu.build_system_info_fields(**arguments)


def _labels(fields: list[tuple[str, str]]) -> list[str]:
    return [name for name, _value in fields]


def _hardware(**overrides) -> HardwareInfo:
    """The sample hardware record with ``overrides`` applied."""
    return HardwareInfo(**{**SAMPLE_HARDWARE_INFO.__dict__, **overrides})


class TestBuildSystemInfoText:
    def test_full_readout_lists_every_field_in_web_card_order(self):
        """Every field is present, in the web card's order, with exact values.

        Why: this is the content contract of the screen -- host name first, as
        the web card leads with it, then version, telemetry, and hardware. The
        whole list is compared so a dropped, duplicated, reordered or
        mis-formatted field all fail here.

        Regression manifestation: the host name is missing (the original
        complaint), a value uses a different divisor or format than the web card,
        or a field moves.
        """
        assert _build() == [
            ("Hostname", "dgt-test"),
            ("Version", VERSION),
            ("CPU", "38% / 48\u00b0C"),
            ("Memory", "38% (3.0 GiB / 8.0 GiB)"),
            ("Storage", "31% (10.0 GiB / 32.0 GiB)"),
            ("Uptime", "1d 1h"),
            ("Load (1m)", "0.42"),
            ("Device", "Raspberry Pi Zero 2 W Rev 1.0"),
            ("OS", "Raspberry Pi OS (bookworm), Lite"),
            ("Kernel", "6.12.47+rpt-rpi-v8"),
            ("Wi-Fi / BT chip", "BCM43430B0"),
            ("Wi-Fi firmware", "1:20240709-2~bpo12+1+rpt3 (firmware-brcm80211)"),
            ("BlueZ", "5.82-1.1+rpt2"),
            ("BlueZ stack", "Stock"),
            ("BT advertising", "OK"),
            ("Display", 'Waveshare 2.9" e-Paper'),
            ("Display driver", "epd2in9d (UC8151D)"),
            ("Resolution", "128 x 296 px"),
            ("Display status", "Working"),
        ]

    @pytest.mark.parametrize(
        ("wireless", "expected_hidden"),
        [
            # Probe answered: no radios at all hides every wireless row.
            (
                WirelessCapability(has_wifi=False, has_bluetooth=False, pi_model=None),
                WIRELESS_LABELS + BLUETOOTH_LABELS,
            ),
            # Wi-Fi only: the combo-die rows stay, BlueZ rows mean nothing.
            (
                WirelessCapability(has_wifi=True, has_bluetooth=False, pi_model=None),
                BLUETOOTH_LABELS,
            ),
            # Bluetooth only (e.g. a dongle): everything stays.
            (WirelessCapability(has_wifi=False, has_bluetooth=True, pi_model=None), []),
            # Probe failed: fail open, as the web card does, since this is the
            # board most likely being diagnosed.
            (None, []),
        ],
    )
    def test_wireless_rows_follow_radio_capability(self, wireless, expected_hidden):
        """Wireless and Bluetooth rows appear only where the radio exists.

        Why: on a plain Pi Zero these rows describe hardware that is not fitted,
        and "BT advertising: Unknown" reads as "possibly broken". The web card
        gates them the same way.

        Regression manifestation: rows for absent radios reappear, or a failed
        probe hides the rows needed to diagnose it.
        """
        labels = _labels(_build(wireless=wireless))
        expected = ["Hostname", "Version", *TELEMETRY_LABELS[1:]] + [
            label for label in HARDWARE_LABELS if label not in expected_hidden
        ]
        assert labels == expected

    def test_missing_telemetry_keeps_version_and_hardware(self):
        """No telemetry drops exactly the telemetry fields, host name included.

        Why: psutil can be missing or a sensor read can fail; the screen must
        still show what it can. Hostname comes from the telemetry read, so it
        goes with it rather than being invented.

        Regression manifestation: the builder raises on ``None``, shows
        placeholder telemetry, or drops the hardware fields too.
        """
        assert _labels(_build(system_info=None)) == ["Version", *HARDWARE_LABELS]

    def test_missing_hardware_keeps_version_and_telemetry(self):
        """No hardware record drops exactly the hardware fields.

        Regression manifestation: the builder raises on ``None`` or loses the
        telemetry fields with it.
        """
        assert _labels(_build(hardware_info=None)) == [
            "Hostname",
            "Version",
            *TELEMETRY_LABELS[1:],
        ]

    def test_unread_values_render_as_an_em_dash(self):
        """Every value that could not be read shows an em dash, never a guess.

        Why: an empty value line would merge visually with the next field's name,
        and a fabricated value ("0 C", "Unknown model") misleads diagnosis.

        Regression manifestation: an empty value, the literal "None", or a
        made-up default for one of these fields.
        """
        system_info = SystemInfo(
            **{
                **SAMPLE_SYSTEM_INFO.__dict__,
                "cpu_temperature_celsius": None,
                "load_average_1m": None,
            }
        )
        hardware_info = _hardware(
            pi_model=None,
            os_pretty_name=None,
            os_variant=None,
            wireless_chip=None,
            wifi_firmware_version=None,
            bluez_version=None,
        )
        fields = dict(_build(version="", system_info=system_info, hardware_info=hardware_info))

        assert fields["Version"] == EM_DASH
        assert fields["CPU"] == f"38% / {EM_DASH}"
        assert fields["Load (1m)"] == EM_DASH
        for label in ("Device", "OS", "Wi-Fi / BT chip", "Wi-Fi firmware", "BlueZ"):
            assert fields[label] == EM_DASH, label

    @pytest.mark.parametrize(
        ("os_pretty_name", "os_variant", "expected"),
        [
            ("Debian GNU/Linux 12 (bookworm)", None, "Debian GNU/Linux 12 (bookworm)"),
            (None, "Lite", "Lite"),
            ("  ", "  ", EM_DASH),
        ],
    )
    def test_os_shows_whichever_parts_were_read(self, os_pretty_name, os_variant, expected):
        """OS joins the distro name and edition, using whichever is present.

        Regression manifestation: a dangling ", " or a blank value when only one
        part of the identity was read.
        """
        hardware_info = _hardware(os_pretty_name=os_pretty_name, os_variant=os_variant)
        assert dict(_build(hardware_info=hardware_info))["OS"] == expected

    def test_firmware_without_a_package_shows_only_the_version(self):
        """Wi-Fi firmware drops the parenthesised package when none was named.

        Regression manifestation: the value reads "1.2.3 (None)" or "1.2.3 ()".
        """
        hardware_info = _hardware(wifi_firmware_version="1.2.3", wifi_firmware_package=None)
        assert dict(_build(hardware_info=hardware_info))["Wi-Fi firmware"] == "1.2.3"

    @pytest.mark.parametrize(
        ("label", "overrides", "expected"),
        [
            # Healthy and undetermined states: the status word alone.
            ("BlueZ stack", {"bluez_stack": bluez_patch_status.STACK_STOCK}, "Stock"),
            ("BlueZ stack", {"bluez_stack": bluez_patch_status.STACK_UNKNOWN}, "Unknown"),
            ("BT advertising", {"hotspot_health": hw.HEALTH_OK}, "OK"),
            ("BT advertising", {"hotspot_health": hw.HEALTH_UNKNOWN}, "Unknown"),
            ("Display status", {"display_status": hw.DISPLAY_OK}, "Working"),
            ("Display status", {"display_status": hw.DISPLAY_UNKNOWN}, "Unknown"),
            # Alarming states: the status word, then the explanation under it.
            (
                "BlueZ stack",
                {
                    "bluez_stack": bluez_patch_status.STACK_PATCHED,
                    "bluez_stack_summary": "Rebuilt.",
                },
                "Patched\nRebuilt.",
            ),
            (
                "BT advertising",
                {"hotspot_health": hw.HEALTH_AFFECTED, "hotspot_summary": "Known fault."},
                "Known issue\nKnown fault.",
            ),
            (
                "Display status",
                {"display_status": hw.DISPLAY_FAILED, "display_detail": "BUSY timeout."},
                "Not responding\nBUSY timeout.",
            ),
        ],
    )
    def test_status_fields_explain_only_alarming_states(self, label, overrides, expected):
        """Status fields show a word, plus the detail only when something is wrong.

        Why: the web card shows a badge and a sentence; on a 128px panel the
        sentence for a healthy state is a page of reassurance nobody needs, but
        for a fault it is the diagnosis. Every member of each closed status set is
        exercised, so a state without a word fails here.

        Regression manifestation: a fault shows only its word (the cause is lost),
        a healthy state spends lines on its summary, or a status raises KeyError.
        """
        fields = dict(_build(hardware_info=_hardware(**overrides)))
        assert fields[label] == expected

    def test_incomplete_shutdown_leads_the_readout(self):
        """A shutdown that damaged the filesystem is the first thing shown.

        Why: the warning is rare and actionable, so it must not sit on the last
        page of a paged list. It is a statement rather than a reading, so it has
        no name and is drawn in the value font.

        Regression manifestation: the warning is missing, shown on a clean
        board, or pushed after the other fields.
        """
        clean = _build(shutdown_was_incomplete=False)
        damaged = _build(shutdown_was_incomplete=True)

        assert ("", "Incomplete shutdown") not in clean
        assert damaged[0] == ("", "Incomplete shutdown")
        assert damaged[1:] == clean


SAFE_READERS = [
    pytest.param(
        about_menu.read_system_info_safely,
        "universalchess.board.system_info.get_system_info",
        id="telemetry",
    ),
    pytest.param(
        about_menu.read_hardware_info_safely,
        "universalchess.board.hardware_info.get_hardware_info",
        id="hardware",
    ),
    pytest.param(
        about_menu.read_wireless_capability_safely,
        "universalchess.board.wireless_capability.get_wireless_capability",
        id="radios",
    ),
]

READ_LOG = logging.getLogger("test_about_menu")


class _ReaderDefectError(Exception):
    """A defect in an Info reader, not an unreadable OS source."""


def _raising(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


class TestSafeReads:
    @pytest.mark.parametrize(("reader", "target"), SAFE_READERS)
    def test_an_unreadable_source_degrades_to_none_without_a_traceback(
        self, monkeypatch, caplog, reader, target
    ):
        """An OS source that cannot be read leaves its fields out of Info.

        Why: a transient sensor, /proc or sysfs error must only shorten the
        screen; it is an expected condition, not a defect.

        How a regression manifests: the read raises (Info fails to open), or a
        record carries a traceback for an ordinary unreadable file.
        """
        monkeypatch.setattr(target, _raising(OSError(5, "Input/output error")))

        assert reader(READ_LOG) is None
        assert [r for r in caplog.records if r.exc_info] == []

    @pytest.mark.parametrize(("reader", "target"), SAFE_READERS)
    def test_a_defect_in_a_source_is_logged_with_its_traceback_and_degrades_to_none(
        self, monkeypatch, caplog, reader, target
    ):
        """A defect in one Info reader is logged with its traceback; the other fields stay.

        Why: every exception was logged at debug as "unavailable", so a defect
        in a reader read as an unreadable file and left nothing to find.

        How a regression manifests: no record carries the error, or the read
        raises and blanks the whole Info screen.
        """
        error = _ReaderDefectError("reader defect")
        monkeypatch.setattr(target, _raising(error))

        assert reader(READ_LOG) is None
        assert len(records_carrying(caplog, error)) == 1


def test_selecting_info_shows_the_fields_in_an_info_dialog(monkeypatch):
    """The Info action opens an Info dialog titled with the row's own label.

    Why: the readout must be the field-list dialog (names over values, paged by
    whole field) and carry the label the user just selected. The display is the
    boundary, so only the step that puts a widget on screen is replaced; the
    dialog it would show is built for real and inspected. The OS reads are
    pinned so the fields are deterministic.

    Regression manifestation: the action reopens a menu or a plain text dialog,
    the title disagrees with the row, or the fields lack the host name.
    """
    from universalchess.app import board_app

    builders = []
    monkeypatch.setattr(board_app, "_show_dialog", builders.append)
    monkeypatch.setattr(board_app, "_get_installed_version", lambda: VERSION)
    monkeypatch.setattr(about_menu, "read_system_info_safely", lambda _log: SAMPLE_SYSTEM_INFO)
    monkeypatch.setattr(about_menu, "read_hardware_info_safely", lambda _log: None)
    monkeypatch.setattr(about_menu, "read_wireless_capability_safely", lambda _log: None)
    monkeypatch.setattr(boot_report, "shutdown_was_incomplete", lambda: False)

    assert board_app._show_system_info() is None  # noqa: SLF001 - the System menu's Info action

    assert len(builders) == 1
    dialog = builders[0](lambda *_a, **_k: None)
    assert isinstance(dialog, InfoDialogWidget)
    assert dialog.title == "Info"
    assert dialog.fields == tuple(_build(hardware_info=None, wireless=None))
    assert ("Hostname", "dgt-test") in dialog.fields


def test_the_system_menu_row_is_named_info():
    """The System menu row that opens this readout is labelled Info.

    Why: "About" promised product information; the screen is a list of device
    details, and the board labels it the way users asked for.

    Regression manifestation: the row reads "About" again, or the row stops
    opening the readout through its action.
    """
    node = load_catalog().get_node("system.about")
    assert node["label"] == "Info"
    assert node["type"] == "action"
    assert node["action"] == "about"
    assert "restore_target" not in node
