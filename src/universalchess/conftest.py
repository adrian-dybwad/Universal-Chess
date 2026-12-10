# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""
Pytest configuration and fixtures for Universal-Chess tests.

Lives on the package so the app dump (``tests/``) and player-plugin trees
(``players/*/tests``) share hardware stubs. Pytest loads this file for any
test under ``src/universalchess/``.

This module provides:
- Mock controller fixture for tests that need board functionality
- Automatic cleanup of board state between tests
- Hardware module stubs for running tests on non-Pi systems
"""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

# Every test shares one in-memory database. Set before any universalchess import
# because ``db.models`` builds its engine on first import, and assigned rather
# than defaulted so a developer's own UC_DATABASE_URI is never written to.
os.environ["UC_DATABASE_URI"] = "sqlite:///:memory:"

# Stub hardware-specific modules BEFORE any universalchess imports.
# This allows tests to run on non-Raspberry Pi systems (CI, development machines).
# These modules are only used for actual hardware interaction and are mocked during tests anyway.
#
# bluetooth (PyBluez) and gi (PyGObject/BlueZ) are here for the same reason as
# the GPIO and SPI modules: they are the host's Bluetooth stack, they are not
# installable on a development machine, and every test that reaches them mocks
# the behaviour anyway. Stubbing them is what lets the application module be
# imported at all off a Pi, which is the point -- a module no test can import is
# a module no test can cover.
#
# This list is the only place hardware modules are stubbed. A test module that
# writes ``sys.modules`` at import time replaces the entry for the whole session,
# since pytest imports every test module during collection, so tests in other
# files then fail depending on collection order. test_test_module_isolation.py
# enforces this; a test that needs its own module uses ``patch.dict`` or
# ``monkeypatch.setitem`` on ``sys.modules``, which restore it afterwards.

_hardware_modules = [
    "spidev",
    "RPi",
    "RPi.GPIO",
    "gpiozero",
    "lgpio",
    "smbus",
    "smbus2",
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    "bluetooth",
    "gi",
    "gi.repository",
    "dbus",
    "dbus.service",
    "dbus.exceptions",
    "dbus.mainloop",
    "dbus.mainloop.glib",
]

for module_name in _hardware_modules:
    if module_name not in sys.modules:
        # Create a mock module that won't fail on import
        mock_module = MagicMock()
        # For RPi, ensure RPi.GPIO is accessible
        if module_name == "RPi":
            mock_module.GPIO = MagicMock()
        # gi.repository is imported from, not attribute-accessed, so it has to
        # exist as its own entry as well as on the parent package.
        if module_name == "gi":
            mock_module.repository = MagicMock()
        sys.modules[module_name] = mock_module


class StubDBusError(Exception):
    """dbus-python's ``DBusException`` while ``dbus`` is stubbed.

    A MagicMock attribute is not an exception class: ``except
    dbus.exceptions.DBusException`` raises TypeError once anything is thrown
    through it, and nothing can raise one. Patching a class onto the mock per
    test does not work either, because pytest 9.2 undoes the patch by deleting
    the attribute, and a MagicMock then raises AttributeError for it.
    """


if isinstance(sys.modules["dbus"], MagicMock):
    sys.modules["dbus.exceptions"].DBusException = StubDBusError
    # ``import dbus`` reaches the exceptions through the package attribute;
    # without this it would be a separate MagicMock child.
    sys.modules["dbus"].exceptions = sys.modules["dbus.exceptions"]
    sys.modules["dbus"].DBusException = StubDBusError

import pytest


@pytest.fixture
def private_db_session(tmp_path, monkeypatch):
    """A database session, and a rebound ``models.engine``, private to one test.

    ``db.models`` builds a process-wide engine at import time. Under the test
    configuration that engine is an in-memory SQLite, whose pool holds one
    connection per thread and evicts the oldest once more than a handful exist.
    Any test that starts a thread which opens a connection can therefore evict
    the connection holding the schema, and because an in-memory database lives
    only as long as its connection, the tables vanish. The next test to use
    ``models.engine`` then fails with "no such table" purely because of what ran
    before it.

    Binding to a file in ``tmp_path`` removes the dependency entirely: the
    schema survives connection churn, and each test gets an empty database.
    ``models.engine`` is rebound as well, since request handlers such as
    ``generate_pgn_string`` open their own session from it.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from universalchess.db import models

    engine = create_engine(f"sqlite:///{tmp_path / 'universalchess-test.db'}")
    models.Base.metadata.create_all(engine)
    monkeypatch.setattr(models, "engine", engine)

    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


class _DictCursorMemory:
    """A menu cursor memory held in a dict, for tests that never reload it."""

    def __init__(self):
        self.rows = {}

    def remember_row(self, menu_id, key):
        self.rows[menu_id] = key

    def remembered_row(self, menu_id):
        return self.rows.get(menu_id)


@pytest.fixture
def cursor_memory():
    """An empty menu cursor memory that writes nothing to centaur.ini."""
    return _DictCursorMemory()


@pytest.fixture
def spanish_board(monkeypatch):
    """Run the board in Spanish, and leave no cached locale behind.

    Both localizers -- the string bundle and the menu catalog -- memoise the
    device language on first use, so a test that switched it without resetting
    would decide the language of every test that ran after it. Spanish is the
    language these tests read in because it differs from English in every string
    under test, which an untranslated fallback cannot fake.
    """
    from universalchess import i18n
    from universalchess.menus.catalog import loader

    monkeypatch.setattr("universalchess.services.language_service.get_language", lambda: "es")
    i18n._bundles.clear()
    i18n.refresh_active_language()
    loader.refresh_active_language()
    yield i18n
    i18n._active_locale.clear()
    i18n._bundles.clear()
    loader._active_locale.clear()


@pytest.fixture
def bundled_fonts():
    """Render with the board's bundled TrueType fonts for the length of one test.

    With no resource loader registered, ``get_font`` returns PIL's default bitmap
    font, which ignores the requested size, so text measured in a test would wrap
    and stack differently from text on the panel.
    """
    from universalchess.resources import ResourceLoader, get_resource_loader, set_resource_loader

    previous = get_resource_loader()
    set_resource_loader(ResourceLoader(str(Path(__file__).resolve().parent / "resources")))
    yield
    set_resource_loader(previous)


@pytest.fixture
def mock_controller():
    """
    Provide a mock SyncCentaur controller for tests.

    This fixture installs a MagicMock as the board controller, with
    all the methods a real controller would have. Use this for tests
    that call board functions (beep, ledsOff, getBoardState, etc.)
    without requiring actual hardware.

    Usage:
        def test_something(mock_controller):
            from universalchess.board import board
            board.beep(board.SOUND_GENERAL)  # Uses mock, doesn't crash
            mock_controller.beep.assert_called_once()
    """
    from universalchess.board import board

    # Create mock controller with all expected methods
    mock = MagicMock()
    mock.ready = True
    mock.piece_listener = None

    # Mock request_response to return valid-ish data
    mock.request_response.return_value = bytes([0] * 64)
    mock.request_response_low_priority.return_value = bytes([0] * 64)
    mock.get_next_key.return_value = None
    mock.wait_for_key_up.return_value = None
    mock.sleep.return_value = True

    previous = board.get_controller()
    board.set_controller(mock)
    yield mock
    board.set_controller(previous)
