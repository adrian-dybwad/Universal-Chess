# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Leaving a game for another one pauses it; a practice game is a game like any other.

Why these tests exist
---------------------
Choosing a Positions-menu position while a game was paused behind the menu asked
"End game?" and, on confirm, recorded that game as abandoned. The practice game
itself was never stored, so a restart during practice lost it. The web's New
game, Resume, Set up position, Play Game from here and Lichess start abandoned
the running game the same way.

Now every action that replaces a game in progress warns that it will be paused,
and pausing leaves it in progress in the database, resumed from Games like any
other paused game. A practice game is stored, marked as practice, and resumes as
a practice game. The session records a game's id as soon as its first move is
stored, so a restart brings back the game that was on screen and never a game
the player paused and left.

The game runtime, pending-work slots, session snapshot and database are replaced
on ``board_app``, the way the existing board_app tests reach them. Building and
tearing down a game's managers (``_start_game_mode``, ``_resume_game``,
``_cleanup_game``) needs the e-paper and the board, so those are replaced by
recorders where a test only needs to know they were asked for.
"""

from types import SimpleNamespace

import chess
import pytest

from universalchess.app import board_app
from universalchess.app.board_app import (
    _enter_game,
    _get_game_by_id,
    _handle_positions_menu,
    _on_move_list_action,
    _process_pending_board_command,
    _record_live_game_id,
    _resolve_resume_target,
    _resume_game,
    _return_to_menu,
    _start_new_game_from_menu,
)
from universalchess.app.game_runtime import GameRuntime
from universalchess.app.pending_work import PendingWork
from universalchess.board import settings as settings_mod
from universalchess.db import models
from universalchess.i18n import t
from universalchess.state import get_chess_game
from universalchess.state.chess_game import reset_chess_game
from universalchess.tests.physical_pieces import PhysicalPieces, game_manager_on, slide
from universalchess.tests.stored_games import (
    PRACTICE_FEN,
    PRACTICE_MOVES,
    REAL_GAME_MOVES,
    store_practice_game,
    store_real_game,
)
from universalchess.utils.holders import Lazy
from universalchess.utils.session_state import (
    VIEW_GAME,
    VIEW_MENU,
    VIEW_NONE,
    SessionSnapshot,
)
from universalchess.utils.settings_persistence import MenuContext

RUNNING_GAME_ID = 51
POSITION_CATEGORY = "endings"
POSITION_NAME = "promotion_white"
POSITIONS = {POSITION_CATEGORY: {POSITION_NAME: (PRACTICE_FEN, None)}}
PAUSE_WARNING_LABELS = [t("game.pause_running_game"), t("common.cancel")]
CONFIRM = "confirm"
CANCEL = "cancel"


@pytest.fixture(autouse=True)
def ini_store(monkeypatch):
    """Back centaur.ini with a dict, so the session snapshot is saved and reloaded for real."""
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


@pytest.fixture(autouse=True)
def pending(monkeypatch) -> PendingWork:
    """A board_app with no game, nothing pending, and a snapshot loaded from ini_store."""
    reset_chess_game()
    work = PendingWork()
    monkeypatch.setattr(board_app, "_game", GameRuntime())
    monkeypatch.setattr(board_app, "_pending", work)
    monkeypatch.setattr(board_app, "_session_snapshot", Lazy(SessionSnapshot.load))
    monkeypatch.setattr(board_app, "_menu_context", Lazy(MenuContext.load))
    return work


def _snapshot() -> SessionSnapshot:
    """The snapshot as a restart would read it back from centaur.ini."""
    return SessionSnapshot.load()


class _ScriptedMenus:
    """Stands in for board_app._show_menu: answers in order, records each menu's labels."""

    def __init__(self, answers):
        self._answers = list(answers)
        self.labels = []

    def __call__(self, entries, **_kwargs):
        self.labels.append([entry.label for entry in entries])
        return self._answers.pop(0)


