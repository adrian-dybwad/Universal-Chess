"""The exceptions a Lichess API call raises when Lichess or the network fails."""

import requests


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
