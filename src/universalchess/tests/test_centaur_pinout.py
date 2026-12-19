# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Centaur pinout recorded from physical continuity stays aligned with the driver.

Why these tests exist:
    BCM GPIO numbers and destination pins were buzzed on a Centaur. The
    hardware doc is the human record of those connections. The e-paper
    backend and Raspberry Pi board profile drive the same control lines.
    Continuity notes used some Raspberry Pi alternate-function labels that
    do not match the SPI1 names on those GPIO numbers; the record must keep
    the measured BCM-to-pin connections and the Pi names for those GPIOs.

How a regression manifests:
    - Missing doc: a later reader has only driver BCM numbers, not the
      FPC / DFL destinations those lines reach.
    - Doc missing a measured row: that continuity result is lost.
    - Profile or epdconfig RST/DC/BUSY/CS drifting from the doc: software
      drives a line the continuity record names as a different panel pin.
    - Doc copying the continuity-note labels GPIO18=CE1 or GPIO20/21=MISO:
      a rewire would follow the wrong SPI1 function names.
"""

from pathlib import Path

from universalchess.board.profile import profile_for_model
from universalchess.epaper.framework.waveshare import epdconfig

REPO_ROOT = Path(__file__).resolve().parents[3]
PINOUT_DOC = REPO_ROOT / "docs" / "hardware" / "centaur-pinout.md"
MODEL_PI = "Raspberry Pi Zero 2 W Rev 1.0"

# Physical continuity on a Centaur: Pi BCM GPIO to the destination pin.
# Header numbers are the Raspberry Pi 40-pin seats of those BCM GPIOs.
EPAPER_CONTINUITY = (
    # GPIO, header, FPC pin, FPC signal
    (7, 26, 9, "BUSY"),
    (12, 32, 10, "RESET"),
    (16, 36, 11, "D/C"),
    (18, 12, 12, "CS"),
    (21, 40, 13, "SCL"),
    (20, 38, 14, "SDA"),
)

# Continuity reached the DFL chip, not the e-paper FPC. Pi UART TXD/RXD
# sit on these GPIOs; the notes named the DFL side only as RX/TX.
DFL_UART_CONTINUITY = (
    # GPIO, header, DFL pin
    (14, 8, 10),
    (15, 10, 12),
)

# Pi SPI1 names for the GPIOs continuity reached. The notes labeled
# GPIO18 as CE1 and GPIO20/GPIO21 as MISO.
SPI1_FUNCTIONS = {
    18: "CE0",
    16: "CE2",
    20: "MOSI",
    21: "SCLK",
    19: "MISO",
}


def _pinout_text() -> str:
    """Return the continuity record, or fail if the file is missing."""
    assert PINOUT_DOC.is_file(), f"missing continuity record {PINOUT_DOC}"
    return PINOUT_DOC.read_text(encoding="utf-8")


def test_pinout_doc_records_each_e_paper_continuity_row():
    # Why: each buzzed Pi-to-FPC connection is a separate measurement.
    # How a regression manifests: one FPC signal is absent from the table,
    # so that panel pin has no recorded Pi GPIO.
    text = _pinout_text()
    for gpio, header, fpc_pin, signal in EPAPER_CONTINUITY:
        row = f"GPIO{gpio}"
        assert row in text, f"e-paper continuity for {row} is missing"
        assert f"header {header}" in text
        assert f"FPC {fpc_pin}" in text
        assert signal in text


def test_pinout_doc_records_dfl_uart_continuity_apart_from_the_panel():
    # Why: GPIO14 and GPIO15 buzzed to DFL pins 10 and 12. Those numbers
    # also appear on the e-paper FPC (RESET and CS) but are a different
    # connector. How a regression manifests: the UART rows are filed as
    # e-paper pins, or DFL pin 10/12 is omitted.
    text = _pinout_text()
    assert "DFL" in text
    for gpio, header, dfl_pin in DFL_UART_CONTINUITY:
        assert f"GPIO{gpio}" in text
        assert f"header {header}" in text
        assert f"DFL {dfl_pin}" in text


def test_pinout_doc_records_gnd_without_inventing_an_fpc_pin():
    # Why: continuity confirmed GND, and the notes named no destination
    # pin. How a regression manifests: GND is dropped, or a fabricated
    # FPC number is written beside it.
    text = _pinout_text()
    assert "GND" in text
    assert "destination pin was not named" in text


def test_pinout_doc_uses_pi_spi1_names_not_the_continuity_note_labels():
    # Why: the notes labeled GPIO18 CE1 and GPIO20/GPIO21 MISO. Pi SPI1
    # names those GPIOs CE0, MOSI, and SCLK; MISO is GPIO19. How a
    # regression manifests: the record repeats CE1 or MISO on GPIO20/21,
    # or omits that GPIO19 was not in the continuity list.
    text = _pinout_text()
    for gpio, function in SPI1_FUNCTIONS.items():
        assert f"GPIO{gpio}" in text
        assert function in text
    assert "notes labeled GPIO18 as CE1" in text
    assert "notes labeled GPIO20 and GPIO21 as MISO" in text
    assert "GPIO19 was not in the continuity list" in text


def test_pi_driver_control_pins_match_the_continuity_record():
    # Why: the panel driver and Pi profile must keep driving the GPIOs
    # that continuity reached. How a regression manifests: RST/DC/BUSY/CS
    # in profile or epdconfig is a different BCM number from the doc.
    profile = profile_for_model(MODEL_PI)
    backend = epdconfig.RaspberryPi
    assert profile.epaper_busy == backend.BUSY_PIN == 7
    assert profile.epaper_rst == backend.RST_PIN == 12
    assert profile.epaper_dc == backend.DC_PIN == 16
    assert profile.epaper_cs == backend.CS_PIN == 18
    text = _pinout_text()
    assert "GPIO7" in text
    assert "BUSY" in text
    assert "GPIO12" in text
    assert "RESET" in text
    assert "GPIO16" in text
    assert "D/C" in text
    assert "GPIO18" in text
    assert "CS" in text
