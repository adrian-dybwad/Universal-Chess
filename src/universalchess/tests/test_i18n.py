# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the runtime string localizer (i18n package).

``t(key, **kwargs)`` resolves a key against the active-locale bundle, falling
back to English and then to the key itself, and interpolates via str.format.
The active locale is read from the language service and cached; these tests
force it via monkeypatch + refresh and reset the module cache around each test
so no locale leaks between tests.

Each test states the regression it guards and how it would surface.
"""

import logging
import re

import pytest

from universalchess import i18n


@pytest.fixture(autouse=True)
def reset_i18n_state(monkeypatch):
    """Reset the cached active locale and bundles around each test.

    The module memoises the resolved locale and loaded bundles; without a reset
    a locale chosen by one test would leak into the next. Default the language
    to English unless a test overrides it, so lookups are deterministic offline.
    """
    i18n._active_locale.clear()
    i18n._bundles.clear()
    monkeypatch.setattr("universalchess.services.language_service.get_language", lambda: "en")
    yield
    i18n._active_locale.clear()
    i18n._bundles.clear()


def _set_locale(monkeypatch, code):
    monkeypatch.setattr("universalchess.services.language_service.get_language", lambda: code)
    i18n.refresh_active_language()


class _LanguageDefectError(Exception):
    """A failure ``get_language`` never raises, standing in for a defect."""


def test_a_defect_resolving_the_language_is_an_error_and_renders_english(monkeypatch, caplog):
    """A defect resolving the UI language is an error, and rendering falls back.

    Why: ``get_language`` has no expected failure (the settings reader recovers
    from bad files itself), so anything it raises is a defect; it was logged
    as a warning. Rendering continues in English because every board string
    goes through this lookup.

    How a regression manifests: the refresh raises, does not return English,
    or the record is not an error carrying the defect.
    """
    defect = _LanguageDefectError()

    def get_language():
        raise defect

    monkeypatch.setattr("universalchess.services.language_service.get_language", get_language)

    assert i18n.refresh_active_language() == i18n.DEFAULT_LOCALE
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].exc_info[1] is defect


def test_returns_english_for_known_key():
    """t() returns the English string for a known key in the default locale.

    Guards the base lookup path every widget relies on. A regression here (wrong
    bundle path, key mismatch) would surface as the raw key rendering on screen.
    """
    assert i18n.t("common.enabled") == "Enabled"
    assert i18n.t("game_over.result.white_wins") == "White wins"


def test_returns_spanish_when_locale_is_spanish(monkeypatch):
    """t() returns the Spanish string when the active locale is Spanish.

    Guards the whole point of the module: switching the device locale must change
    the rendered string. A regression that ignored the locale would keep showing
    English.
    """
    _set_locale(monkeypatch, "es")
    assert i18n.t("common.enabled") == "Activado"
    assert i18n.t("game_over.result.white_wins") == "Ganan las blancas"


def test_returns_french_when_locale_is_french(monkeypatch):
    """t() returns the French string when the active locale is French.

    Why: French is a shipped UI locale with its own bundle. A regression that
    wired only Spanish would keep showing English (or Spanish) here.
    """
    _set_locale(monkeypatch, "fr")
    assert i18n.t("common.enabled") == "Activé"
    assert i18n.t("game_over.result.white_wins") == "Les blancs gagnent"


def test_returns_german_when_locale_is_german(monkeypatch):
    """t() returns the German string when the active locale is German.

    Why: German is a shipped UI locale with its own bundle, added after Spanish
    and French. A regression that wired only the first two would keep showing
    English here.
    """
    _set_locale(monkeypatch, "de")
    assert i18n.t("common.enabled") == "Aktiviert"
    assert i18n.t("game_over.result.white_wins") == "Weiß gewinnt"


def test_returns_dutch_when_locale_is_dutch(monkeypatch):
    """t() returns the Dutch string when the active locale is Dutch.

    Why: Dutch was the first locale added to the selector itself rather than
    just given a bundle -- the other four were already offered. A regression in
    that registration (a code missing from the supported set, or a bundle the
    loader cannot find) shows up here as English text.
    """
    _set_locale(monkeypatch, "nl")
    assert i18n.t("common.enabled") == "Ingeschakeld"
    assert i18n.t("game_over.result.white_wins") == "Wit wint"


def test_returns_polish_when_locale_is_polish(monkeypatch):
    """t() returns the Polish string when the active locale is Polish.

    Why: Polish is the second locale added to the selector as well as given a
    bundle, and the first with a language whose plural/case endings differ from
    every locale already shipped. A regression in the registration (a code
    missing from the supported set, or a bundle the loader cannot find) shows up
    here as English text.
    """
    _set_locale(monkeypatch, "pl")
    assert i18n.t("common.enabled") == "Włączone"
    assert i18n.t("game_over.result.white_wins") == "Białe wygrywają"


def test_returns_italian_when_locale_is_italian(monkeypatch):
    """t() returns the Italian string when the active locale is Italian.

    Why: Italian is the third original-Centaur language added to the selector
    as well as given a bundle. A regression in that registration (a code missing
    from the supported set, or a bundle the loader cannot find) shows up here as
    English text while every earlier locale still passes.
    """
    _set_locale(monkeypatch, "it")
    assert i18n.t("common.enabled") == "Attivo"
    assert i18n.t("game_over.result.white_wins") == "Vincono i bianchi"


def test_returns_russian_when_locale_is_russian(monkeypatch):
    """t() returns the Russian string when the active locale is Russian.

    Why: Russian was already offered in the selector (the coach could write it)
    but had no UI bundles. A regression that registered the code and never
    loaded the bundle shows English here while every locale that was added
    together with its files still passes.
    """
    _set_locale(monkeypatch, "ru")
    assert i18n.t("common.enabled") == "Включено"
    assert i18n.t("game_over.result.white_wins") == "Белые победили"


def test_returns_turkish_when_locale_is_turkish(monkeypatch):
    """t() returns the Turkish string when the active locale is Turkish.

    Why: Turkish is the last original-Centaur language added to the selector as
    well as given a bundle. A regression in that registration (a code missing
    from the supported set, or a bundle the loader cannot find) shows up here as
    English text while every earlier locale still passes.
    """
    _set_locale(monkeypatch, "tr")
    assert i18n.t("common.enabled") == "Açık"
    assert i18n.t("game_over.result.white_wins") == "Beyaz kazandı"


def test_interpolates_named_placeholders():
    """t() fills {name} placeholders from kwargs via str.format.

    Guards the on-screen keyboard's page indicator ("Page {current}/{max}"). A
    regression dropping interpolation would show the literal braces to the user.
    """
    assert i18n.t("keyboard.page", current=2, max=5) == "Page 2/5"


def test_falls_back_to_english_for_untranslated_key(monkeypatch):
    """A key absent from the Spanish bundle falls back to English, not blank.

    Guards graceful degradation for a partially translated locale. The test
    injects a Spanish bundle missing the key, so a regression that returned ""
    (or raised) instead of the English source would surface here.
    """
    _set_locale(monkeypatch, "es")
    # Force a Spanish bundle that lacks the key; English must fill the gap.
    i18n._bundles["es"] = {"common.enabled": "Activado"}
    i18n._bundles["en"] = {"common.enabled": "Enabled", "common.disabled": "Disabled"}
    assert i18n.t("common.disabled") == "Disabled"


def test_missing_key_returns_key_itself():
    """An unknown key returns the key string (visible, logged), never blank.

    Guards against a silent blank on a typo'd key: showing the key makes the
    mistake obvious in the UI and in logs. A regression returning None/"" would
    render nothing.
    """
    assert i18n.t("does.not.exist") == "does.not.exist"


def test_translate_uses_the_locale_it_is_given_not_the_cached_one():
    """translate(locale, key) answers in that locale whatever the active one is.

    Why: the web process renders pages for the board's language per request,
    and the cached active locale is never refreshed there after a language
    change. Failure: the German lookup returns English, the cached locale.
    """
    i18n.refresh_active_language()

    assert i18n.translate("de", "common.enabled") == "Aktiviert"
    assert i18n.translate("de", "common.page_of", current=2, total=5) == "Seite 2 von 5"
    assert i18n.t("common.enabled") == "Enabled"


SHIPPED_LOCALES = ["es", "fr", "de", "nl", "pl", "it", "ru", "tr"]
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")
_TAG = re.compile(r"</?[a-z]+>")


@pytest.mark.parametrize("locale", SHIPPED_LOCALES)
def test_translations_keep_every_placeholder_and_tag_of_the_english(locale):
    """Each translation has the English string's placeholders and markup tags.

    Why: the certificate pages pass commands and OS menu names in through
    placeholders and mark words with tags, so a translation that renamed
    ``{path}`` or dropped a ``<strong>`` would show braces, lose the menu
    name, or leave a tag unclosed. Failure: lists each key whose placeholders
    or tags differ from en.json.
    """
    en = i18n._load_bundle("en")
    other = i18n._load_bundle(locale)
    differing = sorted(
        key
        for key in set(en) & set(other)
        if sorted(_PLACEHOLDER.findall(en[key])) != sorted(_PLACEHOLDER.findall(other[key]))
        or sorted(_TAG.findall(en[key])) != sorted(_TAG.findall(other[key]))
    )
    assert differing == [], f"{locale}.json differs from en.json in: {differing}"


@pytest.mark.parametrize("locale", SHIPPED_LOCALES)
def test_translated_bundle_covers_every_english_key(locale):
    """Every key in en.json has a translation in each shipped locale bundle.

    Why: a non-English UI must not silently fall back to English for a migrated
    string. This pins the bundles together so adding an English key without its
    counterpart fails here (listing the missing keys) rather than shipping
    mixed-language screens. How a regression manifests: a key present in en.json
    is absent from the locale file.
    """
    en = i18n._load_bundle("en")
    other = i18n._load_bundle(locale)
    missing = sorted(set(en) - set(other))
    assert missing == [], f"{locale}.json missing translations for: {missing}"
