# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Compare a splash widget with one built from known options, by what each draws."""

from PIL import Image, ImageChops

from universalchess.epaper.splash_screen import SplashScreen

PANEL_SIZE = (128, 296)


def _drawn(widget) -> Image.Image:
    canvas = Image.new("1", PANEL_SIZE, 255)
    widget.draw_on(canvas, 0, 0)
    return canvas


def draws_like_splash(widget, **options) -> bool:
    """Whether ``widget`` draws the same image as ``SplashScreen(**options)``.

    Compares the output rather than the constructor arguments, so a test needs
    neither to replace ``SplashScreen`` nor to read its private state. Every
    splash option (message, battery, tagline, dismissible) changes the image.
    """
    expected = SplashScreen(lambda *_args, **_kwargs: None, **options)
    return ImageChops.difference(_drawn(widget), _drawn(expected)).getbbox() is None
