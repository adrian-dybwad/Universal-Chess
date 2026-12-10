# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fake collaborators for running ``display_boot.init_display`` with no panel attached.

Every collaborator that reaches the settings file, the status file, the panel
drivers, or the event log is replaced, so a test states only the probe
results and the stored settings it is about.
"""

from dataclasses import dataclass, field, replace
from unittest.mock import MagicMock

from universalchess.app.display_boot import DisplayBootCollaborators, DisplayBootSettings
from universalchess.epaper.framework.waveshare import panel_models

AUTOMATIC_PANEL_SETTINGS = DisplayBootSettings(
    waveform_key="",
    three_color=False,
    batch_updates=False,
    partial_only=False,
    panel_key=panel_models.PANEL_AUTO,
)


@dataclass
class BootRecord:
    """What a faked boot built and wrote, in call order."""

    centaur_builds: list[str] = field(default_factory=list)
    panel_builds: list[str] = field(default_factory=list)
    status_writes: list[dict] = field(default_factory=list)
    splash_managers: list[object] = field(default_factory=list)


def fake_boot(
    attempts,
    *,
    settings=AUTOMATIC_PANEL_SETTINGS,
    prior_status=None,
    **overrides,
) -> tuple[DisplayBootCollaborators, BootRecord]:
    """Return collaborators whose init attempts yield ``attempts`` in order.

    ``attempts`` holds one ``(manager, DisplayAttempt)`` per driver the boot
    tries to initialize; a boot that tries more drivers than given raises
    IndexError. ``overrides`` replaces any collaborator by field name.
    """
    record = BootRecord()
    remaining = list(attempts)

    def build_epd(controller, _key, _three_color):
        record.centaur_builds.append(controller)
        return MagicMock(name=f"{controller}_epd"), MagicMock(key="x")

    def build_panel_epd(model, *_options):
        record.panel_builds.append(model.key)
        return MagicMock(name=f"{model.key}_epd")

    def attempt_init(_epd, **_options):
        return remaining.pop(0)

    def show_splash(manager):
        record.splash_managers.append(manager)
        return MagicMock(name="splash")

    collaborators = DisplayBootCollaborators(
        read_settings=lambda: settings,
        read_display_status=lambda: prior_status,
        write_display_status=lambda **status: record.status_writes.append(status),
        build_epd=build_epd,
        build_panel_epd=build_panel_epd,
        attempt_init=attempt_init,
        show_splash=show_splash,
        log_event=lambda _entry: None,
        discard_mirror_frame=lambda: None,
    )
    return replace(collaborators, **overrides), record
