# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""What the Ongoing and Challenges lists show when they cannot be fetched.

Why these tests exist
---------------------
Listing challenges with ``board:play`` but without ``challenge:read`` is HTTP
403 ``Missing scope: challenge:read``, not 401. The panel previously showed a
truncated ``Challenges failed: HTTP 403...`` dump, which does not name the
scope to add. Catalog help also omitted ``challenge:read``, so a newly minted
token could still 403 on Challenges.

The panel was also chosen by searching the error's text for "network",
"connection", "401" and "403", so a Cloudflare challenge (a 403) read as a
missing permission, and a timeout as a failed list. It is chosen from what
the error is now, and a defect raises instead of being shown as a failure.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("berserk.exceptions")

from universalchess.i18n import t
from universalchess.managers.menu import MenuSelection
from universalchess.players.lichess.lobby import (
    ACCOUNTS_MENU_KEY,
    build_lichess_account_picker_entries,
    handle_lichess_menu,
    show_lichess_challenges,
    show_lichess_error,
    show_lichess_ongoing_games,
)
from universalchess.tests.lichess_errors import (
    lichess_cloudflare_challenge,
    lichess_missing_scope,
    lichess_refusal,
    lichess_unreachable,
)

LOG = logging.getLogger(__name__)


class ListDefectError(RuntimeError):
    """Stands in for a programming error while showing a list."""


class _Challenges:
    def __init__(self, error):
        self.error = error

    def get_mine(self):
        raise self.error


class _Games:
    def __init__(self, error):
        self.error = error

    def get_ongoing(self, count=10):  # noqa: ARG002 - berserk's signature
        raise self.error


def _show_challenges(error, menu_manager):
    return show_lichess_challenges(
        SimpleNamespace(challenges=_Challenges(error)), menu_manager, LOG
    )


def _show_ongoing(error, menu_manager):
    return show_lichess_ongoing_games(SimpleNamespace(games=_Games(error)), menu_manager, LOG)


@dataclass(frozen=True)
class _List:
    """One lobby list, and the copy its failures show."""

    show: Callable
    scope: str
    permission_key: str
    failed_key: str


LISTS = [
    pytest.param(
        _List(
            _show_challenges,
            "challenge:read",
            "lichess.error.challenge_scope",
            "lichess.error.challenges_failed",
        ),
        id="challenges",
    ),
    pytest.param(
        _List(
            _show_ongoing, "board:play", "lichess.error.board_scope", "lichess.error.games_failed"
        ),
        id="ongoing",
    ),
]


class _ErrorRecordingMenu:
    """Menu manager fake recording each error it is asked to show, and each menu.

    ``panel_available`` is what ``show_error`` reports: False is a manager with
    no panel to draw the splash on.
    """

    def __init__(self, *, panel_available: bool = True) -> None:
        self.errors: list[str] = []
        self.menus: list = []
        self._panel_available = panel_available

    def show_error(self, message: str) -> bool:
        self.errors.append(message)
        return self._panel_available

    def show_menu(self, entries, **_kwargs) -> str:
        self.menus.append(entries)
        return "BACK"


@pytest.mark.parametrize("lobby_list", LISTS)
def test_a_missing_scope_names_the_scope_to_add(lobby_list):
    """A 403 Missing scope tells the user which scope the token needs.

    How a regression manifests: the panel shows the truncated HTTP dump, or the
    list's generic permission line, instead of the scope.
    """
    menu = _ErrorRecordingMenu()

    result = lobby_list.show(lichess_missing_scope(lobby_list.scope), menu)

    assert result is None
    assert menu.errors == [t("lichess.error.token_scope", scope=lobby_list.scope)]


@pytest.mark.parametrize("lobby_list", LISTS)
@pytest.mark.parametrize(
    ("failure", "panel"),
    [
        pytest.param(lambda: lichess_refusal(401, "Unauthorized"), "permission", id="401"),
        pytest.param(lichess_unreachable, "network", id="unreachable"),
        pytest.param(lichess_cloudflare_challenge, "network", id="cloudflare"),
        pytest.param(lambda: lichess_refusal(503, "Service Unavailable"), "failed", id="503"),
    ],
)
def test_a_list_lichess_could_not_give_says_why(lobby_list, failure, panel):
    """Each kind of Lichess failure gets its own panel.

    Why: the panel was picked by words in the error's text, so a Cloudflare
    challenge's 403 read as a missing permission and a failure whose text did
    not say "network" read as a failed list. How the regression manifests:
    the panel for one kind of failure shows another's message.
    """
    menu = _ErrorRecordingMenu()

    result = lobby_list.show(failure(), menu)

    assert result is None
    expected_start = {
        "permission": t(lobby_list.permission_key),
        "network": t("lichess.error.network"),
        "failed": t(lobby_list.failed_key, error=""),
    }[panel]
    assert len(menu.errors) == 1
    assert menu.errors[0].startswith(expected_start), menu.errors


