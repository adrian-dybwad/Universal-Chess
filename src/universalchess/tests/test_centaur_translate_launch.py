# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The environment translate mode starts the original Centaur binary with.

The display shim's constructor calls ``unsetenv("LD_PRELOAD")`` so Centaur's
64-bit children do not try to preload the 32-bit shim. That clears the whole
variable, which removes only the shim because the launcher sets
``LD_PRELOAD`` to the shim's path alone, replacing whatever the service
inherited. These tests pin that half of the contract.
"""

from universalchess.app import board_app
from universalchess.paths import CENTAUR_DISPLAY_SHIM
from universalchess.tests.centaur_translate_fixture import fake_translate_handoff

INHERITED_PRELOAD = "/usr/lib/libinherited.so"
SOFTWARE_PATH = "/nonexistent/centaur/centaur"


def _launched_env(monkeypatch):
    """Run the translate launch and return the environment Centaur was given."""
    _, _, handoff_kwargs = fake_translate_handoff(monkeypatch)
    started = []
    monkeypatch.setattr(
        board_app, "_run_centaur_binary", lambda _cmd, *, env=None, **_kwargs: started.append(env)
    )
    monkeypatch.setattr(board_app.os, "chmod", lambda *_args: None)

    board_app._run_centaur_translate()
    handoff_kwargs["launch_fn"](SOFTWARE_PATH)

    assert len(started) == 1
    return started[0]


def test_centaur_preloads_only_the_display_shim(monkeypatch):
    """``LD_PRELOAD`` holds the shim's path and nothing the service inherited.

    Why this test exists: the shim clears ``LD_PRELOAD`` outright once it is
    mapped. If the launcher appended the shim to an inherited value, that
    clearing would also strip the inherited libraries from every child
    Centaur starts, and an inherited library would load into the armhf
    Centaur as well.

    How a regression manifests: the inherited path appears in the value, or
    the value is not exactly the shim path.
    """
    monkeypatch.setenv("LD_PRELOAD", INHERITED_PRELOAD)

    env = _launched_env(monkeypatch)

    assert env["LD_PRELOAD"] == CENTAUR_DISPLAY_SHIM


def test_centaur_preloads_the_shim_when_nothing_was_inherited(monkeypatch):
    """With no inherited ``LD_PRELOAD``, the shim is still preloaded.

    Why this test exists: the empty case is the normal service environment;
    the shim must be set there too, or Centaur drives no virtual panel.

    How a regression manifests: ``LD_PRELOAD`` is missing or empty.
    """
    monkeypatch.delenv("LD_PRELOAD", raising=False)

    env = _launched_env(monkeypatch)

    assert env["LD_PRELOAD"] == CENTAUR_DISPLAY_SHIM
