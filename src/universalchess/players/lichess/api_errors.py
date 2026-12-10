# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The exceptions a Lichess call raises when Lichess or the network fails, and what each means."""

from enum import Enum, auto
from http import HTTPStatus

import requests


class LichessFailure(Enum):
    """Why a Lichess call failed, in the terms a user can act on."""

    TOKEN_REJECTED = auto()
    """Lichess answered 401: it judged the token and refused it."""
    HOST_BLOCKED = auto()
    """A Cloudflare challenge answered: the token never reached Lichess."""
    UNREACHABLE = auto()
    """No answer: the network, DNS, a timeout, or a stream that dropped."""
    REFUSED = auto()
    """Any other answer: an error status, or a body that is not JSON."""


def lichess_api_errors() -> tuple[type[Exception], ...]:
    """Exception types for a failure outside this program: the network or the server.

    berserk wraps a request that cannot be sent in ``ApiError`` and an error
    status in ``ResponseError``, both ``BerserkError``. It does not wrap reading
    a streamed response, which raises ``requests``' own errors (an aborted
    stream included), or a body that is not JSON, which raises ``ValueError``.
    Anything else from a Lichess call is a defect and is left to propagate.

    A function, not a constant: berserk is optional, so it is imported when an
    ``except`` clause naming these types is evaluated, which only happens once
    a Lichess call has raised.
    """
    from berserk.exceptions import BerserkError

    return (BerserkError, requests.RequestException, ValueError)


def is_cloudflare_challenge(exc: BaseException) -> bool:
    """Report whether Lichess (or its CDN) answered with a Cloudflare Challenge Page.

    A JavaScript challenge cannot be solved by berserk/requests, so the token
    was never checked: ``lichess.dev`` currently answers ``GET /api/account``
    with a Challenge Page instead of a JSON 401. Treating that as
    ``auth_failed`` told the user to re-check a token that never reached the
    API.

    Detection uses Cloudflare's documented signal only: the response header
    ``cf-mitigated: challenge`` (set for every Challenge Page type). HTML body
    fingerprints (``Just a moment``, script hostnames) change and are not the
    supported check.
    """
    response = getattr(exc, "response", None)
    if response is None:
        return False
    headers = getattr(response, "headers", None) or {}
    return str(headers.get("cf-mitigated", "")).lower() == "challenge"


def classify_lichess_failure(error: Exception) -> LichessFailure:
    """Say why ``error``, one of :func:`lichess_api_errors`, failed.

    Only an answer carries a ``response``: berserk's ``ResponseError`` and
    ``requests``' ``HTTPError`` do, while an ``ApiError`` wrapping a request
    that was never answered does not. A 401 is the only status that judges
    the token; reporting every failure as one sent users to replace a working
    token while Lichess was down.
    """
    if is_cloudflare_challenge(error):
        return LichessFailure.HOST_BLOCKED
    response = getattr(error, "response", None)
    if response is not None:
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            return LichessFailure.TOKEN_REJECTED
        return LichessFailure.REFUSED
    if isinstance(error, ValueError):
        return LichessFailure.REFUSED
    return LichessFailure.UNREACHABLE
