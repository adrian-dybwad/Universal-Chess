"""The main menu opens on the row last chosen there, in this run and after a restart.

Why these tests exist
---------------------
The root menu saved its selected index with an empty path, and loading the menu
position trims the indices to the path's length, so the index was dropped on
every load; within a run the main menu read an index nothing had stored. The
main menu therefore always opened on PLAY: backing out of Settings, Positions
or Lichess left the cursor on a different row from the one just used.

The choice is kept by key because the Lichess and Original Centaur rows come
and go. centaur.ini is backed by a dict and the menu display is scripted, so
``_show_main_menu`` runs as the main loop calls it.
"""

import pytest

from universalchess.app import board_app
from universalchess.board import settings as settings_mod
from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.utils.holders import Lazy
from universalchess.utils.settings_persistence import MenuContext

ROWS = ("Universal", "Lichess", "Positions", "Settings")
ROWS_WITHOUT_LICHESS = ("Universal", "Positions", "Settings")
FIRST_ROW = 0


def _entries(keys):
    return [IconMenuEntry(key=key, label=key, icon_name="") for key in keys]


class _ScriptedMenu:
    """Stands in for board_app._show_menu: answers in order, records each initial index."""

    def __init__(self, answers):
        self._answers = list(answers)
        self.initial_indices = []

    def __call__(self, _entries, initial_index=0):
        self.initial_indices.append(initial_index)
        return self._answers.pop(0)


@pytest.fixture(autouse=True)
def ini_store(monkeypatch):
    """Back centaur.ini with a dict, so the menu position is saved and reloaded for real."""
    store = {}
    monkeypatch.setattr(
        settings_mod.Settings,
        "read",
        staticmethod(lambda section, key, default="": store.get((section, key), default)),
    )
    monkeypatch.setattr(
        settings_mod.Settings,
        "write_values",
        staticmethod(
            lambda section, values: store.update(
                {(section, key): str(value) for key, value in values.items()}
            )
        ),
    )
    return store


@pytest.fixture
def show_main_menu(monkeypatch):
    """Return a function that shows the main menu with ``rows``, answering with ``answers``."""

    def show(answers, rows=ROWS):
        menu = _ScriptedMenu(answers)
        monkeypatch.setattr(board_app, "_show_menu", menu)
        monkeypatch.setattr(board_app, "_build_main_menu_entries", lambda: _entries(rows))
        results = [board_app._show_main_menu() for _ in answers]
        return results, menu.initial_indices

    return show


def _restart(monkeypatch):
    """Drop the loaded menu position, as a new process would, so it is read from centaur.ini."""
    monkeypatch.setattr(
        board_app,
        "_menu_context",
        Lazy(lambda: MenuContext.load(section=board_app.MENU_STATE_SECTION)),
    )


@pytest.fixture(autouse=True)
def fresh_menu_position(monkeypatch):
    _restart(monkeypatch)


@pytest.mark.parametrize("chosen", ["Lichess", "Positions", "Settings"])
def test_the_main_menu_reopens_on_the_row_just_used(show_main_menu, chosen):
    """Coming back to the main menu puts the cursor on the row the user chose.

    How the regression manifests: the second showing opens on the first row
    (index 0) instead of the chosen one.
    """
    results, initial_indices = show_main_menu([chosen, "Universal"])

    assert results == [chosen, "Universal"]
    assert initial_indices == [FIRST_ROW, ROWS.index(chosen)]


def test_the_main_menu_opens_on_the_last_chosen_row_after_a_restart(monkeypatch, show_main_menu):
    """The choice is saved, so the next launch opens the main menu on it.

    How the regression manifests: after the restart the menu opens on the
    first row, because the choice was not saved or was dropped on load.
    """
    show_main_menu(["Positions"])
    _restart(monkeypatch)

    _results, initial_indices = show_main_menu(["Universal"])

    assert initial_indices == [ROWS.index("Positions")]


def test_a_chosen_row_that_is_no_longer_shown_opens_the_menu_on_the_first_row(
    monkeypatch, show_main_menu
):
    """A row that is now hidden does not move the cursor to whichever row took its place.

    Why: with an index, removing Lichess (the account was deleted) would open
    the menu on Positions, a row the user never chose. How the regression
    manifests: the menu opens on any row but the first.
    """
    show_main_menu(["Lichess"])
    _restart(monkeypatch)

    _results, initial_indices = show_main_menu(["Universal"], rows=ROWS_WITHOUT_LICHESS)

    assert initial_indices == [FIRST_ROW]


@pytest.mark.parametrize("not_a_row", ["BACK", "SHUTDOWN", "PIECE_MOVED", "CLIENT_CONNECTED"])
def test_a_result_that_is_not_a_row_keeps_the_last_choice(show_main_menu, not_a_row):
    """BACK, shutting down, a lifted piece or a connecting app does not move the cursor.

    How the regression manifests: the next showing opens on the first row,
    because the non-row result replaced the saved choice.
    """
    _results, initial_indices = show_main_menu(["Settings", not_a_row, "Universal"])

    assert initial_indices == [FIRST_ROW, ROWS.index("Settings"), ROWS.index("Settings")]
