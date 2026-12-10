# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the player-config signature that gates rebuilding a running game.

Background / why these tests exist
----------------------------------
A board-reset new game (pieces returned to the start position) and a menu PLAY
that resumes a suspended game both reuse the player objects built when the game
started. Those objects capture the engine/type/elo at build time, so when a
player-defining setting is changed elsewhere (notably the engine, changed from
the web Settings page) the running game keeps using the OLD engine even though
the persisted settings and the in-memory ``AllSettings`` were refreshed.

The fix records the running game's player configuration as a signature
(``AllSettings.player_config_signature``) at game start and compares it against
the current settings when a new game is initiated; a difference forces a full
rebuild instead of reusing the stale players. These tests pin that signature:
the regression was that changing the engine produced NO observable difference,
so the new game silently reused the old engine.

The signature lives on ``AllSettings`` (pure settings logic) precisely so it is
testable without importing ``universalchess.main``, which performs heavy
hardware/display initialization at import time.
"""

import pytest

from universalchess.players.settings import AllSettings, GameSettings, PlayerSettings


def _make_settings(p1_overrides=None, p2_overrides=None) -> AllSettings:
    """Build an AllSettings with explicit player fields for signature checks."""
    p1 = dict(
        type="human",
        color="white",
        name="",
        engine="stockfish",
        elo="Default",
        hand_brain_mode="normal",
    )
    p2 = dict(
        type="engine",
        color="black",
        name="",
        engine="stockfish",
        elo="Default",
        hand_brain_mode="normal",
    )
    p1.update(p1_overrides or {})
    p2.update(p2_overrides or {})
    return AllSettings(
        player1=PlayerSettings(section="PlayerOne", **p1),
        player2=PlayerSettings(section="PlayerTwo", **p2),
        game=GameSettings(section="Game"),
    )


def test_signature_changes_when_player2_engine_changes():
    """Changing a player's engine must change the signature.

    This is the reported regression: switching Player 2 from stockfish to ct800
    produced no detectable difference, so the new game reused the old engine. If
    the engine field were dropped from the signature these would compare equal
    and the assertion fails.
    """
    stockfish = _make_settings(p2_overrides={"engine": "stockfish"})
    ct800 = _make_settings(p2_overrides={"engine": "ct800"})
    assert stockfish.player_config_signature() != ct800.player_config_signature()


def test_signature_ignores_name():
    """A name-only change must NOT change the signature.

    Names are cosmetic; rebuilding/abandoning a game because a player was renamed
    would be surprising. If name leaked into the signature, a rename would force a
    needless rebuild and this equality assertion fails.
    """
    a = _make_settings(p2_overrides={"engine": "ct800", "name": "Alice"})
    b = _make_settings(p2_overrides={"engine": "ct800", "name": "Bob"})
    assert a.player_config_signature() == b.player_config_signature()


# Each game-defining field, for both players, must affect the signature. Drift
# (forgetting to include a field) would let that field change silently reuse the
# old players, the exact failure mode the fix prevents.
_PLAYER_DEFINING_CHANGES = [
    ("p1", {"type": "engine"}),
    ("p1", {"color": "black"}),
    ("p1", {"engine": "ct800"}),
    ("p1", {"elo": "1500"}),
    ("p1", {"hand_brain_mode": "reverse"}),
    ("p1", {"think_time": 10}),
    ("p2", {"type": "human"}),
    ("p2", {"color": "white"}),
    ("p2", {"engine": "ct800"}),
    ("p2", {"elo": "1500"}),
    ("p2", {"hand_brain_mode": "reverse"}),
    ("p2", {"think_time": 10}),
]


@pytest.mark.parametrize("which,override", _PLAYER_DEFINING_CHANGES)
def test_signature_changes_for_each_player_defining_field(which, override):
    """Every game-defining field, for either player, changes the signature."""
    base = _make_settings()
    changed = (
        _make_settings(p1_overrides=override)
        if which == "p1"
        else _make_settings(p2_overrides=override)
    )
    assert base.player_config_signature() != changed.player_config_signature()


def test_identical_settings_have_equal_signatures():
    """Unchanged settings compare equal so a new game reuses players.

    Guards the efficient path: a board-reset new game with no settings change
    must not be seen as "changed" (which would force a needless teardown).
    """
    a = _make_settings(p2_overrides={"engine": "ct800", "elo": "1500"})
    b = _make_settings(p2_overrides={"engine": "ct800", "elo": "1500"})
    assert a.player_config_signature() == b.player_config_signature()


def test_think_time_round_trips_through_to_dict_and_load(monkeypatch):
    """PlayerSettings.think_time must survive to_dict() and load().

    Why this test exists: the web/board read the per-move think time via to_dict()
    and persist it via load(); a missing field or a to_dict()/load() gap would make
    the setting inert (the engine always uses the 5s default). load_int coerces the
    stored string, so the loaded value must come back as an int.

    How the regression manifests: to_dict() lacks 'think_time' (KeyError), load()
    ignores the stored value (falls back to 5), or the field is dropped entirely
    (TypeError on construction).
    """
    import universalchess.players.settings as settings_mod

    assert PlayerSettings(section="PlayerTwo", think_time=12).to_dict()["think_time"] == 12
    assert PlayerSettings(section="PlayerTwo").to_dict()["think_time"] == 5

    def fake_load_section(_section, defaults):
        data = dict(defaults)
        data["think_time"] = 20
        return data

    monkeypatch.setattr(settings_mod, "load_section", fake_load_section)
    loaded = PlayerSettings.load("PlayerTwo", {})
    assert loaded.think_time == 20
    assert loaded.to_dict()["think_time"] == 20


def test_set_think_time_coerces_string_to_int(monkeypatch):
    """PlayerSettings.set('think_time', '5') stores an int, not a string.

    Why this test exists: the board menu drives think_time through the shared
    catalog's ``think_time`` select, whose option values are strings ("5"). The
    field is declared ``int`` and read back as ``int`` by load(); if set() stored
    the raw string, the in-memory value would disagree with its declared type and
    with the reloaded value, and player_config_signature would differ purely by
    type ("5" vs 5) after a board edit -- forcing a spurious game rebuild.

    How the regression manifests: without the coercion, ``think_time`` is the
    string "5" (assertion on ``is int``/equality-to-int fails), so the signature
    tuple carries a string where load() would later place an int.
    """
    import universalchess.players.settings as settings_mod

    # Boundary mock: avoid touching the on-disk config during set().
    monkeypatch.setattr(settings_mod, "save_setting", lambda *_a, **_k: True)

    ps = PlayerSettings(section="PlayerTwo")
    ps.set("think_time", "5")
    assert ps.think_time == 5
    assert isinstance(ps.think_time, int)

    # An int passes through unchanged (web sends an int on this same path).
    ps.set("think_time", 10)
    assert ps.think_time == 10
    assert isinstance(ps.think_time, int)


def test_signature_models_the_changed_detection():
    """A captured start signature differs from settings after an engine swap.

    Mirrors _player_config_changed_since_game_start at the pure level: the game
    started on stockfish (captured signature), settings were later reloaded to
    ct800, and the comparison must report a difference so the next new game
    rebuilds with ct800 instead of silently reusing stockfish.
    """
    started_on = _make_settings(p2_overrides={"engine": "stockfish"})
    captured = started_on.player_config_signature()
    reloaded = _make_settings(p2_overrides={"engine": "ct800"})
    assert reloaded.player_config_signature() != captured
