"""Errors a fake berserk client raises the way the real one does."""

import pytest
import requests


def lichess_refusal(status_code: int, reason: str) -> Exception:
    """The ``ResponseError`` berserk raises when Lichess answers with an error status.

    Skips the calling test when berserk is not installed: the player's handlers
    import berserk to name the error types they catch.
    """
    berserk_exceptions = pytest.importorskip("berserk.exceptions")
    response = requests.Response()
    response.status_code = status_code
    response.reason = reason
    return berserk_exceptions.ResponseError(response)
