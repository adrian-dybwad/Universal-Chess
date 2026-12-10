# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Display probe results are written to the Settings diagnostics event log.

Why these tests exist:
    Overlay-missing, gpiochip/spidev permission, and other non-timeout init
    failures used to live only in /var/log/modmenuoutput.log. The Event Log is
    the operator-facing trail. These tests pin that init_display emits one
    ``display`` event per boot for a hardware failure and for a detected panel.

How a regression manifests:
    - SPI/GPIO errors never appear in Settings -> Diagnostics.
    - A successful probe no longer records which controller initialized.
"""

from unittest.mock import MagicMock

import pytest

from universalchess.app import display_boot
from universalchess.board import display_selection as ds
from universalchess.board.display_selection import DisplayAttempt
from universalchess.epaper.framework.waveshare import panel_models
from universalchess.services import event_log
from universalchess.tests.display_boot_fixture import fake_boot

BUSY_TIMEOUT = DisplayAttempt(ok=False, busy_timeout=True, error="busy timeout")


@pytest.fixture
def event_log_path(monkeypatch, tmp_path):
    """Send this test's display events to a file under tmp_path."""
    path = tmp_path / "events.jsonl"
    monkeypatch.setenv("UC_EVENT_LOG_PATH", str(path))
    monkeypatch.setattr(event_log, "_loggers", {})
    return path


def _boot(attempts):
    """Run init_display on ``attempts``, logging to the real event log."""
    collaborators, record = fake_boot(attempts, log_event=display_boot.log_display_event)
    manager, splash = display_boot.init_display(collaborators=collaborators)
    return manager, splash, record


def test_init_display_logs_overlay_failure_as_error(event_log_path):
    err = (
        "Failed to initialize display: e-paper SPI is spi-gpio; "
        "overlay not loaded (no spi-gpio SPI master)"
    )
    dead_panel = MagicMock(name="dead_panel_manager")

    manager, splash, record = _boot(
        [(dead_panel, DisplayAttempt(ok=False, busy_timeout=False, error=err))]
    )

    # The board runs headless on the Manager whose panel failed; returning None
    # sent board_app into a display retry that raised and ended startup.
    assert manager is dead_panel
    assert splash is None
    assert record.centaur_builds == [ds.CONTROLLER_UC8151D]
    assert record.status_writes == [
        {
            "initialized": False,
            "error": err,
            "busy_timeout": False,
            "controller": None,
            "panel": panel_models.PANEL_AUTO,
        }
    ]
    events = event_log.read_events(path=event_log_path)
    assert len(events) == 1
    assert events[0]["category"] == "display"
    assert events[0]["level"] == "error"
    assert "overlay not loaded" in events[0]["message"]
    assert "UC8151D" in events[0]["message"]


def test_init_display_logs_detected_v2_panel(event_log_path):
    live_panel = MagicMock(name="live_panel_manager")

    manager, splash, record = _boot([(live_panel, DisplayAttempt(ok=True))])

    assert manager is live_panel
    assert splash is not None
    assert record.splash_managers == [live_panel]
    assert record.status_writes == [
        {
            "initialized": True,
            "busy_timeout": False,
            "controller": ds.CONTROLLER_UC8151D,
            "panel": panel_models.PANEL_AUTO,
        }
    ]
    events = event_log.read_events(path=event_log_path)
    assert len(events) == 1
    assert events[0]["category"] == "display"
    assert events[0]["level"] == "info"
    assert events[0]["message"] == "E-paper panel detected: UC8151D (V2)"


def test_init_display_logs_detected_v1_after_busy_timeout(event_log_path):
    v1_panel = MagicMock(name="v1_panel_manager")

    manager, _splash, record = _boot(
        [(MagicMock(name="uc8151d_manager"), BUSY_TIMEOUT), (v1_panel, DisplayAttempt(ok=True))]
    )

    assert manager is v1_panel
    assert record.centaur_builds == [ds.CONTROLLER_UC8151D, ds.CONTROLLER_SSD1680]
    assert record.splash_managers == [v1_panel]
    assert record.status_writes == [
        {
            "initialized": True,
            "busy_timeout": True,
            "controller": ds.CONTROLLER_SSD1680,
            "panel": panel_models.PANEL_AUTO,
        }
    ]
    events = event_log.read_events(path=event_log_path)
    assert len(events) == 1
    assert events[0]["message"] == "E-paper panel detected: SSD1680 (V1)"
    assert events[0]["level"] == "info"


def test_init_display_logs_no_panel_when_both_controllers_time_out(event_log_path):
    primary_manager = MagicMock(name="primary_manager")

    manager, splash, record = _boot(
        [
            (primary_manager, BUSY_TIMEOUT),
            (MagicMock(), DisplayAttempt(ok=False, busy_timeout=True, error="ssd1680 busy")),
        ]
    )

    # Neither controller answered: the headless Manager is the primary probe's,
    # the same one a failed fallback leaves in place.
    assert manager is primary_manager
    assert splash is None
    assert record.splash_managers == []
    assert [write["initialized"] for write in record.status_writes] == [False]
    events = event_log.read_events(path=event_log_path)
    assert len(events) == 1
    assert events[0]["level"] == "warning"
    assert events[0]["message"].startswith("No e-paper panel detected")
    assert "ssd1680 busy" in events[0]["message"]