class _RunningGame:
    """A running game's managers, recording abandon and remote-leave requests."""

    def __init__(self, game_db_id: int):
        self.game_db_id = game_db_id
        self.abandoned = 0
        self.left_remote = 0

    def abandon_current_game(self):
        self.abandoned += 1

    def leave_remote_games(self):
        self.left_remote += 1


def _run_game(monkeypatch, game_db_id: int, *, is_position_game=False) -> _RunningGame:
    running = _RunningGame(game_db_id)
    protocol = SimpleNamespace(game_manager=running, player_manager=running)
    monkeypatch.setattr(
        board_app, "_game", GameRuntime(protocol=protocol, is_position_game=is_position_game)
    )
    return running


def _record_starts(monkeypatch) -> list:
    """Replace _start_game_mode with a recorder of the keyword arguments it is given."""
    starts = []
    monkeypatch.setattr(board_app, "_start_game_mode", lambda **kwargs: starts.append(kwargs))
    return starts


NO_GAME_ID = -1


@pytest.mark.parametrize(
    ("previous_id", "reported_id", "recorded_id"),
    [
        pytest.param(0, RUNNING_GAME_ID, RUNNING_GAME_ID, id="first-move-stored"),
        pytest.param(RUNNING_GAME_ID, NO_GAME_ID, 0, id="new-game-in-place"),
    ],
)
@pytest.mark.parametrize("app_view", [VIEW_GAME, VIEW_MENU])
def test_the_live_game_id_is_recorded_without_changing_the_view(
    app_view, previous_id, reported_id, recorded_id
):
    """Each id GameManager reports is recorded at once; the view stays as it was.

    Why: the snapshot held 0 from the start of a game until it was suspended or
    ended, so a restart in between fell back to "the newest game in progress",
    which can now be a game the player paused and left. A physical reset to the
    start begins a new game in place, and the snapshot kept naming the paused
    one. A move can be saved while the game is behind the menu (a web move),
    so the view is kept.

    How the regression manifests: the id is not updated, -1 is stored instead
    of 0, or the view is overwritten.
    """
    SessionSnapshot(app_view=app_view, game_db_id=previous_id).save()

    _record_live_game_id(reported_id)

    snapshot = _snapshot()
    assert snapshot.game_db_id == recorded_id
    assert snapshot.app_view == app_view


def test_a_restart_during_practice_resumes_the_practice_game(private_db_session):
    """Startup resumes the practice game on screen, as a practice game.

    Why: this is the reported loss -- an update restarted the service during a
    practice game and the board came back without it. The real game it paused
    is newer-or-older noise: the session names the practice game.

    How the regression manifests: the target is the paused real game (or None),
    or it lacks practice=True, or its start position or moves differ from what
    was played.
    """
    store_real_game(private_db_session)
    practice_id = store_practice_game(private_db_session)
    SessionSnapshot(app_view=VIEW_GAME, game_db_id=0).save()
    _record_live_game_id(practice_id)

    target = _resolve_resume_target(_snapshot())

    assert target["id"] == practice_id
    assert target["practice"] is True
    assert target["start_fen"] == PRACTICE_FEN
    assert target["moves"] == list(PRACTICE_MOVES)
    assert target["result"] is None


@pytest.mark.parametrize(
    ("app_view", "resumes_paused_game"),
    [
        pytest.param(VIEW_GAME, False, id="practice-started-no-move-yet"),
        pytest.param(VIEW_MENU, False, id="left-to-the-menu"),
        pytest.param(VIEW_NONE, True, id="never-recorded"),
    ],
)
def test_a_restart_does_not_bring_back_a_paused_game(
    private_db_session, app_view, resumes_paused_game
):
    """A game paused and left stays paused across a restart; it is resumed from Games.

    Why: pausing leaves the game in progress in the database. When the session
    names no game (a new game before its first move, or the menu after leaving
    one), "the newest game in progress" would be the paused game, and a restart
    would put it back on the board unasked. Only a session that never recorded
    a view (a fresh or pre-snapshot device) still falls back to it.

    How the regression manifests: a recorded session resumes the paused game, or
    the unrecorded one no longer does.
    """
    paused_id = store_real_game(private_db_session)
    SessionSnapshot(app_view=app_view, game_db_id=0).save()

    target = _resolve_resume_target(_snapshot())

    assert (target is not None and target["id"] == paused_id) is resumes_paused_game


