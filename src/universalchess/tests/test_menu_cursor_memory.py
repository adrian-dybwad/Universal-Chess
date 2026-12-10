# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Every navigation menu reopens on the row its cursor was on, in this run and after a restart.

Why these tests exist
---------------------
The row a menu opened on was kept with the menu path, so backing out of a menu
dropped it: Settings, Lichess, Display and every other menu below the main one
opened on their first row again. Only the main menu kept its choice, in a field
of its own, and Positions kept its category in module variables that a restart
lost. A keyed memory then fixed backing out, but it was written only on a
selection while the path's index stack tracked the moving cursor in the engine
containers alone. PLAY selects nothing, so PLAY into the game and back reopened
the main menu, Settings and the rest on the row selected before the cursor
moved. One memory now keeps the cursor row of every menu, by the row's key,
written on every move, and saved beside the menu path in centaur.ini.

Confirmations, pickers and the screens for one engine, device or player are
left out on purpose: a confirmation must open on Cancel, a picker opens on the
current value, and an item screen's rows belong to that item.

centaur.ini is backed by a dict, so the memory is saved and reloaded for real,
and each menu is answered from a script while the real ``run_menu_loop`` runs.
"""

import logging
from dataclasses import dataclass
from typing import Any

import pytest

from universalchess.app import board_app
from universalchess.board import settings as settings_mod
from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.managers.menu import MenuManager, MenuSelection
from universalchess.menus.accounts_menu import AccountView, account_row_key, handle_accounts_menu
from universalchess.menus.board_context import BoardMenuContext, run_engine_menu
from universalchess.menus.catalog.loader import get_catalog
from universalchess.menus.engine import applies_to_platform
from universalchess.menus.engine_manager_menu import (
    handle_engine_defaults_menu,
    handle_engine_manager_menu,
    handle_syzygy_menu,
)
from universalchess.menus.positions_menu import handle_positions_menu
from universalchess.players.lichess.lobby import handle_lichess_menu
from universalchess.services.engine_catalog_view import EngineRow
from universalchess.utils.holders import Lazy
from universalchess.utils.settings_persistence import MenuContext

SECTION = "MenuMemoryTest"
ROWS_KEY = "rows"
FIRST_ROW = 0
log = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def ini_store(monkeypatch):
    """Back centaur.ini with a dict, so the memory is saved and reloaded for real."""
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


def _load():
    """The menu memory as a new process reads it from centaur.ini."""
    return MenuContext.load(section=SECTION)


@dataclass(frozen=True)
class _Move:
    """A scripted answer that moves the cursor onto ``key`` without choosing it."""

    key: str


def _answer(answers, keys, on_index_change):
    """Pop the next answer, first replaying any cursor moves through ``on_index_change``.

    A menu that does not pass ``on_index_change`` loses the moves, as the real
    widget's moves would be lost.
    """
    answer = answers.pop(0)
    while isinstance(answer, _Move):
        if on_index_change is not None:
            on_index_change(keys.index(answer.key))
        answer = answers.pop(0)
    return answer


class _ScriptedMenuManager(MenuManager):
    """Answers each menu shown from a script; the inherited run_menu_loop drives it.

    ``shown`` records each menu as ``(row keys, initial index)``, so a test reads
    which row a menu opened on.
    """

    def __init__(self, answers):  # no display, so MenuManager's setup is skipped
        self._answers = list(answers)
        self.shown = []

    def show_menu(self, entries, initial_index=0, on_index_change=None):
        keys = [entry.key for entry in entries]
        self.shown.append((keys, initial_index))
        return MenuSelection.from_key(_answer(self._answers, keys, on_index_change))

    def show_help(self, *_args):
        """The help card is not a menu; nothing to answer."""

    @property
    def unanswered(self):
        return list(self._answers)


def _opened_on(menu_manager, showing):
    """The key of the row the ``showing``-th menu opened on."""
    keys, initial_index = menu_manager.shown[showing]
    return keys[initial_index]


# --------------------------------------------------------------------------
# The menus that run through the shared engine or their own loop
# --------------------------------------------------------------------------


class _FakeCatalog:
    """Catalog double over a synthetic node map, with the lookups run_engine_menu makes."""

    def __init__(self, nodes, containers):
        self._nodes = nodes
        self._containers = containers

    def children(self, container_id):
        return [self._nodes[node_id] for node_id in self._containers[container_id]]

    def has_node(self, node_id):
        return node_id in self._nodes

    def get_node(self, node_id):
        return self._nodes[node_id]


def _toggle(node_id, key):
    return {
        "id": node_id,
        "key": node_id,
        "type": "toggle",
        "label": node_id,
        "icon": {"true": "timer_checked", "false": "timer"},
        "bind": {"store": "s", "key": key},
    }


ENGINE_ROWS = ("c.a", "c.b", "c.c")
CATALOG = _FakeCatalog(
    {
        "c": {"id": "c", "type": "menu"},
        "c.a": _toggle("c.a", "a"),
        "c.b": _toggle("c.b", "b"),
        "c.c": _toggle("c.c", "c"),
        "confirm": {"id": "confirm", "type": "menu", "restorable": False},
    },
    {"c": list(ENGINE_ROWS), "confirm": ["c.a", "c.b"]},
)


def _store_context():
    values = {"a": False, "b": False, "c": False}
    ctx = BoardMenuContext(option_set_fn=lambda _name: [])
    ctx.register_store("s", values.__getitem__, lambda k, v: values.__setitem__(k, bool(v)))
    return ctx


def _open_engine_menu(menu_manager, memory, container="c", **kwargs):
    return run_engine_menu(
        container, _store_context(), menu_manager, catalog=CATALOG, nav_context=memory, **kwargs
    )


class _Connection:
    client = None

    def close(self):
        """Nothing to close; the lobby closes its connection on the way out."""


def _open_lichess(menu_manager, memory):
    settings = {"rated": False, "clock": "", "color": ""}
    return handle_lichess_menu(
        get_lichess_connection_fn=lambda: (_Connection(), "player", None),
        menu_manager=menu_manager,
        start_lichess_game_fn=lambda _config: False,
        handle_accounts_menu_fn=lambda: None,
        log=log,
        rated_fn=lambda: settings["rated"],
        set_rated_fn=lambda rated: settings.update(rated=rated),
        clock_fn=lambda: settings["clock"],
        set_clock_fn=lambda clock: settings.update(clock=clock),
        color_fn=lambda: settings["color"],
        set_color_fn=lambda color: settings.update(color=color),
        cursor_memory=memory,
    )


def _engine_row(name):
    return EngineRow(
        name=name,
        display_name=name.title(),
        summary="",
        description="",
        tier="top",
        elo=3000,
        installed=True,
        needs_repair=False,
        supported=True,
        unsupported_reason=None,
        is_system_package=False,
        can_uninstall=True,
        estimated_install_minutes=1,
        resume_point=None,
        last_failure=None,
        is_custom=False,
    )


def _open_engine_list(menu_manager, memory):
    return handle_engine_manager_menu(
        menu_manager,
        log,
        handle_detail_menu=lambda _engine: None,
        read_rows=lambda: [_engine_row("alpha"), _engine_row("beta")],
        cursor_memory=memory,
    )


def _open_engine_defaults(menu_manager, memory):
    return handle_engine_defaults_menu(
        menu_manager,
        read_status=lambda: {"hash": 64, "hash_max_mb": 256, "threads": 1, "move_overhead": 10},
        set_values=lambda _values: None,
        cursor_memory=memory,
    )


def _open_tablebases(menu_manager, memory):
    return handle_syzygy_menu(
        menu_manager,
        log,
        read_status=lambda: {
            "enabled": False,
            "downloading": False,
            "ready": False,
            "present": 0,
            "constrained": False,
        },
        set_enabled=lambda _enabled: None,
        start_download=lambda: (True, ""),
        cancel_download=lambda: None,
        delete_tables=lambda: 0,
        cursor_memory=memory,
    )


ACCOUNTS = [
    AccountView(type_id="lichess", account_id="first", identity="first", type_label="Lichess"),
    AccountView(type_id="lichess", account_id="second", identity="second", type_label="Lichess"),
]
SECOND_ACCOUNT = account_row_key("lichess", "second")


def _open_accounts(menu_manager, memory, accounts=ACCOUNTS):
    return handle_accounts_menu(
        menu_manager,
        list_accounts=lambda: list(accounts),
        account_type_choices=list,
        add_account_fn=lambda _type_id: None,
        delete_account_fn=lambda _type_id, _account_id: None,
        cursor_memory=memory,
    )


POSITIONS = {
    "Openings": {"Italian": ("fen-italian", None), "Sicilian": ("fen-sicilian", None)},
    "Endgames": {"Lucena": ("fen-lucena", None), "Philidor": ("fen-philidor", None)},
}


class _Board:
    SOUND_WRONG_MOVE = "wrong"

    def beep(self, *_args, **_kwargs):
        """No speaker in a test."""


def _open_positions(menu_manager, memory):
    return handle_positions_menu(
        load_positions_config=lambda: POSITIONS,
        start_from_position=lambda _fen, _name, _hint: True,
        show_menu=lambda entries, initial_index=0, on_index_change=None: (
            menu_manager.show_menu(entries, initial_index, on_index_change).key
        ),
        board=_Board(),
        log=log,
        last_position_category_ref=[None],
        cursor_memory=memory,
    )


@dataclass(frozen=True)
class _MenuCase:
    """A menu, the visit that chooses a row in it, and the visit that reopens it.

    ``showing`` is which menu of the second visit is the one under test: 0 for
    a menu opened directly, 1 for one opened from a row of the first.
    """

    name: str
    open_menu: Any
    first_visit: tuple[str, ...]
    chosen: str
    second_visit: tuple[str, ...]
    showing: int = 0


MENU_CASES = [
    _MenuCase("engine-menu", _open_engine_menu, ("c.b", "BACK"), "c.b", ("BACK",)),
    _MenuCase("lichess", _open_lichess, ("NewGame", "BACK", "BACK"), "NewGame", ("BACK",)),
    # Color opens the color picker (answered BACK) and returns to the seek list.
    _MenuCase(
        "lichess-new-game",
        _open_lichess,
        ("NewGame", "Color", "BACK", "BACK", "BACK"),
        "Color",
        ("NewGame", "BACK", "BACK"),
        showing=1,
    ),
    _MenuCase("engines", _open_engine_list, ("beta", "BACK"), "beta", ("BACK",)),
    _MenuCase("engine-defaults", _open_engine_defaults, ("threads", "BACK"), "threads", ("BACK",)),
    _MenuCase("tablebases", _open_tablebases, ("download", "BACK"), "download", ("BACK",)),
    # The account's own screen is answered BACK before the list backs out.
    _MenuCase(
        "accounts", _open_accounts, (SECOND_ACCOUNT, "BACK", "BACK"), SECOND_ACCOUNT, ("BACK",)
    ),
    _MenuCase(
        "positions-categories",
        _open_positions,
        ("Endgames", "BACK", "BACK"),
        "Endgames",
        ("BACK",),
    ),
    # Choosing a position starts it, which ends the menu.
    _MenuCase(
        "positions-in-a-category",
        _open_positions,
        ("Endgames", "Philidor"),
        "Philidor",
        ("Endgames", "BACK", "BACK"),
        showing=1,
    ),
]


@pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "after-restart"])
@pytest.mark.parametrize("case", MENU_CASES, ids=lambda case: case.name)
def test_a_menu_reopens_on_the_row_last_chosen_in_it(case, restarted):
    """Leaving a menu and coming back puts the cursor on the row chosen there.

    The first visit asserts the menu did not already open on that row, so the
    second visit's position can only come from the memory. How the regression
    manifests: the second visit opens on the menu's own starting row (the first
    selectable row, or the row after a heading) instead of the chosen one, and
    after a restart also when the choice was not saved or was dropped on load.
    """
    memory = _load()
    first = _ScriptedMenuManager(case.first_visit)
    case.open_menu(first, memory)
    assert first.unanswered == []
    assert _opened_on(first, case.showing) != case.chosen

    if restarted:
        memory = _load()
    second = _ScriptedMenuManager(case.second_visit)
    case.open_menu(second, memory)

    assert second.unanswered == []
    assert _opened_on(second, case.showing) == case.chosen


@pytest.mark.parametrize("not_a_row", ["SHUTDOWN", "PIECE_MOVED", "CLIENT_CONNECTED"])
def test_a_result_that_is_not_a_row_keeps_the_cursor_row(not_a_row):
    """Shutting down, a lifted piece or a connecting app does not replace the cursor row.

    How the regression manifests: the third visit opens on the first row,
    because the non-row result was remembered as the menu's row.
    """
    memory = _load()
    _open_accounts(_ScriptedMenuManager([SECOND_ACCOUNT, "BACK", "BACK"]), memory)
    _open_accounts(_ScriptedMenuManager([not_a_row]), memory)

    third = _ScriptedMenuManager(["BACK"])
    _open_accounts(third, memory)

    assert _opened_on(third, 0) == SECOND_ACCOUNT


def test_a_chosen_row_no_longer_shown_opens_the_menu_on_its_own_starting_row():
    """A remembered row that is gone falls back to where the menu opens by default.

    Why: Bluetooth opens on Devices through ``initial_key`` because a varying
    number of status rows come first. A remembered row that disappeared must
    not move the cursor to whichever row took its index, nor to the top.
    How the regression manifests: the menu opens on c.a (the top) or on the row
    now at the old index instead of c.c, its own starting row.
    """
    memory = _load()
    memory.remember_row("c", "c.gone")

    menu = _ScriptedMenuManager(["BACK"])
    _open_engine_menu(menu, memory, initial_key="c.c")

    assert _opened_on(menu, 0) == "c.c"


PLAY_CASES = [
    _MenuCase("engine-menu", _open_engine_menu, (_Move("c.c"), "PLAY"), "c.c", ("BACK",)),
    _MenuCase("lichess", _open_lichess, (_Move("Challenges"), "PLAY"), "Challenges", ("BACK",)),
    _MenuCase(
        "lichess-new-game",
        _open_lichess,
        ("NewGame", _Move("Clock"), "PLAY"),
        "Clock",
        ("NewGame", "BACK", "BACK"),
        showing=1,
    ),
    _MenuCase("engines", _open_engine_list, (_Move("beta"), "PLAY"), "beta", ("BACK",)),
    _MenuCase(
        "engine-defaults", _open_engine_defaults, (_Move("overhead"), "PLAY"), "overhead", ("BACK",)
    ),
    _MenuCase("tablebases", _open_tablebases, (_Move("download"), "PLAY"), "download", ("BACK",)),
    _MenuCase(
        "accounts", _open_accounts, (_Move(SECOND_ACCOUNT), "PLAY"), SECOND_ACCOUNT, ("BACK",)
    ),
    _MenuCase(
        "positions-categories", _open_positions, (_Move("Endgames"), "PLAY"), "Endgames", ("BACK",)
    ),
    _MenuCase(
        "positions-in-a-category",
        _open_positions,
        ("Endgames", _Move("Philidor"), "PLAY"),
        "Philidor",
        ("Endgames", "BACK", "BACK"),
        showing=1,
    ),
]


@pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "after-restart"])
@pytest.mark.parametrize("case", PLAY_CASES, ids=lambda case: case.name)
def test_a_menu_left_with_play_reopens_on_the_row_the_cursor_was_on(case, restarted):
    """PLAY from a menu and PLAY back from the game puts the cursor where it was.

    Why: PLAY is not a selection, so a memory written only on a selection kept
    the row chosen before the cursor moved, and only the engine containers
    tracked the moving cursor. ``chosen`` is the row the cursor was moved to,
    never selected; the menu path is cleared between the visits, as entering
    the game does. How the regression manifests: the second visit opens on the
    menu's own starting row, or on a row selected earlier, instead of the row
    the cursor was moved to.
    """
    memory = _load()
    first = _ScriptedMenuManager(case.first_visit)
    left_with = case.open_menu(first, memory)
    assert first.unanswered == []
    assert _opened_on(first, case.showing) != case.chosen
    assert getattr(left_with, "key", left_with) == "PLAY"
    memory.clear()

    if restarted:
        memory = _load()
    second = _ScriptedMenuManager(case.second_visit)
    case.open_menu(second, memory)

    assert second.unanswered == []
    assert _opened_on(second, case.showing) == case.chosen


def test_the_row_the_cursor_moved_to_wins_over_the_row_chosen_before_it():
    """A cursor moved off the chosen row is remembered where it stopped.

    Why: choosing a row and then moving away is the normal path to PLAY from a
    submenu the user has just come back out of. How the regression manifests:
    the menu reopens on c.b, the row chosen, instead of c.c, where the cursor
    stopped.
    """
    memory = _load()
    _open_engine_menu(_ScriptedMenuManager(["c.b", _Move("c.c"), "PLAY"]), memory)
    memory.clear()

    menu = _ScriptedMenuManager(["BACK"])
    _open_engine_menu(menu, memory)

    assert _opened_on(menu, 0) == "c.c"


@pytest.mark.parametrize("leaving", ["SHUTDOWN", "PIECE_MOVED", "CLIENT_CONNECTED"])
def test_a_menu_left_any_other_way_reopens_on_the_row_the_cursor_was_on(leaving):
    """Shutting down, a lifted piece or a connecting app keeps the moved cursor too.

    Why: a long press of PLAY shuts the board down from the menu on screen, and
    the next launch must open where the cursor stood. How the regression
    manifests: after the restart the list opens on the first account.
    """
    memory = _load()
    _open_accounts(_ScriptedMenuManager([_Move(SECOND_ACCOUNT), leaving]), memory)

    menu = _ScriptedMenuManager(["BACK"])
    _open_accounts(menu, _load())

    assert _opened_on(menu, 0) == SECOND_ACCOUNT


def test_a_confirmation_opens_on_its_default_row_every_time():
    """A non-restorable screen such as a confirmation does not remember a choice.

    Why: a confirmation opens on Cancel so a stray press changes nothing;
    remembering a confirmed row would make the next press confirm. How the
    regression manifests: the second showing opens on c.b instead of the first
    row.
    """
    memory = _load()
    _open_engine_menu(_ScriptedMenuManager(["c.b", "BACK"]), memory, container="confirm")

    menu = _ScriptedMenuManager(["BACK"])
    _open_engine_menu(menu, memory, container="confirm")

    assert _opened_on(menu, 0) == "c.a"


# --------------------------------------------------------------------------
# The memory itself
# --------------------------------------------------------------------------


def test_each_menu_keeps_its_own_row_across_a_restart():
    """Cursor rows are kept per menu, saved, and read back by a new process.

    How the regression manifests: one menu's row is returned for another
    (a single shared slot, or one slot per path depth), or a row is missing
    after the reload.
    """
    memory = _load()
    memory.remember_row("settings.display", "brightness")
    memory.remember_row("settings.sound", "volume")

    reloaded = _load()

    assert reloaded.remembered_row("settings.display") == "brightness"
    assert reloaded.remembered_row("settings.sound") == "volume"
    assert reloaded.remembered_row("settings.game") is None


def test_starting_a_game_keeps_the_rows_and_saving_one_keeps_the_path():
    """Clearing the menu path for a game keeps every menu's row, and vice versa.

    Why: the rows and the path are saved in one write. How the regression
    manifests: after the clear a remembered row is None, or remembering a row
    writes an empty path over the submenu a restart should reopen.
    """
    memory = _load()
    memory.enter_menu("Settings")
    memory.remember_row("Settings", "Display")
    assert _load().path_stack == ["Settings"]

    memory.clear()

    reloaded = _load()
    assert reloaded.path_stack == []
    assert reloaded.remembered_row("Settings") == "Display"


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param("not json", id="not-json"),
        pytest.param('["main", "Settings"]', id="not-an-object"),
        pytest.param('{"main": 3}', id="a-row-that-is-not-a-key"),
        pytest.param('{"main": "Settings", "Settings": null}', id="one-damaged-entry"),
    ],
)
def test_a_damaged_saved_memory_remembers_nothing_and_says_so(ini_store, caplog, saved):
    """A memory that cannot be read opens every menu on its starting row.

    Why: a hand edit or a torn write must not stop the menus, and a half-read
    memory would open some menus on rows the cursor never stood on there. How
    the regression manifests: load raises, a menu reports a row from the
    damaged value, nothing is logged, or a new row is not saved afterwards.
    """
    ini_store[(SECTION, ROWS_KEY)] = saved

    with caplog.at_level(logging.WARNING):
        memory = _load()

    assert memory.remembered_row("main") is None
    assert memory.remembered_row("Settings") is None
    assert any("menu" in record.getMessage().lower() for record in caplog.records)

    memory.remember_row("main", "Positions")
    assert _load().remembered_row("main") == "Positions"


def test_a_first_launch_remembers_nothing_and_logs_nothing(caplog):
    """No saved memory is the normal first launch, not damage.

    How the regression manifests: a warning is logged on every first launch.
    """
    with caplog.at_level(logging.WARNING):
        memory = _load()

    assert memory.remembered_row("main") is None
    assert caplog.records == []


def _board_row_keys(catalog, container_id):
    """The keys of the catalog rows ``container_id`` shows on the board, groups inlined.

    Every row is listed whatever its ``visibleWhen``, and a ``dynamic`` node is
    skipped: its rows come from a provider at run time.
    """
    keys = []
    for child in catalog.children(container_id):
        if not applies_to_platform(child, "board") or child.get("type") == "dynamic":
            continue
        if child.get("type") == "group":
            keys.extend(_board_row_keys(catalog, child["id"]))
        else:
            keys.append(child.get("key", child["id"]))
    return keys


def _remembering_board_containers():
    catalog = get_catalog()
    return [
        node["id"]
        for node in catalog.raw_menu()["nodes"]
        if node.get("children")
        and node.get("type") != "group"
        and node.get("restorable", True)
        and applies_to_platform(node, "board")
    ]


@pytest.mark.parametrize("container_id", _remembering_board_containers())
def test_every_row_of_a_remembering_menu_has_its_own_key(container_id):
    """A menu that remembers its cursor row by key must not show two rows with one key.

    Why: the cursor row is kept by key, so two rows sharing one would reopen
    the menu on the first of them whichever the cursor was on. Rows hidden by
    ``visibleWhen`` count too, since the condition can change while the
    remembered key stays. ``restorable: false`` screens remember nothing and
    are not checked. How the regression manifests: a container is reported
    with the repeated key.
    """
    keys = _board_row_keys(get_catalog(), container_id)

    assert [key for key in set(keys) if keys.count(key) > 1] == []


# --------------------------------------------------------------------------
# The main menu and Settings, as the board app shows them
# --------------------------------------------------------------------------

MAIN_ROWS = ("Universal", "Lichess", "Positions", "Settings")
MAIN_ROWS_WITHOUT_LICHESS = ("Universal", "Positions", "Settings")
SETTINGS_ROWS = ("Players", "Display", "Sound", "System")


def _entries(keys):
    return [IconMenuEntry(key=key, label=key, icon_name="") for key in keys]


class _ScriptedShowMenu:
    """Stands in for board_app._show_menu: answers in order, records each initial index."""

    def __init__(self, answers):
        self._answers = list(answers)
        self.initial_indices = []

    def __call__(self, entries, initial_index=0, on_index_change=None):
        self.initial_indices.append(initial_index)
        return _answer(self._answers, [entry.key for entry in entries], on_index_change)


def _restart_board_app(monkeypatch):
    """Drop the loaded menu position, as a new process would, so it is read from centaur.ini."""
    monkeypatch.setattr(
        board_app,
        "_menu_context",
        Lazy(lambda: MenuContext.load(section=board_app.MENU_STATE_SECTION)),
    )


@pytest.fixture(autouse=True)
def board_app_menus(monkeypatch):
    """A fresh board-app menu position in every test; returns the restart function."""
    _restart_board_app(monkeypatch)
    return lambda: _restart_board_app(monkeypatch)


@pytest.fixture
def show_main_menu(monkeypatch):
    """Return a function that shows the main menu with ``rows``, answering with ``answers``."""

    def show(answers, rows=MAIN_ROWS):
        menu = _ScriptedShowMenu(answers)
        monkeypatch.setattr(board_app, "_show_menu", menu)
        monkeypatch.setattr(board_app, "_build_main_menu_entries", lambda: _entries(rows))
        showings = sum(not isinstance(answer, _Move) for answer in answers)
        results = [board_app._show_main_menu() for _ in range(showings)]
        return results, menu.initial_indices

    return show


@pytest.mark.parametrize("chosen", ["Lichess", "Positions", "Settings"])
def test_the_main_menu_reopens_on_the_row_just_used(show_main_menu, chosen):
    """Coming back to the main menu puts the cursor on the row the user chose.

    How the regression manifests: the second showing opens on the first row
    (index 0) instead of the chosen one.
    """
    results, initial_indices = show_main_menu([chosen, "Universal"])

    assert results == [chosen, "Universal"]
    assert initial_indices == [FIRST_ROW, MAIN_ROWS.index(chosen)]


def test_the_main_menu_opens_on_the_last_chosen_row_after_a_restart(
    show_main_menu, board_app_menus
):
    """The choice is saved, so the next launch opens the main menu on it.

    How the regression manifests: after the restart the menu opens on the
    first row, because the choice was not saved or was dropped on load.
    """
    show_main_menu(["Positions"])
    board_app_menus()

    _results, initial_indices = show_main_menu(["Universal"])

    assert initial_indices == [MAIN_ROWS.index("Positions")]


def test_a_main_menu_row_no_longer_shown_opens_the_menu_on_the_first_row(
    show_main_menu, board_app_menus
):
    """A row that is now hidden does not move the cursor to whichever row took its place.

    Why: with an index, removing Lichess (the account was deleted) would open
    the menu on Positions, a row the user never chose. How the regression
    manifests: the menu opens on any row but the first.
    """
    show_main_menu(["Lichess"])
    board_app_menus()

    _results, initial_indices = show_main_menu(["Universal"], rows=MAIN_ROWS_WITHOUT_LICHESS)

    assert initial_indices == [FIRST_ROW]


@pytest.mark.parametrize("not_a_row", ["BACK", "SHUTDOWN", "PIECE_MOVED", "CLIENT_CONNECTED"])
def test_a_main_menu_result_that_is_not_a_row_keeps_the_last_choice(show_main_menu, not_a_row):
    """BACK, shutting down, a lifted piece or a connecting app does not move the cursor.

    How the regression manifests: the next showing opens on the first row,
    because the non-row result replaced the saved choice.
    """
    _results, initial_indices = show_main_menu(["Settings", not_a_row, "Universal"])

    assert initial_indices == [
        FIRST_ROW,
        MAIN_ROWS.index("Settings"),
        MAIN_ROWS.index("Settings"),
    ]


@pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "after-restart"])
def test_the_main_menu_left_with_play_reopens_on_the_row_the_cursor_was_on(
    show_main_menu, board_app_menus, restarted
):
    """PLAY pressed on the main menu with the cursor moved keeps the cursor's row.

    Why: the reported case -- PLAY into the game and PLAY back out landed on the
    row last selected, not the row the cursor was on. How the regression
    manifests: the second showing opens on the first row.
    """
    _results, initial_indices = show_main_menu([_Move("Positions"), "PLAY"])
    assert initial_indices == [FIRST_ROW]
    if restarted:
        board_app_menus()

    _results, initial_indices = show_main_menu(["Universal"])

    assert initial_indices == [MAIN_ROWS.index("Positions")]


class _SettingsSession:
    """The part of the app session Settings reads: whether Settings is on screen."""

    in_settings = False

    def enter_settings(self):
        self.in_settings = True

    def show_menu(self):
        self.in_settings = False


@pytest.fixture
def open_settings(monkeypatch):
    """Return a function that opens Settings answering ``answers``; it returns
    Settings' result and the index each showing opened on."""
    monkeypatch.setattr(board_app, "_session", _SettingsSession())
    monkeypatch.setattr(board_app, "_record_session_view", lambda _view: None)
    monkeypatch.setattr(board_app, "_build_settings_entries", lambda: _entries(SETTINGS_ROWS))
    monkeypatch.setattr(board_app, "_handle_display_menu", lambda: None)

    def open_with(answers):
        menu = _ScriptedShowMenu(answers)
        monkeypatch.setattr(board_app, "_show_menu", menu)
        return board_app._handle_settings(), menu.initial_indices

    return open_with


@pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "after-restart"])
def test_settings_reopens_on_the_row_last_chosen_in_it(open_settings, board_app_menus, restarted):
    """Backing out of Settings and opening it again puts the cursor on the row chosen there.

    How the regression manifests: the second visit opens on Players (index 0),
    because backing out of Settings dropped its saved index with its path.
    """
    _result, initial_indices = open_settings(["Display", "BACK"])
    assert initial_indices == [FIRST_ROW, SETTINGS_ROWS.index("Display")]

    if restarted:
        board_app_menus()
    _result, initial_indices = open_settings(["BACK"])

    assert initial_indices == [SETTINGS_ROWS.index("Display")]


@pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "after-restart"])
def test_settings_left_with_play_reopens_on_the_row_the_cursor_was_on(
    open_settings, board_app_menus, restarted
):
    """PLAY from Settings with the cursor moved off Display keeps the cursor's row.

    Why: Settings saved its row only on a selection, so PLAY into the game and
    back reopened it on Display, the row chosen before the cursor moved. How the
    regression manifests: the second visit opens on Display instead of Sound.
    """
    result, _initial_indices = open_settings(["Display", _Move("Sound"), "PLAY"])
    assert result == "PLAY"

    if restarted:
        board_app_menus()
    _result, initial_indices = open_settings(["BACK"])

    assert initial_indices == [SETTINGS_ROWS.index("Sound")]
