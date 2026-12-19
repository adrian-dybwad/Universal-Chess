# DGT Centaur pinout (physical continuity)

These connections were measured by continuity on a DGT Centaur. The
BCM GPIO number and the destination pin are the measured facts.
Raspberry Pi 40-pin header numbers and SPI1 / UART alternate-function
names are the published Pi seats of those GPIOs, listed so a header
count and a BCM count stay aligned.

The notes taken during the buzz used some SPI1 labels that do not match
the Pi names for those GPIO numbers. The tables below keep the measured
connections and use the Pi names. The note labels are recorded after
the tables.

Universal Chess drives the e-paper control lines from
`src/universalchess/epaper/framework/waveshare/epdconfig.py` and
`src/universalchess/board/profile.py` (`epaper_rst=12`, `epaper_dc=16`,
`epaper_busy=7`, `epaper_cs=18`) and opens SPI as bus 1, device 0.
The chess MCU link is `/dev/serial0`, which on a Pi is the UART on
GPIO14/GPIO15.

## E-paper 24-pin FPC

Destination pins are the panel FPC numbers from the continuity notes.
FPC 9–14 match the Waveshare 2.9" 24-pin assignment (BUSY, RES#,
D/C#, CS#, clock, data).

| Pi GPIO | Pi header | Pi SPI1 name | Panel FPC | FPC signal |
| --- | --- | --- | --- | --- |
| GPIO7 | header 26 | GPIO | FPC 9 | BUSY |
| GPIO12 | header 32 | PWM / GPIO | FPC 10 | RESET |
| GPIO16 | header 36 | SPI1 CE2, used here as GPIO | FPC 11 | D/C |
| GPIO18 | header 12 | SPI1 CE0 | FPC 12 | CS |
| GPIO21 | header 40 | SPI1 SCLK | FPC 13 | SCL |
| GPIO20 | header 38 | SPI1 MOSI | FPC 14 | SDA |

GND was confirmed on the Pi side. The destination pin was not named
in the notes, so no FPC ground pin is listed here.

GPIO19 was not in the continuity list. GPIO19 is header 35, SPI1 MISO.
The panel is driven as write-only SPI on MOSI and SCLK.

## DFL chip UART

GPIO14 and GPIO15 reached the DFL chip, not the e-paper FPC. DFL pin
numbers 10 and 12 are a different connector from FPC 10 (RESET) and
FPC 12 (CS).

| Pi GPIO | Pi header | Pi UART name | Destination |
| --- | --- | --- | --- |
| GPIO14 | header 8 | UART TXD | DFL 10 (notes: RX/TX) |
| GPIO15 | header 10 | UART RXD | DFL 12 (notes: RX/TX) |

Continuity shows which pins are joined. The notes named both DFL pins
RX/TX and did not assign which DFL pin is receive or transmit.

## Labels on the continuity notes

| GPIO | Label on the notes | Pi name used in this record |
| --- | --- | --- |
| GPIO18 | Chip Enable-CE1 SPI1 | SPI1 CE0. On a Pi, SPI1 CE1 is GPIO17. |
| GPIO16 | CHIP ENABLE-CE2 SPI 1 | SPI1 CE2. Continuity reached FPC 11 D/C, so this board uses the line as GPIO. |
| GPIO20 | MISO SPI 1 | SPI1 MOSI. Continuity reached FPC 14 SDA. |
| GPIO21 | MISO SPI 1 | SPI1 SCLK. Continuity reached FPC 13 SCL. |
| GPIO12 | PWM | GPIO used as panel RESET. PWM is a Pi alternate function of GPIO12. |

The notes labeled GPIO18 as CE1. The notes labeled GPIO20 and GPIO21 as MISO.
Those strings are the note labels; the measured connections are GPIO18 to
FPC 12 CS, GPIO20 to FPC 14 SDA, and GPIO21 to FPC 13 SCL.
