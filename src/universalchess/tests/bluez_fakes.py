"""Fakes for the D-Bus and GLib libraries the BLE simulators import at load.

The simulators in ``universalchess/simulators`` are standalone scripts that talk
to BlueZ over D-Bus. ``load_simulator`` loads one from its file under a private
module name with these fakes in ``sys.modules``, so the fakes never leak into
another test.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

ADAPTER_PATH = "/org/bluez/hci0"


class DBusError(Exception):
    """dbus-python's ``DBusException``, for a refused D-Bus call."""


class SimulatorDefectError(Exception):
    """A defect in code the simulator runs."""


def _passthrough_decorator(*_args, **_kwargs):
    return lambda function: function


class _DBusObject:
    def __init__(self, *_args, **_kwargs):
        pass


class BlueZ:
    """The adapter, agent manager and object manager, refusing calls while ``refusal`` is set.

    GATT application and advertisement registrations always succeed: BlueZ
    reports their outcome through the reply handler, not by raising.
    """

    def __init__(self):
        self.refusal: DBusError | None = None
        self.GetManagedObjects = lambda: {ADAPTER_PATH: {"org.bluez.GattManager1": {}}}
        self.Set = self._call
        self.Get = self._call
        self.RegisterAgent = self._call
        self.RequestDefaultAgent = self._call
        self.UnregisterAgent = self._call
        self.RegisterApplication = self._register
        self.RegisterAdvertisement = self._register

    def _call(self, *_args):
        if self.refusal is not None:
            raise self.refusal
        return True

    @staticmethod
    def _register(_path, _options, reply_handler, error_handler):
        del error_handler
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
    """Stand-ins for ``dbus`` and ``gi``, serving ``bluez`` and running ``mainloop``."""
    dbus = ModuleType("dbus")
    dbus.SystemBus = lambda: SimpleNamespace(get_object=lambda *_args: bluez)
    dbus.Interface = lambda obj, _interface: obj
    for name in ("String", "Boolean", "UInt32", "Int16", "Byte", "ObjectPath"):
        setattr(dbus, name, lambda value: value)
    dbus.Array = lambda values, **_kwargs: list(values)
    dbus.exceptions = SimpleNamespace(DBusException=DBusError)
    service = ModuleType("dbus.service")
    service.Object = _DBusObject
    service.method = _passthrough_decorator
    service.signal = _passthrough_decorator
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


def load_simulator(monkeypatch, path: Path, modules: dict[str, ModuleType]) -> ModuleType:
    """Load the simulator at ``path`` with ``modules`` faked, and signal handlers inert."""
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location(f"{path.stem}_simulator", path)
    simulator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(simulator)
    monkeypatch.setattr(
        simulator,
        "signal",
        SimpleNamespace(signal=lambda *_args: None, SIGINT=2, SIGTERM=15),
    )
    return simulator


def records_at(caplog, level: str) -> list:
    """The records logged at ``level``, such as ``"WARNING"``."""
    return [r for r in caplog.records if r.levelname == level]
