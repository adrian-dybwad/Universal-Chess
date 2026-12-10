# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Manage the device's UI language (locale).

The selected locale is persisted in ``[system] ui_language`` and is the single
device-wide language preference. It selects which translations the board menus,
the e-paper widgets, and the React web app render, *and* the language the AI coach
writes its move commentary in -- there is no separate coach-language setting.
Mirrors the timezone service's persistence pattern, but without an OS apply step:
nothing outside this application's rendering depends on it.

Two facets of a locale:

- **UI translation** (menus/widgets/web): driven by translation bundles/overlays
  keyed by the locale code. Only locales that ship bundles render translated; a
  locale without bundles (or a key missing from one) falls back to English. The
  full :data:`SUPPORTED` set is offered even when its UI bundles are absent,
  because the second facet still applies:
- **Coach commentary**: the coach is an LLM that writes in any of these languages
  from a plain-English language name (see :func:`coach_language_name`), so every
  supported locale yields correctly-localized coach output regardless of whether
  its UI bundle exists yet.

An *unsupported* locale (an unknown or removed value in the ini, or an invalid
value from a caller) resolves to :data:`DEFAULT` on read and raises on write, so
neither the renderer nor the coach is ever handed a locale it cannot honour.
"""

import logging

from universalchess.board.settings import Settings

log = logging.getLogger(__name__)

_SECTION = "system"
_KEY = "ui_language"

# The supported UI locales (ISO 639-1 codes). Adding a language means adding its
# code here plus its label and coach name below; UI translation bundles/overlays
# are optional (missing ones fall back to English), but the coach can already
# write in the new language from its :func:`coach_language_name`.
#
# The first ten are the world's most-spoken languages, in that order. Dutch,
# Polish, Italian, and Turkish follow them on a different basis: they are
# original DGT Centaur firmware languages that are not in that ten (English,
# German, Spanish, French, and Russian already sit there). All four of the tail
# ship the full set of UI bundles.
DEFAULT = "en"
SUPPORTED = {
    "en",
    "es",
    "zh",
    "hi",
    "ar",
    "fr",
    "ru",
    "pt",
    "de",
    "ja",
    "nl",
    "pl",
    "it",
    "tr",
}

# Display labels for the selector, in presentation order. Written as endonyms (in
# the language they name) so a speaker recognises their own language regardless of
# the currently-active UI locale.
_LABELS: dict[str, str] = {
    "en": "English",
    "es": "Español",
    "zh": "中文",
    "hi": "हिन्दी",
    "ar": "العربية",
    "fr": "Français",
    "ru": "Русский",
    "pt": "Português",
    "de": "Deutsch",
    "ja": "日本語",
    "nl": "Nederlands",
    "pl": "Polski",
    "it": "Italiano",
    "tr": "Türkçe",
}
_ORDER: list[str] = [
    "en",
    "es",
    "zh",
    "hi",
    "ar",
    "fr",
    "ru",
    "pt",
    "de",
    "ja",
    "nl",
    "pl",
    "it",
    "tr",
]

# Plain-English language name for each locale, used to instruct the coach LLM
# ("Write your entire response in <name>"). English by design (the model reads the
# instruction reliably in English and the coach's guardrail prompt compares
# against the English name "English" to decide whether to add the directive).
_COACH_NAMES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "zh": "Chinese",
    "hi": "Hindi",
    "ar": "Arabic",
    "fr": "French",
    "ru": "Russian",
    "pt": "Portuguese",
    "de": "German",
    "ja": "Japanese",
    "nl": "Dutch",
    "pl": "Polish",
    "it": "Italian",
    "tr": "Turkish",
}


def list_languages() -> list[dict]:
    """Return the supported locales as ``{"value", "label"}`` option entries.

    The board menu and the web Settings selector render from this one source so
    the offered set cannot drift from :data:`SUPPORTED`.
    """
    return [{"value": code, "label": _LABELS[code]} for code in _ORDER]


def coach_language_name(code: str) -> str:
    """Return the plain-English language name the coach should write in.

    Maps a stored/normalised locale code to the name fed to the coach prompt (e.g.
    ``"es" -> "Spanish"``). An unknown code resolves to the default's name
    (English), matching :func:`get_language`'s fallback so the coach never gets a
    directive for a locale the device does not actually support.
    """
    return _COACH_NAMES.get(code, _COACH_NAMES[DEFAULT])


def current_coach_language_name() -> str:
    """Return the language name the AI coach should write in, right now.

    Composes the device's current locale with :func:`coach_language_name`. There
    is no separate coach-language setting: the coach writes in whatever language
    the device is set to. English yields ``"English"``, which adds no prompt
    directive (the model's native default).

    Both the board and the web coach call this, so the two surfaces cannot ask
    for different languages.
    """
    return coach_language_name(get_language())


def get_language() -> str:
    """Return the device's current UI locale as a supported code.

    Reads ``[system] ui_language`` and guarantees a value the renderer and coach
    can honour: an empty or unsupported stored value resolves to :data:`DEFAULT`
    rather than being surfaced verbatim (which would select a missing bundle and
    mix languages per-string).
    """
    stored = Settings.read(_SECTION, _KEY, DEFAULT) or DEFAULT
    if stored not in SUPPORTED:
        log.warning("ui_language: unsupported stored value %r; using %r", stored, DEFAULT)
        return DEFAULT
    return stored


def set_language(code: str) -> None:
    """Persist ``code`` as the device UI locale.

    Raises:
        ValueError: if ``code`` is not in :data:`SUPPORTED`, so an unknown locale
            is never written (the API turns this into a 400). Validating here
            keeps the persisted value one the renderer and coach can always honour.

    """
    if code not in SUPPORTED:
        raise ValueError(f"unsupported language: {code!r}")
    Settings.write(_SECTION, _KEY, code)