@pytest.mark.parametrize("lobby_list", LISTS)
@pytest.mark.parametrize("defect_type", [ListDefectError, AttributeError])
def test_a_defect_fetching_a_list_raises(lobby_list, defect_type):
    """A defect is not shown as Lichess failing, or as berserk being too old.

    Why: every exception became a list-failure panel, and an ``AttributeError``
    from anywhere in the list, its menu included, said to update berserk. How
    the regression manifests: no exception, and a panel is shown.
    """
    menu = _ErrorRecordingMenu()
    defect = defect_type("list bug")

    with pytest.raises(defect_type) as raised:
        lobby_list.show(defect, menu)

    assert raised.value is defect
    assert menu.errors == []


def test_lichess_error_uses_dismissible_splash_not_a_menu_row():
    """show_lichess_error must overlay a splash, not a non-selectable menu row.

    How a regression manifests: show_menu is called with a selectable=False BACK
    entry, so the user cannot dismiss the error and the copy is a truncated row.
    """
    menu = _ErrorRecordingMenu()

    result = show_lichess_error(menu, "Auth Error", "Token needs\nchallenge:read")

    assert result is None
    assert menu.errors == ["Token needs\nchallenge:read"]
    assert menu.menus == []


def test_lichess_error_without_a_panel_falls_back_to_a_dismissible_row():
    """With no panel for the splash, the error is a row the user can select.

    How a regression manifests: the error is lost, or the row is not selectable
    so no key dismisses it.
    """
    menu = _ErrorRecordingMenu(panel_available=False)

    result = show_lichess_error(menu, "Auth Error", "Token needs\nchallenge:read")

    assert result == "BACK"
    [entries] = menu.menus
    assert [(e.key, e.label, e.selectable) for e in entries] == [
        ("BACK", "Token needs\nchallenge:read", True)
    ]


TOKEN_ERRORS = [
    pytest.param("no_token", "lichess.error.no_token", id="no-token"),
    pytest.param("invalid_token", "lichess.error.invalid_token", id="invalid-token"),
]
NO_CONNECTION_ERRORS = [
    pytest.param("no_berserk", "lichess.error.no_berserk", id="no-berserk"),
    pytest.param("unreachable", "lichess.error.unreachable", id="unreachable"),
]
ACCOUNTS_ROW_LABEL = build_lichess_account_picker_entries([])[-1].label


class _FakeConnection:
    """Menu connection stand-in; the lobby closes it on the way out."""

    def __init__(self):
        self.client = MagicMock()
        self.closes = 0

    def close(self):
        self.closes += 1


class _ScriptedLobbyMenu:
    """Menu manager fake answering each ``show_menu`` with the next scripted key.

    Records every menu with its initial focus, every error splash, and whether
    the lobby itself (``run_menu_loop``) opened.
    """

    def __init__(self, answers):
        self._answers = list(answers)
        self.menus: list = []
        self.errors: list[str] = []
        self.lobby_opened = 0

    def show_menu(self, entries, initial_index=0, **_kwargs):
        self.menus.append((entries, initial_index))
        return MenuSelection.from_key(self._answers.pop(0))

    def show_error(self, message: str) -> bool:
        self.errors.append(message)
        return True

    def run_menu_loop(self, *_args, **_kwargs):
        self.lobby_opened += 1


def _open_lobby(menu, connections, *, cursor_memory):
    """Open Lichess Settings with ``connections`` answering each connection fetch."""
    fetches = list(connections)
    accounts_opened = []
    result = handle_lichess_menu(
        get_lichess_connection_fn=lambda: fetches.pop(0),
        menu_manager=menu,
        start_lichess_game_fn=lambda _config: False,
        handle_accounts_menu_fn=lambda: accounts_opened.append(True),
        log=LOG,
        cursor_memory=cursor_memory,
    )
    return result, len(accounts_opened), fetches


