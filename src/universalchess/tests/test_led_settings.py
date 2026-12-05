"""Reading the LED brightness settings from centaur.ini.

The settings layer already resolves a missing file, a missing key, and a value
that is not a number to the caller's default, and restores a corrupt file from
the bundled defaults. The LED getters add only the clamp to 1-10; a failure
that still reaches them is not one they can answer for, so it raises.
"""

import configparser
from types import SimpleNamespace

import pytest

from universalchess.board.settings import Settings
from universalchess.utils.led import (
    LED_INTENSITY_DEFAULT,
    PEGASUS_OVERRIDE_BRIGHTNESS_DEFAULT,
    get_led_intensity_from_settings,
    get_pegasus_override_brightness,
)

# configparser's interpolation reads "%" as the start of a reference.
UNINTERPOLATABLE = "5%"


@pytest.fixture
def write_game_settings(tmp_path, monkeypatch):
    """Point Settings at a temporary live config and return a writer for its [game] section."""
    live = tmp_path / "centaur.ini"
    monkeypatch.setattr(Settings, "configfile", str(live))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))

    def write(**values: str) -> None:
        lines = "".join(f"{key} = {value}\n" for key, value in values.items())
        live.write_text(f"[game]\n{lines}", encoding="utf-8")

    return write


INTENSITY_CASES = [
    SimpleNamespace(written={"led_brightness": "7"}, expected=7),
    SimpleNamespace(written={"led_brightness": "15"}, expected=10),
    SimpleNamespace(written={"led_brightness": "0"}, expected=1),
    SimpleNamespace(written={"led_brightness": "bright"}, expected=LED_INTENSITY_DEFAULT),
    SimpleNamespace(written={}, expected=LED_INTENSITY_DEFAULT),
]


@pytest.mark.parametrize(
    "case", INTENSITY_CASES, ids=["in-range", "above", "below", "not-a-number", "absent"]
)
def test_the_led_brightness_is_read_and_clamped(write_game_settings, case):
    """The stored brightness is clamped to 1-10, and a missing or unparseable one is the default.

    Why: the getter caught every exception to supply the default; these are the
    cases that catch appeared to cover, all answered by the settings layer. How
    the regression manifests: a level outside 1-10 reaches the board, or a
    missing or unparseable value raises.
    """
    write_game_settings(**case.written)

    assert get_led_intensity_from_settings() == case.expected


OVERRIDE_CASES = [
    SimpleNamespace(written={"pegasus_override_brightness": "false"}, expected=False),
    SimpleNamespace(written={"pegasus_override_brightness": "true"}, expected=True),
    SimpleNamespace(written={}, expected=PEGASUS_OVERRIDE_BRIGHTNESS_DEFAULT),
]


@pytest.mark.parametrize("case", OVERRIDE_CASES, ids=["off", "on", "absent"])
def test_the_pegasus_override_is_read(write_game_settings, case):
    """The stored Pegasus override is honoured, and a missing one is the default.

    Why: as for the brightness, the getter's catch-all appeared to cover the
    absent case. How the regression manifests: the stored choice is ignored,
    or an absent key raises.
    """
    write_game_settings(**case.written)

    assert get_pegasus_override_brightness() is case.expected


READS = [
    SimpleNamespace(key="led_brightness", read=get_led_intensity_from_settings),
    SimpleNamespace(key="pegasus_override_brightness", read=get_pegasus_override_brightness),
]


@pytest.mark.parametrize("case", READS, ids=["brightness", "override"])
def test_a_setting_the_config_cannot_read_raises(write_game_settings, case):
    """A value the config layer cannot read raises instead of becoming the default.

    Why: the getter caught every exception and returned the default, so a
    broken read was indistinguishable from the user's choice, with nothing
    logged. Every other setting raises on the same value. How the regression
    manifests: the default is returned and no error escapes.
    """
    write_game_settings(**{case.key: UNINTERPOLATABLE})

    with pytest.raises(configparser.InterpolationSyntaxError):
        case.read()
