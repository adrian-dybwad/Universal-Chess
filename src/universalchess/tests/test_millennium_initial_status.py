# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Millennium emulator gives a newly connected app the board's position.

E²ROM address 02 sets when a ChessLink board sends ``s`` status reports on its
own: 0 after every scan (the default), 1 only in answer to ``S``, 2 at the
period in address 03, and 3-7 when the pieces change. In modes 0 and 2 a real
board reports within moments of an app connecting whether or not anything
moves, so an app such as ChessLink never sends ``S``. The emulator reports on
every lift and place; in modes 0 and 2 it also sends one report after the
app's first command, so that app has the position before a piece is moved.
"""

from unittest.mock import MagicMock

import chess
import pytest

from universalchess.emulators import millennium as millennium_module
from universalchess.emulators.millennium import Millennium
from universalchess.managers.events import EVENT_PLACE_PIECE
from universalchess.tests.millennium_wire import reply, send

AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
LED_INTENSITY = 5
PIECE_PLACE = 1

# The ChessLink app opens with V; HIARCS opens with W0203 (report on change).
FIRST_COMMANDS = [
    pytest.param("V", "v1234", id="version"),
    pytest.param("I", "i0055mm\n", id="identity"),
    pytest.param("R02", "r0200", id="read-report-mode"),
]
REPORTING_WITHOUT_CHANGE = [pytest.param("00", id="every-scan"), pytest.param("02", id="periodic")]
REPORTING_ONLY_WHEN_ASKED_OR_ON_CHANGE = [
    pytest.param("01", id="only-on-S"),
    pytest.param("03", id="on-change"),
    pytest.param("07", id="on-change-debounced"),
]


@pytest.fixture(autouse=True)
def board_stub(monkeypatch):
    stub = MagicMock()
    monkeypatch.setattr(millennium_module, "board", stub)
    monkeypatch.setattr(millennium_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    return stub


@pytest.fixture
def manager():
    """GameManager stand-in after e2e4, whose pieces stand where the game has them."""
    stub = MagicMock()
    stub.get_fen.return_value = AFTER_E4_FEN
    stub.reported_occupancy.return_value = [
        int(chess.Board(AFTER_E4_FEN).piece_at(square) is not None) for square in chess.SQUARES
    ]
    stub.is_guiding_physical_board = False
    stub.board_guidance_count = 0
    return stub


def _emulator(manager):
    sent = []
    built = Millennium(sendMessage_callback=sent.append, manager=manager)
    built.sent = sent
    return built


@pytest.fixture
def emulator(manager):
    return _emulator(manager)


@pytest.fixture
def status_report(manager):
    """The automatic ``s`` report the emulator sends when a piece is placed."""
    reporter = _emulator(manager)
    reporter.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E4, 0)
    assert len(reporter.sent) == 1
    assert reporter.sent[0].startswith(b"s")
    return reporter.sent[0]


@pytest.mark.parametrize(("command", "answer"), FIRST_COMMANDS)
def test_the_first_command_is_followed_by_one_status_report_in_the_default_mode(
    emulator, status_report, command, answer
):
    """In the default mode the app's first command is answered, then the position follows.

    Why: the board answered address 02 with 00, report after every scan, but
    sent a status only on a lift or place, so the ChessLink app showed an empty
    board until a piece moved. On regression the sent list holds the answer
    alone, or the report comes before the answer.
    """
    send(emulator, command)

    assert emulator.sent == [reply(answer), status_report]


def test_only_the_first_command_is_followed_by_a_status_report(emulator, status_report):
    """Later commands get their answer only.

    Why: one report gives the app the position; a report after every command
    would double the traffic of every exchange. On regression a second report
    follows the identity answer.
    """
    send(emulator, "V")
    send(emulator, "I")

    assert emulator.sent == [reply("v1234"), status_report, reply("i0055mm\n")]


@pytest.mark.parametrize("mode", REPORTING_WITHOUT_CHANGE)
def test_a_first_write_setting_a_mode_that_reports_without_change_is_followed_by_a_report(
    emulator, status_report, mode
):
    """An app whose first command keeps reports flowing without change gets the position.

    Why: the mode the first command leaves in place decides, so an app that
    opens by choosing periodic reports is treated as the default is. On
    regression the write's echo arrives alone.
    """
    send(emulator, "W02" + mode)

    assert emulator.sent == [reply("w02" + mode), status_report]


@pytest.mark.parametrize("mode", REPORTING_ONLY_WHEN_ASKED_OR_ON_CHANGE)
def test_a_first_write_setting_a_mode_without_unprompted_reports_gets_its_echo_only(emulator, mode):
    """An app that opens by asking for reports only on S or on change gets no extra report.

    Why: a real board in those modes sends nothing until asked or until a piece
    moves; HIARCS opens with W0203 and then sends S itself. On regression a
    status report follows the echo.
    """
    send(emulator, "W02" + mode)

    assert emulator.sent == [reply("w02" + mode)]


def test_a_first_status_request_gets_one_report_not_two(emulator):
    """An app that opens by asking for the status gets that one answer.

    Why: the answer to S already is the position, so an extra report would
    send it twice. On regression two reports are sent.
    """
    send(emulator, "S")

    assert len(emulator.sent) == 1
    assert emulator.sent[0].startswith(b"s")


def test_without_a_game_manager_the_first_command_gets_its_answer_only():
    """With no game to read, the first command is answered and no report is invented.

    Why: a report needs the game's position; without a manager there is none,
    and a made-up position would show the app a board that does not exist. On
    regression a report is sent or the command raises.
    """
    emulator = _emulator(None)

    send(emulator, "V")

    assert emulator.sent == [reply("v1234")]