@pytest.mark.parametrize(("error", "message_key"), TOKEN_ERRORS)
def test_a_token_error_offers_accounts_and_opens_the_lobby_once_fixed(
    cursor_memory, error, message_key
):
    """A missing or rejected token offers Accounts, then opens the lobby with the new token.

    Why: the lobby asked for an Accounts button on these errors and routed its
    answer to the Accounts menu, but the error never offered one, so the one
    screen that can fix the token was a navigation away. How a regression
    manifests: no menu is shown (only a splash), the Accounts row is missing or
    not focused, the Accounts menu is not opened, or the lobby does not open
    after the token is fixed.
    """
    menu = _ScriptedLobbyMenu([ACCOUNTS_MENU_KEY])

    result, accounts_opened, unused_fetches = _open_lobby(
        menu,
        [(None, None, error), (_FakeConnection(), "alice", None)],
        cursor_memory=cursor_memory,
    )

    assert result is None
    assert accounts_opened == 1
    assert unused_fetches == []
    assert menu.errors == []
    [(entries, initial_index)] = menu.menus
    assert [(e.key, e.label, e.selectable) for e in entries] == [
        ("message", t(message_key), False),
        (ACCOUNTS_MENU_KEY, ACCOUNTS_ROW_LABEL, True),
    ]
    assert initial_index == 1
    assert menu.lobby_opened == 1


@pytest.mark.parametrize(("error", "message_key"), TOKEN_ERRORS)
def test_back_on_a_token_error_leaves_without_opening_accounts(cursor_memory, error, message_key):
    """BACK dismisses the token error; neither Accounts nor the lobby opens.

    How a regression manifests: BACK is treated as Accounts (the Accounts menu
    opens), or the connection is fetched again and the error loops.
    """
    menu = _ScriptedLobbyMenu(["BACK"])

    result, accounts_opened, unused_fetches = _open_lobby(
        menu, [(None, None, error)], cursor_memory=cursor_memory
    )

    assert result is None
    assert accounts_opened == 0
    assert unused_fetches == []
    assert [entries[0].label for entries, _ in menu.menus] == [t(message_key)]
    assert menu.lobby_opened == 0


def test_a_token_still_missing_after_accounts_shows_the_error_again(cursor_memory):
    """Leaving Accounts without a working token shows the error again, not the lobby.

    How a regression manifests: the lobby opens with no connection, or the
    second error is skipped so the user is dropped back without being told.
    """
    menu = _ScriptedLobbyMenu([ACCOUNTS_MENU_KEY, "BACK"])

    result, accounts_opened, unused_fetches = _open_lobby(
        menu,
        [(None, None, "no_token"), (None, None, "invalid_token")],
        cursor_memory=cursor_memory,
    )

    assert result is None
    assert accounts_opened == 1
    assert unused_fetches == []
    assert [entries[0].label for entries, _ in menu.menus] == [
        t("lichess.error.no_token"),
        t("lichess.error.invalid_token"),
    ]
    assert menu.lobby_opened == 0


@pytest.mark.parametrize("break_key", ["PLAY", "CLIENT_CONNECTED", "PIECE_MOVED"])
def test_a_break_on_a_token_error_unwinds_the_menus(cursor_memory, break_key):
    """A break (PLAY, an app connecting, a piece moved) on the token error is returned.

    How a regression manifests: the result is None, so the nested menus stay on
    screen when a game should start or a connected app should take over.
    """
    menu = _ScriptedLobbyMenu([break_key])

    result, accounts_opened, _ = _open_lobby(
        menu, [(None, None, "no_token")], cursor_memory=cursor_memory
    )

    assert isinstance(result, MenuSelection)
    assert result.key == break_key
    assert result.is_break
    assert accounts_opened == 0
    assert menu.lobby_opened == 0


@pytest.mark.parametrize(("error", "message_key"), NO_CONNECTION_ERRORS)
def test_an_error_accounts_cannot_fix_is_a_splash_without_accounts(
    cursor_memory, error, message_key
):
    """A missing library or an unreachable Lichess is a dismissible splash only.

    Guards the split from the token errors: Accounts cannot fix these, so
    offering it would send the user somewhere useless. How a regression
    manifests: a menu with an Accounts row is shown, or no splash is shown.
    """
    menu = _ScriptedLobbyMenu([])

    result, accounts_opened, unused_fetches = _open_lobby(
        menu, [(None, None, error)], cursor_memory=cursor_memory
    )

    assert result is None
    assert accounts_opened == 0
    assert unused_fetches == []
    assert menu.errors == [t(message_key)]
    assert menu.menus == []
    assert menu.lobby_opened == 0
