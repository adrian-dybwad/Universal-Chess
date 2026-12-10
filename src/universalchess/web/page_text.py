# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Translated text for server-rendered pages, safe to place in HTML.

Bundle strings may carry their own markup (``<strong>``), so a translation is
returned as :class:`markupsafe.Markup` and Jinja does not escape its tags.
Values filled into it go through ``Markup.format``, which escapes every value
that is not itself ``Markup``: a certificate name read from a file or the
request's host is shown as text, while a Markup fragment the template built
(a link, a menu path in ``<strong>``) is kept as markup.
"""

from collections.abc import Callable

from markupsafe import Markup

from universalchess.i18n import translate
from universalchess.services.language_service import SUPPORTED

PageTranslate = Callable[..., Markup]


def page_translator(locale: str) -> PageTranslate:
    """Return ``t(key, **values)`` for templates rendered in ``locale``.

    A value whose placeholder the string lacks, or a placeholder with no value,
    raises from ``format``: the bundle parity test keeps translations and
    English in step, so a mismatch is a template bug to surface, not to hide.

    Raises:
        ValueError: if ``locale`` is not a shipped language. The locale names
            the bundle file, and its strings are marked safe, so only the
            bundles in the repository may be read.

    """
    if locale not in SUPPORTED:
        raise ValueError(f"unsupported language: {locale!r}")

    def t(key: str, /, **values: object) -> Markup:
        text = Markup(translate(locale, key))  # noqa: S704  # nosec B704 - text is a shipped bundle string (locale checked above, key a template constant); values are escaped by format
        return text.format(**values) if values else text

    return t
