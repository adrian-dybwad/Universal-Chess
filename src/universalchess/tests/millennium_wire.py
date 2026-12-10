# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Millennium ChessLink wire framing shared by the Millennium emulator tests."""


def _checksum_hex(text: str) -> str:
    """The two uppercase hex digits of the XOR of every character in ``text``."""
    checksum = 0
    for char in text:
        checksum ^= ord(char)
    return f"{checksum:02X}"


def wire_bytes(text: str) -> list[int]:
    """``text`` framed as the app sends it: XOR checksum, odd parity on every byte."""
    framed = []
    for char in text + _checksum_hex(text):
        value = ord(char)
        framed.append(value if value.bit_count() % 2 else value | 0x80)
    return framed


def send(emulator, text: str) -> bool:
    """Deliver one Millennium command byte by byte, as a transport does.

    Returns whether the command was handled. The parser checks for a checksum
    at every byte, so the command must complete only on its last byte.
    """
    handled = [emulator.parse_byte(byte) for byte in wire_bytes(text)]
    assert not any(handled[:-1]), "the command was framed before its last byte"
    return handled[-1]


def reply(text: str) -> bytearray:
    """The emulator's encoding of reply ``text``: no parity, XOR checksum appended."""
    return bytearray((text + _checksum_hex(text)).encode("ascii"))
