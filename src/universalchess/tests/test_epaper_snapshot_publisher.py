# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the e-paper snapshot for the web mirror reports a write that fails.

Every refresh of the panel writes the frame to the static folder and tells the
web it changed. A failed write was a debug line, so a board whose web view had
stopped updating left nothing in its log. A refused write usually keeps
failing and frames arrive with every refresh, so the first failure of a run is
a warning, the rest are debug lines, and a write that succeeds again is noted.
A defect raises to the scheduler's callback boundary, which logs it with its
traceback.
"""

import errno

import pytest

from universalchess.app.display_boot import EpaperSnapshotPublisher

FRAME = object()


class _Disk:
    """Writes the snapshot to ``path`` unless ``refuse`` is set."""

    def __init__(self, path):
        self.path = path
        self.refuse = False

    def write(self, _image, **_planes):
        if self.refuse:
            raise OSError(errno.EROFS, "Read-only file system", str(self.path))
        self.path.write_bytes(b"\xff\xd8frame\xff\xd9")
        return str(self.path)


def _levels(caplog):
    return [r.levelname for r in caplog.records if "e-paper snapshot" in r.getMessage()]


def test_a_refused_write_is_one_warning_per_run_of_failures(tmp_path, caplog):
    """A run of refused writes is one warning; a write that succeeds again is noted.

    Why: every failed write was a debug line, so a web view that had stopped
    updating left nothing in the board's log; a warning per frame would flood
    it instead. How the regression manifests: no warning, one per frame, the
    recovery is not noted, a new run of failures is not reported, or the web
    is told about a frame that was not written.
    """
    caplog.set_level("DEBUG")
    disk = _Disk(tmp_path / "epaper.jpg")
    announced = []
    publisher = EpaperSnapshotPublisher(write_jpg=disk.write, announce_change=announced.append)

    disk.refuse = True
    publisher.publish(FRAME)
    publisher.publish(FRAME)
    disk.refuse = False
    publisher.publish(FRAME)
    disk.refuse = True
    publisher.publish(FRAME)

    assert _levels(caplog) == ["WARNING", "DEBUG", "INFO", "WARNING"]
    assert announced == [disk.path.stat().st_mtime]


def test_a_defect_writing_the_snapshot_raises_to_the_scheduler():
    """A defect writing the snapshot raises instead of being a debug line.

    Why: the scheduler logs a failing refresh callback with its traceback, and
    the snapshot caught every exception before it could. How the regression
    manifests: publish returns normally.
    """
    defect = TypeError("defect composing the frame")

    def broken(_image, **_planes):
        raise defect

    publisher = EpaperSnapshotPublisher(write_jpg=broken, announce_change=lambda _mtime: None)

    with pytest.raises(TypeError):
        publisher.publish(FRAME)