@pytest.mark.parametrize("practice", [True, False])
def test_a_resumed_game_starts_as_the_kind_it_was_stored_as(
    private_db_session, monkeypatch, practice
):
    """A practice row resumes as a practice game; a recorded row as a recorded game.

    Why: a practice game resumed as a recorded game would get the resign prompt
    on BACK and would not return to the Positions menu.

    How the regression manifests: _start_game_mode is asked for the other kind.
    """
    game_id = (
        store_practice_game(private_db_session) if practice else store_real_game(private_db_session)
    )
    starts = _record_starts(monkeypatch)

    _resume_game(_get_game_by_id(game_id))

    assert len(starts) == 1
    assert starts[0]["is_position_game"] is practice


def test_leaving_practice_keeps_it_and_the_paused_game_in_progress(
    private_db_session, monkeypatch, pending
):
    """BACK from practice leaves both games in progress and nothing is resumed automatically.

    Why: a practice game is a game like any other, resumable and deletable from
    Games, so leaving it pauses it. The real game it paused stays paused until
    the player resumes it from Games.

    How the regression manifests: either row is deleted or given a result, the
    Positions return is lost, or the snapshot still names the practice game
    (a restart would resume what the player just left).
    """
    real_id = store_real_game(private_db_session)
    practice_id = store_practice_game(private_db_session)
    _run_game(monkeypatch, practice_id, is_position_game=True)
    monkeypatch.setattr(board_app, "_cleanup_game", lambda: None)

    _return_to_menu("Position game back pressed")

    private_db_session.expire_all()
    for game_id in (real_id, practice_id):
        game = private_db_session.get(models.Game, game_id)
        assert game is not None
        assert game.result is None
    assert pending.positions_menu_return.requested()
    snapshot = _snapshot()
    assert snapshot.app_view == VIEW_MENU
    assert snapshot.game_db_id == 0


def test_choosing_a_position_with_a_game_paused_warns_and_does_not_abandon(monkeypatch):
    """The Positions menu warns that the paused game will be paused, then starts the position.

    Why: the "End game" prompt and its abandon are what lost game 51 on the
    board. The game is kept in progress now, and the warning says so.

    How the regression manifests: the third menu is not the pause warning, the
    running game is abandoned, or the position is not started exactly once.
    """
    running = _run_game(monkeypatch, RUNNING_GAME_ID)
    monkeypatch.setattr(board_app, "_has_suspended_game", lambda: True)
    monkeypatch.setattr(board_app, "_lichess_is_a_player", lambda: False)
    monkeypatch.setattr(board_app, "load_positions_config", lambda _log: POSITIONS)
    menus = _ScriptedMenus([POSITION_CATEGORY, POSITION_NAME, CONFIRM])
    monkeypatch.setattr(board_app, "_show_menu", menus)
    started = []
    monkeypatch.setattr(
        board_app, "_start_from_position", lambda fen, *_a, **_k: started.append(fen) or True
    )

    _handle_positions_menu()

    assert menus.labels[2] == PAUSE_WARNING_LABELS
    assert started == [PRACTICE_FEN]
    assert running.abandoned == 0


