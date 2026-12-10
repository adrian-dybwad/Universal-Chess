# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Board metadata is read from the controller once, and retried until it is.

Why these tests exist
---------------------
The Pegasus emulator answers a phone's serial-number and version requests with
``board.getMetaProperty``, which parses the controller's DGT_SEND_TRADEMARK
reply. The parsed properties are cached so the reply is requested once; a read
that fails (controller not ready, no reply) is not cached, so the next call
asks again. Nothing else covered that contract when the cache moved from a
module global into a holder.
"""

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from universalchess.board import board
from universalchess.utils.holders import Cell, Lazy

TRADEMARK_REPLY = (
    b"Digital Game Technology\n"
    b"Copyright (c) 2021 DGT\n"
    b"serial no: P12345678A, software version: 1.07\n"
    b"build: 210722\n"
    b"hardware version: 1.00\n"
    b"centaur\n"
)


class _Controller:
    """Answers DGT_SEND_TRADEMARK with each reply in turn and counts the requests."""

    def __init__(self, replies: list[bytes | None], *, ready: bool = True) -> None:
        self.ready = ready
        self.requests = 0
        self._replies = replies

    def request_response(self, request: bytes) -> bytes | None:
        assert request == board.command.DGT_SEND_TRADEMARK
        self.requests += 1
        return self._replies.pop(0)


@pytest.fixture
def install_controller(monkeypatch: pytest.MonkeyPatch) -> Callable[[_Controller], _Controller]:
    """Start from an empty metadata cache and install the given controller."""
    monkeypatch.setattr(board, "_board_meta", Lazy(board.read_board_meta))

    def install(controller: _Controller) -> _Controller:
        monkeypatch.setattr(board, "_controller", Cell(controller))
        return controller

    return install


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("tm", "Digital Game Technology\nCopyright (c) 2021 DGT"),
        ("serial no", "P12345678A"),
        ("software version", "1.07"),
        ("build", "210722"),
        ("hardware version", "1.00"),
        ("centaur", ""),
        ("not a property", None),
    ],
)
def test_each_property_is_parsed_from_the_trademark_reply(install_controller, key, expected):
    # Guards the parse: the first two lines are the trademark, later lines are
    # comma-separated "key: value" pairs, a bare word is a key with no value. A
    # broken split shows as a wrong or missing value for that key.
    install_controller(_Controller([TRADEMARK_REPLY]))

    assert board.getMetaProperty(key) == expected


def test_a_parsed_reply_is_not_requested_again(install_controller):
    # Guards the cache: every Pegasus serial-number request reads a property, and
    # each uncached read is a blocking controller round trip. Without the cache
    # the request count rises with every call.
    controller = install_controller(_Controller([TRADEMARK_REPLY]))

    serial = board.getMetaProperty("serial no")
    build = board.getMetaProperty("build")

    assert (serial, build, controller.requests) == ("P12345678A", "210722", 1)


@pytest.mark.parametrize(
    "first_attempt",
    [
        pytest.param(SimpleNamespace(ready=False, reply=TRADEMARK_REPLY), id="not-ready"),
        pytest.param(SimpleNamespace(ready=True, reply=None), id="no-reply"),
        pytest.param(SimpleNamespace(ready=True, reply=b"only one line\n"), id="short-reply"),
    ],
)
def test_a_failed_read_is_retried_on_the_next_call(install_controller, first_attempt):
    # Guards the retry: a board asleep at startup has no metadata on the first
    # call. If a failed read were cached, the board would report no serial
    # number for the rest of the session; the second value below would be None.
    install_controller(_Controller([first_attempt.reply], ready=first_attempt.ready))
    before = board.getMetaProperty("serial no")

    install_controller(_Controller([TRADEMARK_REPLY]))
    after = board.getMetaProperty("serial no")

    assert (before, after) == (None, "P12345678A")
