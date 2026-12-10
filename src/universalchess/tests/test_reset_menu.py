# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the shared settings-reset behavior.

The e-paper Reset Settings menu (after its data-driven ``system.reset.confirm``
confirmation) and the web Reset control (/api/system/reset -> board IPC) both run
reset_all_settings. These tests pin that one shared function so the two surfaces
reset identically: the three config sections are cleared and the in-memory
settings are reloaded. The confirmation gate itself now lives in the catalog/
engine and is covered by test_system_menu.
"""

import logging

import pytest

from universalchess.board.settings import SettingsWriteError
from universalchess.menus import reset_menu
from universalchess.menus.reset_menu import reset_all_settings

SECTIONS = ("game", "PlayerOne", "PlayerTwo")
FAILING_SECTION = "PlayerOne"


class _Board:
    """Board stub recording error beeps (the on-board failure feedback)."""

    SOUND_WRONG_MOVE = "wrong"

    def __init__(self):
        self.beeps = []

    def beep(self, sound, event_type=None):
        self.beeps.append((sound, event_type))


class _DefectError(Exception):
    """A defect in the reset path, not a settings file that could not be written."""


def _reset(board, events):
    return reset_all_settings(
        load_game_settings=lambda: events.append(("reload", None)),
        log=logging.getLogger(__name__),
        board=board,
        settings_section=SECTIONS[0],
        player1_section=SECTIONS[1],
        player2_section=SECTIONS[2],
    )


def _clear_recording(events, failing_section=None):
    def clear(section):
        events.append(("clear", section))
        if section == failing_section:
            raise SettingsWriteError(section, "Read-only file system")

    return clear


def test_reset_all_settings_clears_three_sections_then_reloads(monkeypatch):
    """reset_all_settings must clear game+player sections, then reload settings.

    Why this test exists: this is the single reset path shared by board and web;
    the exact sections cleared and the reload-after-clear order define what
    "reset" means. The reload must happen after the clears so the in-memory
    settings drop to defaults.

    How a regression manifests: a section is missed (stale settings survive the
    reset) or the reload runs before/without the clears (settings reload the old
    values), both of which change the recorded order below; or the reset is
    reported as failed, or beeps the error tone.
    """
    events = []
    monkeypatch.setattr(reset_menu, "clear_section", _clear_recording(events))
    board = _Board()

    assert _reset(board, events) is True

    assert events == [("clear", section) for section in SECTIONS] + [("reload", None)]
    assert board.beeps == []


def test_a_settings_write_that_fails_is_reported_and_beeps_the_error_tone(monkeypatch, caplog):
    """A section that could not be written makes the reset report failure.

    Why this test exists: a reset that changed nothing on disk was logged as
    done and the menu played its success beep after the reload brought the old
    values back. ``clear_section`` raises for a refused write; the reset still
    clears the other sections and reloads, so memory matches the file.

    How a regression manifests: the reset returns True or raises, no error
    beep, no warning, a later section skipped, or the reload not run (leaving
    memory out of step with the file).
    """
    events = []
    monkeypatch.setattr(reset_menu, "clear_section", _clear_recording(events, FAILING_SECTION))
    board = _Board()

    assert _reset(board, events) is False

    assert events == [("clear", section) for section in SECTIONS] + [("reload", None)]
    assert board.beeps == [("wrong", "error")]
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1


def test_a_defect_resetting_settings_raises(monkeypatch):
    """A defect in the reset raises to the caller's boundary instead of being swallowed.

    Why this test exists: every exception was caught and logged as one error
    line, so a defect read as a failed reset with no traceback. The menu action
    boundary logs it with its traceback.

    How a regression manifests: no exception.
    """

    def defect(_section):
        raise _DefectError("reset defect")

    monkeypatch.setattr(reset_menu, "clear_section", defect)

    with pytest.raises(_DefectError):
        _reset(_Board(), [])
