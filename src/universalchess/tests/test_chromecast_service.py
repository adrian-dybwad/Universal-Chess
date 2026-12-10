# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for ChromecastService multi-device bookkeeping.

The service owns one connection thread per device. These tests inject a fake
stream factory so the manager's add/stop/route logic is verified without
pychromecast or real threads (the connection loop itself talks to the network
and is exercised on hardware, not here).

Each test documents the regression it guards and how a failure manifests.
"""

import pytest

from universalchess.board.settings import Settings
from universalchess.services.chromecast import (
    ChromecastService,
    media_state_action,
    read_cast_source,
    read_use_live_board,
    stream_path,
    write_use_live_board,
)
from universalchess.state.chromecast import reset_chromecast


@pytest.fixture
def cast_config(tmp_path, monkeypatch):
    """Point Settings at an empty live config with no defaults file."""
    config_file = tmp_path / "centaur.ini"
    monkeypatch.setattr(Settings, "configfile", str(config_file))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))
    return config_file


@pytest.mark.parametrize("use_live_board", [True, False])
def test_the_cast_source_saved_by_one_surface_is_the_one_every_surface_reads(
    cast_config, use_live_board
):
    """The board menu, the web page and the stream thread share one cast source.

    Why: each of them parsed and wrote the setting with its own copy of the
    section, key and spelling, so a change to one copy would leave a source
    saved on the board that the web reads differently. How the regression
    manifests: the value read back differs from the one saved.
    """
    del cast_config
    write_use_live_board(use_live_board)
    assert read_use_live_board() is use_live_board


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("False", False),
        ("off", False),
        ("0", False),
        ("no", False),
        ("True", True),
        ("on", True),
        ("not a boolean", True),
    ],
)
def test_a_cast_source_saved_in_any_boolean_spelling_is_read(cast_config, stored, expected):
    """A hand-edited centaur.ini may spell the cast source in any boolean form.

    Why: the three parsers this read replaced each accepted True/False, on/off,
    1/0 and yes/no, and fell back to Live Board for anything else. How the
    regression manifests: a Classic choice spelled off, 0 or no reads as Live
    Board, or an unreadable value reads as Classic.
    """
    cast_config.write_text(f"[chromecast]\nuse_live_board = {stored}\n")
    assert read_use_live_board() is expected


def test_the_cast_source_is_live_board_until_one_is_chosen(cast_config):
    """With nothing saved, casts show the Live Board feed.

    How the regression manifests: a fresh board casts the Classic feed.
    """
    del cast_config
    assert read_use_live_board() is True


@pytest.mark.parametrize(
    ("use_live_board", "expected_path"),
    [(True, "/video?source=live_board"), (False, "/video?source=classic")],
    ids=["live board", "classic"],
)
def test_the_stream_url_names_the_saved_cast_source(cast_config, use_live_board, expected_path):
    """The stream URL names the feed the saved cast source selects.

    Why: the receiver caches the media URL, so the source must be explicit in
    it; Classic is the only way to see the e-paper image beside the board.
    How the regression manifests: the path is the bare /video, or names the
    other feed than the one saved.
    """
    del cast_config
    write_use_live_board(use_live_board)
    assert stream_path(read_cast_source()) == expected_path


@pytest.mark.parametrize(
    ("player_state", "expected_action"),
    [
        ("PLAYING", "keep"),
        ("BUFFERING", "keep"),
        ("PAUSED", "play"),
        ("IDLE", "reconnect"),
        (None, "keep"),
    ],
)
def test_media_state_action_keeps_receiver_awake(player_state, expected_action):
    """Paused Chromecast media must be resumed before screensaver starts.

    The Cast socket can stay connected while the media controller is PAUSED. If
    that is treated as healthy, the receiver eventually shows its screensaver.
    IDLE means playback has already ended, so the stream loop must reconnect.
    """
    assert media_state_action(player_state) == expected_action


class FakeStream:
    """Stand-in for a per-device connection: records start/stop, no threads."""

    def __init__(self, name, state):
        self.name = name
        self._state = state
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1
        # A real stream advances to streaming; emulate so aggregate views work.
        self._state.set_streaming(self.name)

    def stop(self):
        self.stopped += 1


@pytest.fixture
def service():
    state = reset_chromecast()
    created = []

    def factory(name):
        s = FakeStream(name, state)
        created.append(s)
        return s

    svc = ChromecastService(stream_factory=factory)
    svc._created = created  # expose for assertions
    return svc


def test_start_tracks_device_and_starts_one_stream(service):
    # Regression: a start that did not record the device (or started 0/2
    # threads) would leave active_devices wrong, so stop could not target it.
    assert service.start_streaming("A") is True
    assert service.active_devices == ["A"]
    assert len(service._created) == 1
    assert service._created[0].started == 1


def test_starting_same_device_twice_refreshes_stale_stream(service):
    # Starting an already tracked device refreshes that device. A previous no-op
    # left the UI stuck on reconnecting when the receiver had abandoned playback
    # but the board still held a stale stream object.
    service.start_streaming("A")
    assert service.start_streaming("A") is True
    assert service.active_devices == ["A"]
    assert len(service._created) == 2
    assert service._created[0].stopped == 1
    assert service._created[1].started == 1


def test_starting_second_device_keeps_the_first(service):
    # The whole point of multi-device: B must not stop A.
    # Regression: single-slot behaviour shows up as A's stream being stopped
    # (A.stopped == 1) and active_devices == ["B"].
    service.start_streaming("A")
    service.start_streaming("B")
    assert service.active_devices == ["A", "B"]
    assert service._created[0].stopped == 0  # A not stopped


def test_stop_one_device_leaves_others(service):
    # Per-device stop must target exactly one stream.
    # Regression: stopping "A" also tearing down "B" shows as B.stopped==1 and
    # an empty active_devices.
    service.start_streaming("A")
    service.start_streaming("B")
    service.stop_streaming("A")
    assert service.active_devices == ["B"]
    assert service._created[0].stopped == 1  # A stopped
    assert service._created[1].stopped == 0  # B untouched


def test_stop_all_stops_every_stream(service):
    # "Stop all" path. Regression: a leftover stream after stop-all keeps a
    # thread alive and the status icon visible; surfaces as non-empty
    # active_devices or a stream with stopped==0.
    service.start_streaming("A")
    service.start_streaming("B")
    service.stop_streaming()
    assert service.active_devices == []
    assert all(s.stopped == 1 for s in service._created)


def test_stop_unknown_device_is_noop(service):
    # Regression: stopping a device that was never started must not raise or
    # disturb existing streams.
    service.start_streaming("A")
    service.stop_streaming("ghost")
    assert service.active_devices == ["A"]
    assert service._created[0].stopped == 0


def test_start_requires_a_device_name(service):
    # Regression: an empty device name must be rejected, not spawn a stream
    # that can never connect.
    assert service.start_streaming("") is False
    assert service.start_streaming(None) is False
    assert service.active_devices == []
    assert service._created == []
