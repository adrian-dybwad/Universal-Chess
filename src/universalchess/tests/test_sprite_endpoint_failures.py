# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the sprite-sheet endpoints answer a sheet they cannot read.

An unreadable sheet file is a normal condition on a board where a user copied a
broken image into the resources folder: the list falls back to the default sheet
and the preview is 404. A defect in the code is not that condition and must not
be dressed up as it.
"""

import pytest

from universalchess.resources import ResourceLoader
from universalchess.tests.webapp_fixture import load_webapp, make_test_client

pytest.importorskip("flask")

webapp = load_webapp()

SHEET = ResourceLoader.DEFAULT_SPRITE_SHEET
DEFAULT_ONLY = [{"id": SHEET, "version": ""}]


class SpriteDefectError(TypeError):
    """Stands in for a programming error in the sprite code."""


def _raiser(error):
    def raise_error(*_args, **_kwargs):
        raise error

    return raise_error


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture
def sheets_listed(monkeypatch):
    """Report exactly the default sheet, so the preview route reaches the image load."""
    monkeypatch.setattr(ResourceLoader, "list_chess_sprite_sheets", lambda _self: [SHEET])


def test_unreadable_sheet_file_lists_only_the_default(client, monkeypatch):
    """A sheet file that cannot be read leaves the selector with the default sheet.

    Why: guards the narrowed handler -- an OSError while hashing sheet files is
    the case the fallback exists for. How the regression manifests: a 500 or an
    exception instead of the default-only list.
    """
    monkeypatch.setattr(webapp, "sprite_catalog", _raiser(PermissionError(13, "Permission denied")))

    resp = client.get("/api/sprites")

    assert resp.status_code == 200
    assert resp.get_json() == DEFAULT_ONLY


@pytest.mark.usefixtures("sheets_listed")
def test_unreadable_sheet_image_is_not_found(client, monkeypatch):
    """A sheet whose image cannot be decoded has no preview: 404.

    How the regression manifests: a 500 or an exception instead of 404.
    """
    monkeypatch.setattr(ResourceLoader, "get_chess_sprites", _raiser(OSError("truncated file")))

    assert client.get(f"/api/sprites/{SHEET}/image").status_code == 404


@pytest.mark.usefixtures("sheets_listed")
@pytest.mark.parametrize(
    ("path", "target", "owner"),
    [
        pytest.param("/api/sprites", "sprite_catalog", webapp, id="list"),
        pytest.param(
            f"/api/sprites/{SHEET}/image", "get_chess_sprites", ResourceLoader, id="image"
        ),
    ],
)
def test_a_defect_is_not_reported_as_an_unreadable_sheet(client, monkeypatch, path, target, owner):
    """A bug raises instead of answering as though the sheet file were bad.

    Why: blanket handlers turned any error into the default-only list or a 404,
    so a broken sprite code path looked like a missing sheet. How the
    regression manifests: a 200 or 404 response instead of the exception.
    """
    monkeypatch.setattr(owner, target, _raiser(SpriteDefectError()))

    with pytest.raises(SpriteDefectError):
        client.get(path)
