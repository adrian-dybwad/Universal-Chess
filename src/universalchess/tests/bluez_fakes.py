# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fakes for the D-Bus and GLib libraries the BLE code imports at load.

The simulators in ``universalchess/simulators`` and the board's BLE manager talk
to BlueZ over D-Bus. ``load_from_file`` loads one from its file under a private
module name with these fakes in ``sys.modules``, so the fakes never leak into
another test. The session-wide stubs in ``conftest.py`` cannot serve here:
classes derived from a ``MagicMock`` are mocks themselves, and an ``except``
naming one raises ``TypeError``.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

ADAPTER_PATH = "/org/bluez/hci0"


class DBusError(Exception):
    """dbus-python's ``DBusException``, for a refused D-Bus call."""

    def get_dbus_name(self) -> str:
        """The D-Bus error name, which these fakes take as their message."""
        return str(self.args[0]) if self.args else ""


class SimulatorDefectError(Exception):
    """A defect in code the simulator runs."""


def _passthrough_decorator(*_args, **_kwargs):
    return lambda function: function


def _recording_signal(*_args, **_kwargs):
    """``dbus.service.signal``: emitting appends ``(object, name, args)`` to ``bus.signals``."""

    def decorate(function):
        def emit(self, *args):
            function(self, *args)
            bus = getattr(self, "_exported_on", None)
            if bus is not None:
                bus.signals.append((self, function.__name__, args))

        return emit

    return decorate


class _DBusObject:
    """``dbus.service.Object``, exporting itself on ``conn`` at ``object_path`` as D-Bus does."""

    def __init__(self, conn=None, object_path=None, *_args, **_kwargs):
        if conn is not None and object_path is not None:
            conn.exported[str(object_path)] = self
            self._exported_on = conn


class BlueZ:
    """The adapter, agent manager and object manager, refusing calls while ``refusal`` is set.

    GATT application and advertisement registrations always succeed: BlueZ
    reports their outcome through the reply handler, not by raising. The paths
    of the agents and advertisements registered are kept, as BlueZ knows them.
    """

    def __init__(self):
        self.refusal: DBusError | None = None
        self.agent_paths: list[str] = []
        self.advertisement_paths: list[str] = []
        self.GetManagedObjects = lambda: {ADAPTER_PATH: {"org.bluez.GattManager1": {}}}
        self.Set = self._call
        self.Get = self._call
        self.RegisterAgent = self._register_agent
        self.RequestDefaultAgent = self._call
        self.UnregisterAgent = self._call
        self.RegisterApplication = self._register_application
        self.RegisterAdvertisement = self._register_advertisement
        self.UnregisterAdvertisement = self._call

    def _call(self, *_args, **_kwargs):
        if self.refusal is not None:
            raise self.refusal
        return True

    def _register_agent(self, path, capability):
        self._call(path, capability)
        self.agent_paths.append(str(path))

    @staticmethod
    def _register_application(_path, _options, reply_handler, error_handler):
        del error_handler
        reply_handler()

    def _register_advertisement(self, path, _options, reply_handler, error_handler):
        del error_handler
        self.advertisement_paths.append(str(path))
        reply_handler()


class MainLoop:
    """GLib main loop whose ``run`` returns at once, or raises ``error`` when set."""

    def __init__(self):
        self.error: BaseException | None = None

    def run(self):
        if self.error is not None:
            raise self.error

    def quit(self):
        pass

    @staticmethod
    def get_context():
        return SimpleNamespace(pending=lambda: False, iteration=lambda _may_block: False)


def dbus_modules(bluez: BlueZ, mainloop: MainLoop) -> dict[str, ModuleType]:
    """Stand-ins for ``dbus`` and ``gi``, serving ``bluez`` and running ``mainloop``.

    ``SystemBus()`` returns one bus, whose ``exported`` maps each object path to
    the object exported there and whose ``signals`` lists every signal an
    exported object emitted, in order.
    """
    dbus = ModuleType("dbus")
    bus = SimpleNamespace(
        get_object=lambda *_args: bluez,
        add_signal_receiver=lambda *_args, **_kwargs: None,
        exported={},
        signals=[],
    )
    dbus.SystemBus = lambda **_kwargs: bus
    dbus.Interface = lambda obj, _interface: obj
    for name in ("String", "Boolean", "UInt32", "Int16", "Byte", "ObjectPath"):
        setattr(dbus, name, lambda value: value)
    dbus.Array = lambda values, **_kwargs: list(values)
    dbus.Dictionary = lambda values, **_kwargs: dict(values)
    dbus.DBusException = DBusError
    dbus.exceptions = SimpleNamespace(DBusException=DBusError)
    service = ModuleType("dbus.service")
    service.Object = _DBusObject
    service.method = _passthrough_decorator
    service.signal = _recording_signal
    dbus.service = service
    dbus_mainloop = ModuleType("dbus.mainloop")
    glib = ModuleType("dbus.mainloop.glib")
    glib.DBusGMainLoop = lambda **_kwargs: None
    dbus_mainloop.glib = glib
    dbus.mainloop = dbus_mainloop

    repository = ModuleType("gi.repository")
    repository.GLib = SimpleNamespace(MainLoop=lambda: mainloop)
    gi = ModuleType("gi")
    gi.repository = repository

    return {
        "dbus": dbus,
        "dbus.service": service,
        "dbus.mainloop": dbus_mainloop,
        "dbus.mainloop.glib": glib,
        "gi": gi,
        "gi.repository": repository,
    }


def load_from_file(monkeypatch, path: Path, modules: dict[str, ModuleType]) -> ModuleType:
    """Load the module at ``path`` under a private name, with ``modules`` faked."""
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location(f"{path.stem}_over_fakes", path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def load_simulator(monkeypatch, path: Path, modules: dict[str, ModuleType]) -> ModuleType:
    """Load the simulator at ``path`` with ``modules`` faked, and signal handlers inert."""
    simulator = load_from_file(monkeypatch, path, modules)
    monkeypatch.setattr(
        simulator,
        "signal",
        SimpleNamespace(signal=lambda *_args: None, SIGINT=2, SIGTERM=15),
    )
    return simulator


def records_at(caplog, level: str) -> list:
    """The records logged at ``level``, such as ``"WARNING"``."""
    return [r for r in caplog.records if r.levelname == level]
