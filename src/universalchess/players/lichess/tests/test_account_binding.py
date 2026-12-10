# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for binding a Lichess player slot to a specific saved account.

With multiple accounts, a Lichess player must use the credential of the account
bound to its slot, not a single global token. These tests drive the real account
resolver (``resolve_lichess_access``) against a temp config, covering the bound
account, the unbound default, a missing bound account, the legacy single-token
fallback for a board that has not migrated, and the lobby's use of it.
"""

import configparser

import pytest

from universalchess.menus.catalog import load_catalog
from universalchess.players.lichess import lobby
from universalchess.players.lichess.accounts import (
    LichessAccess,
    add_lichess_credential,
    resolve_lichess_access,
)
from universalchess.players.lichess.hosts import HOST_DEV, HOST_ORG
from universalchess.services.account_store import ResolvedIdentity, add_account

LICHESS_TYPE = load_catalog().account_type("lichess")
DELETED_ACCOUNT_ACCESS = None
NO_TOKEN_ERROR = "no_token"


def _resolver(username):
    return lambda _fields: ResolvedIdentity(identity=username)


def _seed_two_accounts():
    """Alice and Bob on lichess.org, saved the way the Add Account flow saves them."""
    add_lichess_credential(
        {"host": HOST_ORG, "api_token": "lip_alice", "range": "800-1200"},
        resolver=_resolver("Alice"),
    )
    add_lichess_credential(
        {"host": HOST_ORG, "api_token": "lip_bob", "range": "1500-2000"},
        resolver=_resolver("Bob"),
    )


def _seed_legacy(cfg, token, *, use_dev=False):
    parser = configparser.ConfigParser()
    parser.read(str(cfg))
    parser.add_section("lichess")
    parser.set("lichess", "api_token", token)
    if use_dev:
        parser.add_section("game")
        parser.set("game", "lichess_use_dev", "1")
    with open(cfg, "w", encoding="utf-8") as handle:
        parser.write(handle)


@pytest.mark.usefixtures("config_files")
def test_resolve_prefers_bound_account():
    """A slot bound to an account id must use that account's token and range.

    This is the core of multi-account play: two accounts exist, and the slot
    bound to 'bob' must yield Bob's token/range, never Alice's. A regression
    (ignoring the binding, using the default) yields Alice's credential here.
    """
    _seed_two_accounts()
    assert resolve_lichess_access("bob") == LichessAccess("lip_bob", HOST_ORG, "1500-2000")


@pytest.mark.usefixtures("config_files")
def test_resolve_falls_back_to_default_when_unbound():
    """An unbound slot uses the default (first) account for back-compat.

    A player configured before account binding existed has no account id; it must
    still play using the default account. A regression shows as an empty token
    when accounts exist.
    """
    _seed_two_accounts()
    # default_account is first by sorted id
    assert resolve_lichess_access("") == LichessAccess("lip_alice", HOST_ORG, "800-1200")


@pytest.mark.usefixtures("config_files")
def test_resolve_bound_missing_on_active_host_is_unbound():
    """A bound id that is not on this host must not use another account.

    Why: switching to lichess.dev with an org account id (or a deleted id) must
    not silently authenticate as a different user. Failure: ghost yields Alice.
    """
    _seed_two_accounts()
    assert resolve_lichess_access("ghost") is DELETED_ACCOUNT_ACCESS


@pytest.mark.usefixtures("config_files")
def test_resolve_dev_credential_does_not_read_org_accounts():
    """A dev:bob binding never returns an org token.

    Why: org and .dev are separate credentials. Failure: Bob's org token is used
    when the slot is bound to dev:bob.
    """
    _seed_two_accounts()
    assert resolve_lichess_access("dev:bob") is DELETED_ACCOUNT_ACCESS


@pytest.mark.parametrize(
    ("use_dev", "expected_host"),
    [
        pytest.param(False, HOST_ORG, id="legacy-org"),
        pytest.param(True, HOST_DEV, id="legacy-dev"),
    ],
)
def test_resolve_falls_back_to_legacy_token_when_no_accounts(config_files, use_dev, expected_host):
    """With no saved accounts, resolution uses the legacy [lichess] token on its host.

    Guards a board that has a legacy token but has not migrated to accounts yet:
    play must still work off the old single token, against the server named by
    ``game.lichess_use_dev``. A regression shows as an empty token when only the
    legacy credential exists, or the dev token sent to lichess.org.
    """
    cfg, _ = config_files
    _seed_legacy(cfg, "lip_legacy", use_dev=use_dev)
    assert resolve_lichess_access("") == LichessAccess("lip_legacy", expected_host, "")


@pytest.mark.usefixtures("config_files")
def test_the_lobby_connects_with_the_resolved_token_and_host(monkeypatch):
    """The lobby lists authenticate as the lobby's account on that account's host.

    Why: the lobby resolved the account by building a player and reading its
    host from private state; the token and host must still reach the
    connection together.

    How the regression manifests: the connection receives another account's
    token or host.
    """
    _seed_two_accounts()
    connections = []
    monkeypatch.setattr(
        lobby,
        "get_lichess_connection",
        lambda token, _log, host_id: connections.append((token, host_id)) or "connection",
    )

    assert lobby.lichess_connection_for_account("bob", log=None) == "connection"
    assert connections == [("lip_bob", HOST_ORG)]


@pytest.mark.usefixtures("config_files")
def test_the_lobby_reports_no_token_for_a_deleted_account(monkeypatch):
    """A lobby bound to a deleted account reports no token and does not connect.

    Why: falling back to the default account would list another account's
    games; the lobby shows the no-token error instead.

    How the regression manifests: a connection is attempted, or another
    error code comes back.
    """
    _seed_two_accounts()
    connections = []
    monkeypatch.setattr(
        lobby,
        "get_lichess_connection",
        lambda token, _log, host_id: connections.append((token, host_id)),
    )

    assert lobby.lichess_connection_for_account("ghost", log=None) == (None, None, NO_TOKEN_ERROR)
    assert connections == []


def test_get_lichess_api_prefers_account_then_legacy(config_files):
    """centaur.get_lichess_api is account-aware: default account first, else legacy.

    Back-compat consumers (accounts display, get_lichess_connection) route through
    this, so after migration it must return the account token, and before
    migration the legacy token. A regression returns the stale legacy value even
    when an account exists.
    """
    cfg, _ = config_files
    from universalchess.board import centaur

    _seed_legacy(cfg, "lip_legacy")
    assert centaur.get_lichess_api() == "lip_legacy"
    add_account(LICHESS_TYPE, {"api_token": "lip_account"}, resolver=_resolver("Alice"))
    assert centaur.get_lichess_api() == "lip_account"


@pytest.mark.usefixtures("config_files")
def test_picker_choices_unbound_selects_default_and_lists_every_account():
    """The lobby picker offers Default plus each credential.

    Why: the lobby's Account row opens this list. Regression: Default missing, a
    credential dropped, or Default not marked selected when nothing is chosen.
    """
    from universalchess.players.lichess.accounts import (
        label_of,
        lichess_account_picker_choices,
        list_lichess_credentials,
    )

    _seed_two_accounts()
    accounts = list_lichess_credentials()
    assert lichess_account_picker_choices("") == [
        ("", "Default account", True),
        *[(account.id, label_of(account), False) for account in accounts],
    ]


def _settings_with(lichess_account, *, player1_type="human", player2_type="lichess"):
    """AllSettings-like object: the lobby account plus two player slots."""
    from types import SimpleNamespace

    return SimpleNamespace(
        player1=SimpleNamespace(type=player1_type, account="org:stale"),
        player2=SimpleNamespace(type=player2_type, account="org:stale"),
        game=SimpleNamespace(lichess_account=lichess_account),
    )


@pytest.mark.usefixtures("config_files")
def test_the_picker_marks_the_lobby_account_whatever_the_slots_hold():
    """The selected row is the lobby's account, not a slot's leftover binding.

    Why this test exists: the picker used to read the account off whichever slot
    was Lichess, so with no such slot nothing was ever marked and the pick had
    nowhere to be stored. The list must now reflect the one account the lobby
    holds, for every pairing -- including two engines.

    How a regression manifests: no row is selected, or the row selected is the
    one named by a slot's stale ``account`` value.
    """
    from universalchess.players.lichess.accounts import (
        lichess_play_account_choices,
        list_lichess_credentials,
    )

    _seed_two_accounts()
    chosen = list_lichess_credentials()[1].id

    for pairing in (("human", "lichess"), ("engine", "engine")):
        choices = lichess_play_account_choices(
            _settings_with(chosen, player1_type=pairing[0], player2_type=pairing[1])
        )
        selected = [key for key, _label, is_selected in choices if is_selected]
        assert selected == [chosen]
        # Every credential stays on offer: with one account for the board there
        # is no other slot whose account has to be held back.
        assert len(choices) == len(list_lichess_credentials()) + 1


@pytest.mark.usefixtures("config_files")
def test_the_active_account_is_the_lobby_account():
    """Games and lobby lists authenticate as the account the lobby names.

    Why this test exists: this resolves the credential the seek, the ongoing
    list, and the challenge list all use. Reading it from a player slot is what
    made a lobby seek go out on the first credential rather than the chosen one.

    How a regression manifests: the returned credential is the default while the
    lobby names another, or a slot's stale id is honoured over an unset lobby
    account.
    """
    from universalchess.players.lichess.accounts import list_lichess_credentials
    from universalchess.players.lichess.lobby import active_lichess_account

    _seed_two_accounts()
    accounts = list_lichess_credentials()

    assert active_lichess_account(_settings_with(accounts[1].id)).id == accounts[1].id
    # Unset means Default, even though both slots still carry an old binding.
    assert active_lichess_account(_settings_with("")).id == accounts[0].id