def _setup_position(*, record: bool, **extra) -> dict:
    return {"command": "setup_position", "fen": PRACTICE_FEN, "record": record, **extra}


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(_setup_position(record=False), id="set-up-position"),
        pytest.param(_setup_position(record=True), id="play-from-here-at-the-start"),
        pytest.param(
            _setup_position(record=True, start_fen=chess.STARTING_FEN, moves=list(REAL_GAME_MOVES)),
            id="play-from-here-with-history",
        ),
        pytest.param({"command": "new_game"}, id="new-game"),
        pytest.param({"command": "lichess_start", "mode": "new"}, id="lichess-start"),
        pytest.param({"command": "resume_game"}, id="resume-another-game"),
    ],
)
def test_a_web_action_that_replaces_the_running_game_pauses_it(
    private_db_session, monkeypatch, pending, command
):
    """Every web action that replaces the running game leaves it in progress.

    Why: these all recorded the running game as abandoned. The web asks first
    (its dialogs now say the game will be paused), and the board pauses it so
    it stays resumable from Games. A live Lichess game cannot be paused, so it
    is still left on the server, as before.

    How the regression manifests: abandoned is 1 (the game gets result "*"),
    the remote game is not left, or the replacement game is not started.
    """
    if command["command"] == "resume_game":
        command = {**command, "game_id": store_real_game(private_db_session)}
    running = _run_game(monkeypatch, RUNNING_GAME_ID)
    monkeypatch.setattr(board_app, "_lichess_is_a_player", lambda: False)
    replacements = []
    monkeypatch.setattr(board_app, "_start_game_mode", lambda **kwargs: replacements.append(kwargs))
    monkeypatch.setattr(
        board_app, "_start_from_position", lambda *a, **_k: replacements.append(a) or True
    )
    monkeypatch.setattr(board_app, "_resume_game", lambda data: replacements.append(data) or True)
    pending.board_command.request(command)

    _process_pending_board_command()

    assert running.abandoned == 0
    assert running.left_remote == 1
    assert len(replacements) == 1


def test_a_web_abort_still_abandons_the_running_game(monkeypatch, pending):
    """Abort is the one web action that ends the game rather than replacing it.

    Why: pausing applies to actions that put another game in its place. An
    explicit abort is the player discarding the game, which is what "*" means.

    How the regression manifests: abandoned is 0, so an aborted game stays in
    progress and looks paused in Games.
    """
    running = _run_game(monkeypatch, RUNNING_GAME_ID)
    monkeypatch.setattr(board_app, "_return_to_menu", lambda _reason: None)
    pending.board_command.request({"command": "abort_game"})

    _process_pending_board_command()

    assert running.abandoned == 1


@pytest.mark.parametrize(
    ("suspended", "answers", "started"),
    [
        pytest.param(True, [CONFIRM], True, id="paused-game-confirmed"),
        pytest.param(True, [CANCEL], False, id="paused-game-cancelled"),
        pytest.param(True, ["CLIENT_CONNECTED"], False, id="paused-game-interrupted"),
        pytest.param(False, [], True, id="no-paused-game"),
    ],
)
def test_starting_a_new_game_from_a_menu_warns_when_a_game_is_paused(
    monkeypatch, pending, suspended, answers, started
):
    """Players > Start Game and a Lichess lobby start warn before pausing the suspended game.

    Why: both started a new game over the game suspended behind the menu with
    no word to the player. Cancelling must also drop what was queued for the
    new game -- a stashed Lichess join or a lifted piece -- or it would start
    the next time a game does.

    How the regression manifests: no warning (an unexpected menu answer is
    missing, or the scripted answers run out), a game starts after Cancel, the
    stash or queued piece survives a Cancel, or the suspended game is abandoned.
    """
    running = _run_game(monkeypatch, RUNNING_GAME_ID)
    monkeypatch.setattr(board_app, "_has_suspended_game", lambda: suspended)
    menus = _ScriptedMenus(answers)
    monkeypatch.setattr(board_app, "_show_menu", menus)
    starts = _record_starts(monkeypatch)
    pending.lichess_join.request({"mode": "new"})
    pending.piece_events.add(("lift", 12, 0.0))

    assert _start_new_game_from_menu() is started

    assert menus.labels == ([PAUSE_WARNING_LABELS] if suspended else [])
    assert len(starts) == int(started)
    assert running.abandoned == 0
    assert pending.lichess_join.requested() is started
    assert (len(pending.piece_events) == 1) is started


