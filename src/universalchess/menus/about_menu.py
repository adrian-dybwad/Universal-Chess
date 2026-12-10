# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The System -> Info readout: device details as paged name/value fields.

Info shows on the board what the web System Information card shows -- host
name, version, live telemetry and hardware identity -- as text rather than as a
menu: the rows used to be non-selectable icon buttons that looked pressable and
did nothing, and spent a button's height on every reading.

:func:`build_system_info_fields` is pure: it turns already-read records into
an ordered list of (translated name, value) pairs, which the Info dialog draws
as a small name over its value, paged by whole field. The ``read_*_safely`` helpers
are the OS boundary; each degrades a failed read to ``None`` so the screen shows
fewer fields instead of crashing the menu.
"""

import logging
from collections.abc import Callable

from universalchess.board import hardware_info as hw
from universalchess.board import system_info, wireless_capability
from universalchess.board.hardware_info import HardwareInfo
from universalchess.board.system_info import (
    SystemInfo,
    format_gibibytes,
    format_percent,
    format_temperature_celsius,
    format_uptime,
)
from universalchess.board.wireless_capability import WirelessCapability
from universalchess.i18n import t
from universalchess.managers import bluez_patch_status

_EM_DASH = "\u2014"

# Status word for each member of the three closed status sets the hardware
# record carries, and whether that state is alarming enough to show its
# explanation under the word. A state missing here raises KeyError, so adding
# one to hardware_info forces a decision about how Info presents it.
_BLUEZ_STACK_STATUS = {
    bluez_patch_status.STACK_STOCK: ("about.status_stock", False),
    bluez_patch_status.STACK_PATCHED: ("about.status_patched", True),
    bluez_patch_status.STACK_UNKNOWN: ("common.unknown", False),
}
_ADVERTISING_STATUS = {
    hw.HEALTH_OK: ("about.status_ok", False),
    hw.HEALTH_AFFECTED: ("about.status_known_issue", True),
    hw.HEALTH_UNKNOWN: ("common.unknown", False),
}
_DISPLAY_STATUS = {
    hw.DISPLAY_OK: ("about.status_working", False),
    hw.DISPLAY_FAILED: ("about.status_not_responding", True),
    hw.DISPLAY_UNKNOWN: ("common.unknown", False),
}


def build_system_info_fields(
    *,
    version: str,
    system_info: SystemInfo | None,
    hardware_info: HardwareInfo | None,
    wireless: WirelessCapability | None,
    shutdown_was_incomplete: bool,
) -> list[tuple[str, str]]:
    """Build the Info readout as (name, value) fields in display order.

    Order mirrors the web System Information card: host name, then version,
    telemetry, and hardware identity. An incomplete-shutdown warning, when the
    boot audit found one, leads as a nameless field so it is not on the last
    page; it is a statement rather than a reading.

    ``system_info`` / ``hardware_info`` are ``None`` when their read failed;
    their fields are then omitted (the host name with the telemetry, since it
    comes from that read) rather than shown with invented values. A value that
    was read as absent shows an em dash. ``wireless`` is ``None`` when the radio
    probe failed, which keeps every wireless field -- the board that cannot
    answer the probe is the one being diagnosed, as on the web card.
    """
    fields: list[tuple[str, str]] = []
    if shutdown_was_incomplete:
        fields.append(("", t("about.incomplete_shutdown")))
    if system_info is not None:
        fields.append((t("about.hostname"), _or_dash(system_info.hostname)))
    fields.append((t("about.version"), _or_dash(version)))
    if system_info is not None:
        fields.extend(_telemetry_fields(system_info))
    if hardware_info is not None:
        fields.extend(_hardware_fields(hardware_info, wireless))
    return fields


def _telemetry_fields(info: SystemInfo) -> list[tuple[str, str]]:
    """Format the live readings that follow Version the way the web card does."""
    temperature = format_temperature_celsius(info.cpu_temperature_celsius)
    cpu = f"{format_percent(info.cpu_percent)} / {temperature}"
    load = _EM_DASH if info.load_average_1m is None else f"{info.load_average_1m:.2f}"
    return [
        (t("about.cpu"), cpu),
        (
            t("about.memory"),
            _usage(info.memory.percent, info.memory.used_bytes, info.memory.total_bytes),
        ),
        (
            t("about.storage"),
            _usage(info.disk.percent, info.disk.used_bytes, info.disk.total_bytes),
        ),
        (t("about.uptime"), format_uptime(info.uptime_seconds)),
        (t("about.load"), load),
    ]


def _hardware_fields(
    info: HardwareInfo, wireless: WirelessCapability | None
) -> list[tuple[str, str]]:
    """List the hardware identity, with radio fields gated on the radio being fitted.

    The chip and firmware fields describe the combo die, so they stay whenever
    either radio is present; the BlueZ fields mean nothing without a Bluetooth
    controller.
    """
    show_wireless = wireless is None or wireless.has_wifi or wireless.has_bluetooth
    show_bluetooth = wireless is None or wireless.has_bluetooth

    fields = [
        (t("about.device"), _or_dash(info.pi_model)),
        (t("about.os"), _os_edition(info.os_pretty_name, info.os_variant)),
        (t("about.kernel"), _or_dash(info.kernel_release)),
    ]
    if show_wireless:
        fields += [
            (t("about.wifi_bt_chip"), _or_dash(info.wireless_chip)),
            (
                t("about.wifi_firmware"),
                _wifi_firmware(info.wifi_firmware_version, info.wifi_firmware_package),
            ),
        ]
    if show_bluetooth:
        fields += [
            (t("about.bluez"), _or_dash(info.bluez_version)),
            (
                t("about.bluez_stack"),
                _status(_BLUEZ_STACK_STATUS, info.bluez_stack, info.bluez_stack_summary),
            ),
            (
                t("about.bt_advertising"),
                _status(_ADVERTISING_STATUS, info.hotspot_health, info.hotspot_summary),
            ),
        ]
    fields += [
        (t("about.display"), _or_dash(info.display_model)),
        (t("about.display_driver"), f"{info.display_driver} ({info.display_controller})"),
        (t("about.resolution"), f"{info.display_resolution} px"),
        (
            t("about.display_status"),
            _status(_DISPLAY_STATUS, info.display_status, info.display_detail),
        ),
    ]
    return fields


def _or_dash(value: str | None) -> str:
    """Return the value itself, or an em dash when it is missing or blank."""
    return value if value and value.strip() else _EM_DASH


def _usage(percent: float, used_bytes: int, total_bytes: int) -> str:
    """Format percent with used and total, e.g. "38% (3.0 GiB / 8.0 GiB)"."""
    used, total = format_gibibytes(used_bytes), format_gibibytes(total_bytes)
    return f"{format_percent(percent)} ({used} / {total})"


def _os_edition(pretty_name: str | None, variant: str | None) -> str:
    """Join the distro name and Lite/Desktop edition, using whichever part was read."""
    parts = [part.strip() for part in (pretty_name, variant) if part and part.strip()]
    return ", ".join(parts) if parts else _EM_DASH


def _wifi_firmware(version: str | None, package: str | None) -> str:
    """Name the firmware version with its package, since the package differs per distro."""
    if not version or not version.strip():
        return _EM_DASH
    return f"{version} ({package})" if package and package.strip() else version


def _status(statuses: dict[str, tuple[str, bool]], state: str, detail: str) -> str:
    """Translate the status word, with ``detail`` under it for an alarming state."""
    key, alarming = statuses[state]
    word = t(key)
    return f"{word}\n{detail}" if alarming and detail else word


def read_system_info_safely(log: logging.Logger) -> SystemInfo | None:
    """Collect telemetry, or ``None`` when psutil or a sensor read fails."""
    return _read_safely(system_info.get_system_info, "System telemetry", log)


def read_hardware_info_safely(log: logging.Logger) -> HardwareInfo | None:
    """Collect hardware identity, or ``None`` when any of its OS reads fails.

    The record is assembled from dpkg, the kernel log, os-release and a status
    file the display writes; any of those can be unreadable on a damaged or
    unusual image, and Info then shows the telemetry alone.
    """
    return _read_safely(hw.get_hardware_info, "Hardware info", log)


def read_wireless_capability_safely(
    log: logging.Logger,
) -> WirelessCapability | None:
    """Probe which radios are fitted, or ``None`` when the probe fails.

    ``None`` keeps every wireless field visible, which is what diagnosing a
    board whose probe fails needs.
    """
    return _read_safely(wireless_capability.get_wireless_capability, "Radio capability", log)


def _read_safely[T](read: Callable[[], T], what: str, log: logging.Logger) -> T | None:
    """Run one OS read for Info, degrading a failure to ``None``.

    An unreadable source (``OSError`` from psutil, /proc or sysfs) is logged at
    debug: Info shows fewer fields and nothing is wrong with the software. The
    hardware and radio readers handle their own ``OSError`` cases, so anything
    else is a defect, logged with its traceback; the source still degrades to
    ``None`` so the other fields are shown.
    """
    try:
        return read()
    except OSError as e:
        log.debug("%s unavailable: %s", what, e)
        return None
    except Exception:
        # Boundary: one source's defect must not blank the rest of the Info screen.
        log.exception("%s read failed", what)
        return None
