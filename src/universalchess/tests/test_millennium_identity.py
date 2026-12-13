# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Millennium emulator answers the app's identity request.

``I`` asks for the board's identity. The reply is ``i`` and the identity text,
ended by a newline, then the XOR checksum of everything before it including
the newline. The text is variable length, so the newline is the only end
marker a client can parse it by: HIARCS Chess Explorer stores identity bytes
until it sees one, then reads the two checksum characters.
"""

import pytest

from universalchess.emulators.millennium import Millennium
from universalchess.tests.millennium_wire import reply, send

# "00" then "55mm" is the 55 mm e-one board, one of the two identities HIARCS
# recognises (the other is "00e-one").
IDENTITY_REPLY = "i0055mm\n"


@pytest.fixture
def emulator():
    sent = []
    built = Millennium(sendMessage_callback=sent.append, manager=None)
    built.sent = sent
    return built


def test_the_identity_reply_ends_its_text_with_a_newline_before_the_checksum(emulator):
    """The identity text is closed by a newline that the checksum covers.

    Why: without the newline HIARCS never leaves its identity state. It
    appends every later byte, every 67-byte position report included, to a
    300-byte buffer with no bound, so it never reads a move and then crashes
    on the overwritten memory. On regression the reply is ``i0055mm`` and its
    checksum with no newline, and the sent bytes differ from the expected
    reply.
    """
    assert send(emulator, "I") is True

    assert emulator.sent == [reply(IDENTITY_REPLY)]