@pytest.mark.parametrize(("answer", "started"), [(CONFIRM, True), (CANCEL, False)])
def test_play_after_the_players_changed_warns_before_pausing_the_suspended_game(
    monkeypatch, answer, started
):
    """PLAY with changed player settings asks before replacing the suspended game.

    Why: changed players mean PLAY starts a new game instead of resuming, which
    replaced the suspended game silently. With the warning, Cancel keeps it
    suspended behind the menu and resumes nothing.

    How the regression manifests: no warning (the scripted answer is never
    asked for), a new game starts after Cancel, or the suspended game is
    resumed or abandoned.
    """
    running = _run_game(monkeypatch, RUNNING_GAME_ID)
    monkeypatch.setattr(board_app, "_has_suspended_game", lambda: True)
    monkeypatch.setattr(board_app, "_player_config_changed_since_game_start", lambda: True)
    monkeypatch.setattr(board_app, "_lichess_is_a_player", lambda: False)
    menus = _ScriptedMenus([answer])
    monkeypatch.setattr(board_app, "_show_menu", menus)
    starts = _record_starts(monkeypatch)
    resumed = []
    monkeypatch.setattr(board_app, "_resume_game_mode", lambda: resumed.append(True))

    _enter_game(explicit_lichess_seek=True)

    assert menus.labels == [PAUSE_WARNING_LABELS]
    assert len(starts) == int(started)
    assert resumed == []
    assert running.abandoned == 0


class _OverlayDisplay:
    """A game display that records the pause warnings it is asked to show."""

    def __init__(self):
        self.warning_callbacks = []

    def show_new_game_pause_warning(self, on_result):
        self.warning_callbacks.append(on_result)


@pytest.mark.parametrize(("answer", "forked"), [("new_game", True), ("cancel", False)])
def test_new_game_from_the_move_list_warns_before_pausing_the_game(monkeypatch, answer, forked):
    """The move-list "New game from this position" asks before replacing the game on the board.

    Why: it started the new game at once and left the current one paused with
    no word to the player. The warning is a second overlay, answered on the
    display's thread, so nothing starts until it is answered.

    How the regression manifests: the new game starts before the warning is
    answered, no warning is shown, it starts after Cancel, or it is not started
    from the moves through the highlighted ply.
    """
    game_state = get_chess_game()
    for uci in REAL_GAME_MOVES:
        game_state.push_uci(uci)
    display = _OverlayDisplay()
    monkeypatch.setattr(board_app, "_game", GameRuntime(display=display))
    forks = []
    monkeypatch.setattr(
        board_app,
        "_play_from_history",
        lambda start_fen, moves, *_a, **_k: forks.append((start_fen, moves)) or True,
    )

    _on_move_list_action("new_game", 1)

    assert forks == []
    (answer_warning,) = display.warning_callbacks
    answer_warning(answer)
    assert forks == ([(chess.STARTING_FEN, [REAL_GAME_MOVES[0]])] if forked else [])


def test_setting_the_pieces_back_to_the_start_pauses_the_game_in_progress(
    private_db_session, monkeypatch
):
    """Putting the pieces back to the starting position pauses the game; it is not abandoned.

    Why: a physical reset starts a new game in place, and it recorded the game
    being played as abandoned ("*"). There is no moment during the gesture to
    warn, so the game is paused instead, like every other game a new one
    replaces, and stays resumable from Games.

    How the regression manifests: the stored game's result is "*", the manager
    still points at it (the next move would continue the old game), or the
    change to no game is not reported (the session keeps naming the paused game).
    """
    pieces = PhysicalPieces()
    manager = game_manager_on(monkeypatch, pieces, takebacks=[])
    manager.database_session = private_db_session
    changes = []
    manager.on_game_id_changed = changes.append
    try:
        # Web moves leave the pieces at the start, so touching one is the board
        # reporting the starting position. Two moves in, the start is not the
        # position before the last move, so it is not read as a takeback.
        for uci in REAL_GAME_MOVES:
            assert manager.submit_web_move(uci)
        paused_id = manager.game_db_id
        slide(manager, pieces, chess.Move(chess.E2, chess.E2))
    finally:
        manager.unsubscribe_game()

    private_db_session.expire_all()
    assert paused_id > 0
    assert private_db_session.get(models.Game, paused_id).result is None
    assert manager.game_db_id == NO_GAME_ID
    assert changes == [paused_id, NO_GAME_ID]
