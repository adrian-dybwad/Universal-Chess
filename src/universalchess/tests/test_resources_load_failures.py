# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A resource file that cannot be read is reported once; a defect loading it raises.

Why these tests exist:
    ``ResourceLoader.get_font`` caught every exception from loading a font, so a
    caller passing a bad size got the bitmap default font and a warning blaming
    the file. ``get_image`` caught every exception and returned None with no
    record at all, so a corrupt ``knight_logo.bmp`` or sprite sheet disappeared
    from the screen with nothing in the log to say why.

How a regression manifests:
    The unreadable file is not logged, is logged with a traceback or more than
    once, or the caller's defect is answered with a fallback instead of raising.
"""

import logging

import pytest
from PIL import ImageFont

from universalchess.resources import ResourceLoader

LOGGER_NAME = "universalchess.resources"
FONT_FILE = "Font.ttc"
IMAGE_FILE = "knight_logo.bmp"
NOT_A_RESOURCE = b"not a font or an image"


@pytest.fixture
def resource_dir(tmp_path):
    """A resources directory whose font and image both exist and are unreadable."""
    (tmp_path / FONT_FILE).write_bytes(NOT_A_RESOURCE)
    (tmp_path / IMAGE_FILE).write_bytes(NOT_A_RESOURCE)
    return tmp_path


def _one_warning(caplog, file_name):
    (record,) = [r for r in caplog.records if r.name == LOGGER_NAME]
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    assert file_name in record.getMessage()


def test_an_unreadable_font_is_one_warning_and_the_default_font(resource_dir, caplog):
    # Pillow raises OSError ("unknown file format") for the file; the loader must
    # still return a usable font, since every widget renders through it.
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)

    font = ResourceLoader(str(resource_dir)).get_font(12)

    assert isinstance(font, type(ImageFont.load_default()))
    _one_warning(caplog, FONT_FILE)


def test_a_defect_loading_a_font_raises(resource_dir):
    # A size of the wrong type is the caller's defect. Pillow compares the size
    # before reading the file, so this raises TypeError even though the file is
    # also unreadable -- it must not be answered with the default font. The match
    # pins Pillow's own error: pytest's log capture re-raises a TypeError from
    # formatting the warning's ``%d`` with a string, which is not this defect.
    with pytest.raises(TypeError, match="not supported between instances of 'str' and 'int'"):
        ResourceLoader(str(resource_dir)).get_font("12")


def test_an_unreadable_image_is_one_warning_and_none(resource_dir, caplog):
    # Pillow raises UnidentifiedImageError (an OSError) for the file. None is the
    # loader's "no such image" answer; the warning is what tells it apart from a
    # file that is simply absent.
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)

    assert ResourceLoader(str(resource_dir)).get_image(IMAGE_FILE) is None

    _one_warning(caplog, IMAGE_FILE)
