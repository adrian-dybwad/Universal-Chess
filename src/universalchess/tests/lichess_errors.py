# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Errors a fake berserk client raises the way the real one does.

Each helper skips the calling test when berserk is not installed: the code
under test imports berserk to name the error types it catches.
"""

import io
import json

import pytest
import requests

UNREACHABLE_MESSAGE = "lichess is down"


def _berserk_exceptions():
    return pytest.importorskip("berserk.exceptions")


def lichess_refusal(
    status_code: int, reason: str, headers: dict | None = None, body: dict | None = None
) -> Exception:
    """The ``ResponseError`` berserk raises when Lichess answers with an error status."""
    response = requests.Response()
    response.status_code = status_code
    response.reason = reason
    response.headers.update(headers or {})
    response.raw = io.BytesIO(json.dumps(body).encode() if body is not None else b"")
    return _berserk_exceptions().ResponseError(response)


def lichess_missing_scope(scope: str) -> Exception:
    """The 403 Lichess answers when the token lacks an OAuth scope the request needs."""
    return lichess_refusal(403, "Forbidden", body={"error": f"Missing scope: {scope}"})


def lichess_cloudflare_challenge() -> Exception:
    """The refusal a Cloudflare challenge page produces: the token never reached Lichess."""
    return lichess_refusal(
        403, "Forbidden", {"cf-mitigated": "challenge", "content-type": "text/html"}
    )


def lichess_unreachable() -> Exception:
    """The ``ApiError`` berserk raises when a request cannot reach Lichess at all."""
    return _berserk_exceptions().ApiError(requests.ConnectionError(UNREACHABLE_MESSAGE))
