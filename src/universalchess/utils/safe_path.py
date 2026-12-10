# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Filesystem path containment guard shared across the app.

Single defense against path traversal (CWE-22, "Uncontrolled data used in a path
expression"). Any filesystem path built from untrusted input (HTTP request data,
route parameters, uploaded filenames, resource names) must be resolved through
``safe_under_base`` before it reaches ``open``/``os.*``/``send_file``.

Implementation notes:
  - Normalization uses ``os.path.realpath`` (follows symlinks and removes ``..``)
    rather than ``pathlib.Path.resolve()``. The os.path form is the
    normalization that static analysis (CodeQL ``py/path-injection``) recognizes
    as part of a valid containment guard; ``Path.resolve()`` is itself reported
    as a path access and its result is not treated as sanitized.
  - Containment is enforced with an explicit ``startswith(base + os.sep)`` check
    on the normalized strings, the documented and tool-recognized pattern, in
    place of ``Path.relative_to`` (which static analysis does not model as a
    barrier).
  - Every leading separator is stripped from each part before joining, because
    ``os.path.join(base, "/abs")`` discards ``base`` and returns ``/abs``; the
    strip is what prevents an absolute-path payload from escaping the base.
"""

import os

__all__ = ["safe_under_base"]


def safe_under_base(base, *user_parts):
    """Resolve untrusted ``user_parts`` under ``base``, enforcing containment.

    Returns the contained absolute path as a ``str`` so callers can pass it
    straight to ``open``/``os.*``/``send_file``, or ``None`` when a part is
    missing/empty or the resolved path escapes ``base``.

    Args:
        base: Trusted base directory the result must stay within.
        *user_parts: One or more untrusted path segments to join under ``base``.

    Returns:
        The normalized absolute path string inside ``base``, or ``None`` if the
        input is empty, contains a NUL byte, or would escape ``base``.

    A URL-decoded ``%00`` arrives here from route parameters, and
    ``os.path.realpath`` raises ValueError on it; refusing it keeps every caller's
    None branch the only outcome for unusable input.

    """
    if not user_parts or any(part is None or str(part) == "" for part in user_parts):
        return None
    if any("\x00" in str(part) for part in user_parts):
        return None

    base_real = os.path.realpath(base)
    stripped = [str(part).lstrip("/").lstrip("\\") for part in user_parts]
    candidate = os.path.realpath(os.path.join(base_real, *stripped))

    # Containment check on normalized paths: candidate must be base itself or a
    # descendant of base. The os.sep suffix prevents a sibling like
    # "/home/pi-evil" from matching base "/home/pi".
    if candidate != base_real and not candidate.startswith(base_real + os.sep):
        return None
    return candidate
