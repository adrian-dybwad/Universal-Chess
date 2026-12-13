# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""ProtocolManager talks to remote-session capabilities, not LichessPlayer.

Why these tests exist
---------------------
set_player_manager imported LichessPlayer and called set_clock_callback /
set_game_info_callback only after isinstance. stop_lichess was start/stop
players under a provider name. is_lichess_connected read self.is_lichess,
which was never assigned.

How a regression manifests
--------------------------
protocol.py imports the Lichess plugin; clock updates never reach GameManager;
stop_lichess / CLIENT_LICHESS return, so main keeps a provider-named API.
"""

import inspect
from unittest.mock import MagicMock, create_autospec

import chess

from universalchess.managers.game.game_manager import GameManager
from universalchess.managers.protocol import ProtocolManager
from universalchess.players.engine import EnginePlayer
from universalchess.players.human import HumanPlayer
from universalchess.players.lichess import LichessPlayer
from universalchess.players.manager import PlayerManager
from universalchess.players.remote_app import RemoteAppPlayer


def test_protocol_manager_does_not_import_lichess_plugin():
    """The protocol layer must not name a player plugin.

    Failure: ``from universalchess.players.lichess`` is back, so adding
    Chess.com would need another isinstance branch here.
    """
    from universalchess.managers import protocol as protocol_module

    source = inspect.getsource(protocol_module)
    assert "from universalchess.players.lichess" not in source
    assert not hasattr(ProtocolManager, "stop_lichess")
    assert not hasattr(ProtocolManager, "start_lichess")
    assert not hasattr(ProtocolManager, "is_lichess_connected")
    assert not hasattr(ProtocolManager, "CLIENT_LICHESS")


def test_set_player_manager_binds_remote_clock_and_game_info():
    """Clock and names from a remote player must reach GameManager.

    Failure: bind_remote_session is skipped, so set_clock / set_game_info
    are never called when the stream updates. A three-arg remaining packet
    that omits ticking_color leaves the opponent charged until transcription.
    """
    from universalchess.state.time_control import TimeControl

    game_manager = MagicMock()
    protocol = ProtocolManager(game_manager=game_manager)
    remote = LichessPlayer()
    protocol.set_player_manager(PlayerManager(HumanPlayer(), remote))

    remote._clock_callback(120, 90)
    game_manager.set_clock.assert_called_once_with(120, 90)

    game_manager.set_clock.reset_mock()
    remote._clock_callback(100, 80, "black")
    game_manager.set_clock.assert_called_once_with(100, 80, ticking_color="black")

    remote._game_info_callback("alice", "1500", "bob", "1400")
    game_manager.set_game_info.assert_called_once_with(
        "",
        "",
        "",
        "alice",
        "bob",
        white_rating="1500",
        black_rating="1400",
    )
    game_manager.set_game_info.reset_mock()
    remote._game_info_callback("alice", "", "bob", "")
    game_manager.set_game_info.assert_called_once_with(
        "",
        "",
        "",
        "alice",
        "bob",
        white_rating="",
        black_rating="",
    )

    spec = TimeControl.fischer_minutes(5, 3)
    remote._time_control_callback(spec)
    game_manager.set_time_control.assert_called_once_with(spec)


def test_is_app_connected_is_only_board_protocols():
    """Lichess is a player, not a BLE chess-app protocol.

    Failure: is_app_connected reads self.is_lichess (AttributeError) or
    treats a Lichess game as a Millennium/Pegasus/Chessnut connection.
    """
    protocol = ProtocolManager(game_manager=MagicMock())
    protocol.set_player_manager(PlayerManager(HumanPlayer(), LichessPlayer()))
    assert protocol.is_app_connected() is False
    protocol.is_millennium = True
    assert protocol.is_app_connected() is True


def test_a_new_game_keeps_the_app_seat_and_starts_on_the_same_game_manager():
    """The connect dialog's new game must reuse the manager the app is talking to.

    Why: board_app starts the new game through the protocol it hands the app
    to; tearing the game down instead left the app on emulators that never saw
    its handshake. The game manager is autospecced, so the call fails here if
    either class loses the method, which board_app's fake protocol cannot show.

    How the regression manifests: AttributeError on either class, no call to
    GameManager.start_new_game, or the app's seat reverts to the engine.
    """
    game_manager = create_autospec(GameManager, instance=True)
    protocol = ProtocolManager(game_manager=game_manager)
    engine = EnginePlayer()
    engine.start = lambda: True
    engine.stop = lambda: None
    protocol.set_player_manager(PlayerManager(HumanPlayer(), engine))
    protocol.on_protocol_detected(ProtocolManager.CLIENT_MILLENNIUM)

    protocol.start_new_game()

    game_manager.start_new_game.assert_called_once_with()
    assert isinstance(protocol.player_manager.get_player(chess.BLACK), RemoteAppPlayer)
    assert protocol.is_millennium is True


def test_pegasus_detect_swaps_engine_for_the_named_app_seat_and_restores_on_disconnect():
    """Pegasus detect must seat the app's player named Pegasus, then restore the engine.

    Why: the app plays the engine's side, so the local engine must not compute
    replies while connected, and that seat must take only the moves the app
    lights. On disconnect the original engine has to come back or local
    take-over has no opponent.

    How the regression manifests: black stays an EnginePlayer after detect, is
    a HumanPlayer that records any legal move for the app, or
    on_app_disconnected does not put the original engine back.

    Engine start/stop are stubbed so this does not launch Stockfish.
    """
    game_manager = MagicMock()
    protocol = ProtocolManager(game_manager=game_manager)
    engine = EnginePlayer()
    engine.start = lambda: True
    engine.stop = lambda: None
    protocol.set_player_manager(PlayerManager(HumanPlayer(), engine))

    protocol.on_protocol_detected(ProtocolManager.CLIENT_PEGASUS)

    black = protocol.player_manager.get_player(chess.BLACK)
    assert isinstance(black, RemoteAppPlayer)
    assert black.name == "Pegasus"

    protocol.on_app_disconnected()
    restored = protocol.player_manager.get_player(chess.BLACK)
    assert restored is engine
