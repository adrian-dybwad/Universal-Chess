# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the serial board controller handles failures on its threads.

``SyncCentaur`` parses the board's byte stream on a listener thread, runs piece
callbacks on a worker thread, and re-probes a silent board on a retry thread.
Every step of that path was wrapped in ``except Exception`` that logged one
line, so a defect anywhere in it read like a noisy serial line. These tests pin
what each layer now absorbs: input the board can really send, application
callbacks that fail, and a port that has gone away. Anything else is a defect
and reaches a boundary that logs it with its traceback.

The listener loop and the retry worker tests call those thread targets
directly. The request tests start a controller the public way, on a fake port
given through ``open_port``.
"""

import logging
import termios
import threading
import time

import pytest

pytest.importorskip("serial")

from universalchess.board import sync_centaur
from universalchess.board.sync_centaur import SyncCentaur, command
from universalchess.tests.log_records import records_carrying

# The header that introduces a key event in a key payload, followed by the code
# byte; a non-zero first code byte is a key-down.
KEY_EVENT_HEADER = bytes([0x00, 0x14, 0x0A, 0x05])
# A button code no Key member has: the board's codes are 0x01-0x40 (see
# DGT_BUTTON_CODES) and 0x20 is not among them, so its key-down 0xA0 is unknown.
UNKNOWN_BUTTON_CODE = 0x20
LIFT, PLACE = 0x40, 0x41
SQUARE = 0x10
FOLLOWING_BYTE = 0x00
CALLBACK_WAIT_SECONDS = 2.0


class ControllerDefectError(RuntimeError):
    """Stands in for a programming error in code the controller calls."""


def _controller() -> SyncCentaur:
    """A controller with no port and no background initialisation, accepting keys.

    An empty key payload is the board's "key buffer drained" answer, which ends
    the stale-key discard every fresh controller starts in.
    """
    controller = SyncCentaur(developer_mode=False, auto_init=False)
    controller.handle_key_payload(b"")
    return controller


def _packet(packet_type: int, payload: bytes) -> bytes:
    """Frame ``payload`` the way the board does: type, length, address, payload, checksum."""
    length = 5 + len(payload) + 1
    body = bytes([packet_type, (length >> 7) & 0x7F, length & 0x7F, 0x00, 0x00]) + payload
    return body + bytes([sum(body) % 128])


def test_an_unknown_button_code_is_a_warning_and_queues_no_key(caplog):
    """A key event whose code no Key member has is reported and dropped.

    Why: the board can send codes the enum does not list. ``Key(code)`` raises
    ValueError for them, which the payload handler's catch-all logged as
    "Error: 160 is not a valid Key". It is now a warning naming the code.
    How the regression manifests: no warning naming the code, a key queued,
    or the ValueError escaping the handler.
    """
    controller = _controller()

    controller.handle_key_payload(KEY_EVENT_HEADER + bytes([UNKNOWN_BUTTON_CODE, 0x00]))

    assert controller.key_up_queue.empty()
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert [r.getMessage() for r in warnings] == ["Ignoring unknown key code 0xa0"]


def test_a_failing_piece_callback_is_logged_and_the_next_event_is_delivered(caplog):
    """One piece callback raising leaves the callback worker running.

    Why: the worker runs the application's piece listener; it must survive a
    failing call and record where the failure came from. The payload carries
    a lift and a place, and the listener fails on the lift. How the regression
    manifests: the place never arrives (the worker died), or the record
    carries no exc_info.
    """
    controller = _controller()
    defect = ControllerDefectError("listener bug")
    delivered = []
    place_delivered = threading.Event()

    def listener(piece_event, field_hex, _time_in_seconds):
        if piece_event == 0:
            raise defect
        delivered.append((piece_event, field_hex))
        place_delivered.set()

    controller.piece_listener = listener

    controller.handle_board_payload(bytes([LIFT, SQUARE, PLACE, SQUARE]))

    assert place_delivered.wait(CALLBACK_WAIT_SECONDS)
    assert delivered == [(1, SQUARE)]
    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_handling_a_packet_is_logged_and_the_rest_of_the_burst_is_parsed(caplog):
    """A handler bug is logged with its traceback and does not cost the bytes after it.

    Why: packet routing and the board-payload handler each caught every
    exception as "Error: ...", so a defect looked like line noise. The
    boundary is now the one packet: the defect is recorded with a traceback
    and the next byte still reaches the parser. How the regression manifests:
    no record carries the defect's exc_info, the defect escapes the parser
    (which would drop the rest of a serial burst), or the following byte is
    not in the buffer.
    """
    controller = _controller()
    controller.ready = True
    defect = ControllerDefectError("payload handler bug")

    def broken_handler(_payload):
        raise defect

    controller.handle_board_payload = broken_handler
    move_packet = _packet(sync_centaur.DGT_BUS_SEND_CHANGES_RESP, bytes([LIFT, SQUARE]))

    for byte in move_packet + bytes([FOLLOWING_BYTE]):
        controller.processResponse(byte)

    assert len(records_carrying(caplog, defect)) == 1
    assert controller.response_buffer == bytearray([FOLLOWING_BYTE])


class _ChunkSerial:
    """Fake port that returns each chunk from one read, then stops the listener."""

    def __init__(self, controller, chunks):
        self.is_open = True
        self.in_waiting = 0
        self._controller = controller
        self._chunks = list(chunks)

    def read(self, _size):
        if self._chunks:
            return self._chunks.pop(0)
        self._controller.listener_running = False
        return b""


def test_a_defect_parsing_input_is_logged_and_the_listener_goes_on(caplog):
    """The listener loop records a defect with its traceback and keeps reading.

    Why: the loop is the listener thread's boundary; it logged one line with
    no traceback. How the regression manifests: no record carries the
    defect's exc_info, or the listener stops before the next chunk.
    """
    controller = _controller()
    defect = ControllerDefectError("parser bug")
    parsed = []

    def process(byte):
        parsed.append(byte)
        if len(parsed) == 1:
            raise defect

    controller.processResponse = process
    controller.ser = _ChunkSerial(controller, [b"\x01", b"\x02"])
    controller.listener_running = True

    controller._listener_thread()

    assert len(records_carrying(caplog, defect)) == 1
    assert parsed == [0x01, 0x02]


class _ProbeSerial:
    """A port whose writes call ``on_write``; closing and flushing do nothing."""

    is_open = True

    def __init__(self, on_write):
        self._on_write = on_write

    def write(self, _data):
        self._on_write()

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def close(self):
        pass


def _raise(error):
    def raiser():
        raise error

    return raiser


def _run_one_retry(controller):
    """Run the discovery retry worker in this thread with no wait between probes."""
    controller.discovery_retry_seconds = 0
    controller.listener_running = True
    controller._discovery_retry_worker()


def test_a_port_gone_during_discovery_stops_the_retries(caplog):
    """An OSError from the probe ends the retry worker with a warning.

    Why: a vanished port needs a fresh controller; retrying would spin. How
    the regression manifests: the OSError escapes, or no warning is logged.
    """
    controller = _controller()
    controller.ser = _ProbeSerial(_raise(OSError(5, "Input/output error")))

    _run_one_retry(controller)

    assert any("stopping retries" in r.getMessage() for r in caplog.records)


def test_a_defect_during_discovery_is_not_reported_as_a_lost_port():
    """Anything but an OSError from the probe propagates out of the retry worker.

    Why: the worker caught every exception as "retry probe failed", so a bug
    in the probe read like an unplugged board. How the regression manifests:
    the worker returns normally.
    """
    controller = _controller()
    controller.ser = _ProbeSerial(_raise(ControllerDefectError("probe bug")))

    with pytest.raises(ControllerDefectError):
        _run_one_retry(controller)


def test_a_retry_racing_cleanup_stops_quietly():
    """A probe that finds the port already dropped by cleanup ends the worker.

    Why: cleanup signals the stop and then sets ``ser`` to None; a retry that
    passed its stop check before that reads ``self.ser.write`` on None. Here
    cleanup runs during the probe's first write, so its second write meets
    None. How the regression manifests: the AttributeError escapes the worker.
    """
    controller = _controller()
    controller.ser = _ProbeSerial(lambda: controller.cleanup(leds_off=False))

    _run_one_retry(controller)

    assert controller.ser is None


class _UnflushablePort(_ProbeSerial):
    """A port whose buffer flush raises ``flush_error``; records whether it closed."""

    def __init__(self, flush_error):
        super().__init__(on_write=lambda: None)
        self.flush_error = flush_error
        self.closed = False

    def reset_input_buffer(self):
        raise self.flush_error

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "flush_error",
    [
        pytest.param(OSError(5, "Input/output error"), id="os-error"),
        pytest.param(termios.error(5, "Input/output error"), id="termios-error"),
    ],
)
def test_a_port_that_cannot_flush_is_still_closed(flush_error):
    """Teardown closes the port even when flushing its buffers fails.

    Why: pyserial's flush calls ``termios.tcflush``, whose ``termios.error`` is
    not an OSError, and a dying port raises OSError. Either must not stop the
    close. How the regression manifests: the error escapes cleanup, or the
    port is left open and referenced.
    """
    controller = _controller()
    port = _UnflushablePort(flush_error)
    controller.ser = port

    controller.cleanup(leds_off=False)

    assert port.closed is True
    assert controller.ser is None


# request_response waits timeout + 5 s for the request worker's answer, so an
# answer well inside that came from the worker, not from the wait running out.
REQUEST_TIMEOUT_SECONDS = 0.2
PROMPT_ANSWER_SECONDS = 2.0
PORT_READ_TIMEOUT_SECONDS = 0.05


class _FailablePort:
    """A port the board never answers on; ``fail_with`` makes every write raise it."""

    in_waiting = 0

    def __init__(self):
        self.is_open = True
        self.fail_with = None
        self._closed = threading.Event()

    def read(self, _size=1):
        self._closed.wait(PORT_READ_TIMEOUT_SECONDS)
        return b""

    def write(self, data):
        if self.fail_with is not None:
            raise self.fail_with
        return len(data)

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def close(self):
        self.is_open = False
        self._closed.set()


@pytest.fixture
def running_controller():
    """A controller started on a fake port, with its listener and request worker running."""
    port = _FailablePort()
    controller = SyncCentaur(developer_mode=False, auto_init=False, open_port=lambda: port)
    controller.run_background()
    yield controller, port
    controller.cleanup(leds_off=False)


def _request(controller):
    return controller.request_response(command.DGT_SEND_TRADEMARK, timeout=REQUEST_TIMEOUT_SECONDS)


def _write_fails(port):
    port.fail_with = OSError(5, "Input/output error")


def _port_closes(port):
    port.is_open = False


@pytest.mark.parametrize("break_port", [_write_fails, _port_closes])
def test_a_request_on_a_failed_port_gets_no_answer_at_once(running_controller, break_port):
    """Every request on a port that failed or closed returns None at once.

    Why: a write that failed ended the request worker without answering, so
    its caller waited the timeout plus five seconds per attempt (28 s for the
    sleep at shutdown) and every later request did the same against a worker
    that was gone. A closed port was answered with a bare ``Exception``, where
    callers handle only None as "no answer". How the regression manifests: a
    request returns None only after the long wait, or raises.
    """
    controller, port = running_controller
    break_port(port)

    for _ in range(2):
        started = time.monotonic()
        assert _request(controller) is None
        assert time.monotonic() - started < PROMPT_ANSWER_SECONDS


def test_a_sleep_on_a_failed_port_reports_failure_without_retrying(running_controller):
    """Sleeping the board on a failed port reports False without waiting out retries.

    Why: shutdown sleeps the board with three retries, and each retry on a dead
    port fails the same way. How the regression manifests: the sleep takes
    the retry delays (or the long waits) before returning, or returns True.
    """
    controller, port = running_controller
    _write_fails(port)

    started = time.monotonic()
    assert controller.sleep(retries=3, retry_delay=PROMPT_ANSWER_SECONDS) is False
    assert time.monotonic() - started < PROMPT_ANSWER_SECONDS


def test_a_failed_port_is_logged_once_while_it_stays_failed(running_controller, caplog):
    """The request worker warns once about a failed port, not once per request.

    Why: the poll loop queues two commands every 50 ms, so a warning per
    failure would be forty a second. How the regression manifests: no warning,
    or one per request; or a failed request leaves its response waiter set,
    which the next request reports as "waiter still set".
    """
    controller, port = running_controller
    error = OSError(5, "Input/output error")
    port.fail_with = error

    for _ in range(3):
        assert _request(controller) is None

    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and sync_centaur.PORT_FAILED_MESSAGE in r.getMessage()
    ]
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert [r for r in caplog.records if "waiter still set" in r.getMessage()] == []
