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

import pytest

pytest.importorskip("berserk.exceptions")

from universalchess.i18n import t
from universalchess.players.lichess.lobby import (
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


def _menu_with_panel(monkeypatch, shown):
    """A menu manager with a panel, capturing splash copy instead of a menu row.

    Production errors go through ``show_dismissible_splash``. Patching it here
    is the test double for that boundary: the message that would be on the
    splash is what the user reads.
    """
    monkeypatch.setattr(
        "universalchess.epaper.splash_screen.show_dismissible_splash",
        lambda _manager, message, **_kwargs: shown.append(message) or True,
    )
    return SimpleNamespace(_board=SimpleNamespace(display_manager=object()))


@pytest.mark.parametrize("lobby_list", LISTS)
def test_a_missing_scope_names_the_scope_to_add(monkeypatch, lobby_list):
    """A 403 Missing scope tells the user which scope the token needs.

    How a regression manifests: the panel shows the truncated HTTP dump, or the
    list's generic permission line, instead of the scope.
    """
    shown = []

    result = lobby_list.show(
        lichess_missing_scope(lobby_list.scope), _menu_with_panel(monkeypatch, shown)
    )

    assert result is None
    assert shown == [t("lichess.error.token_scope", scope=lobby_list.scope)]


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
def test_a_list_lichess_could_not_give_says_why(monkeypatch, lobby_list, failure, panel):
    """Each kind of Lichess failure gets its own panel.

    Why: the panel was picked by words in the error's text, so a Cloudflare
    challenge's 403 read as a missing permission and a failure whose text did
    not say "network" read as a failed list. How the regression manifests:
    the panel for one kind of failure shows another's message.
    """
    shown = []

    result = lobby_list.show(failure(), _menu_with_panel(monkeypatch, shown))

    assert result is None
    expected_start = {
        "permission": t(lobby_list.permission_key),
        "network": t("lichess.error.network"),
        "failed": t(lobby_list.failed_key, error=""),
    }[panel]
    assert len(shown) == 1
    assert shown[0].startswith(expected_start), shown


@pytest.mark.parametrize("lobby_list", LISTS)
@pytest.mark.parametrize("defect_type", [ListDefectError, AttributeError])
def test_a_defect_fetching_a_list_raises(monkeypatch, lobby_list, defect_type):
    """A defect is not shown as Lichess failing, or as berserk being too old.

    Why: every exception became a list-failure panel, and an ``AttributeError``
    from anywhere in the list, its menu included, said to update berserk. How
    the regression manifests: no exception, and a panel is shown.
    """
    shown = []
    defect = defect_type("list bug")

    with pytest.raises(defect_type) as raised:
        lobby_list.show(defect, _menu_with_panel(monkeypatch, shown))

    assert raised.value is defect
    assert shown == []


def test_lichess_error_uses_dismissible_splash_not_a_menu_row(monkeypatch):
    """show_lichess_error must overlay a splash, not a non-selectable menu row.

    How a regression manifests: show_menu is called with a selectable=False BACK
    entry, so the user cannot dismiss the error and the copy is a truncated row.
    """
    shown = []
    menus = []
    menu_manager = _menu_with_panel(monkeypatch, shown)
    menu_manager.show_menu = lambda entries, **_kwargs: menus.append(entries)

    show_lichess_error(menu_manager, "Auth Error", "Token needs\nchallenge:read")

    assert shown == ["Token needs\nchallenge:read"]
    assert menus == []
