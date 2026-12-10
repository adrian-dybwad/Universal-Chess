# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the plugin discovery shared by the coach and agent registries.

Why these tests exist
---------------------
Discovery runs plugin code it does not control: every built-in module, every
user ``*.py`` file, and every plugin constructor. Any of them can raise anything,
so discovery is the boundary that keeps one broken plugin from removing the
rest -- and the only place the plugin's author can learn why it failed. These
tests pin both halves: the other plugins still register, and the failure is
logged once with its traceback (a one-line warning gives a user plugin's author
no file or line to fix).
"""

import importlib
import logging
import textwrap
from dataclasses import dataclass, field

import pytest

from universalchess.tests.log_records import records_carrying
from universalchess.utils.plugin_discovery import PluginKind, discover_plugins

_LOG = logging.getLogger("fakes")

_PACKAGE_INIT = """
class Plugin:
    id = ""


class AbstractPlugin(Plugin):
    pass


FAILURE = RuntimeError("plugin defect")
"""

# Every scenario ships one healthy plugin from each source, so a failure that
# stops discovery early (or drops the wrong plugin) changes the registered ids.
_GOOD_BUILTIN = "class Good(Plugin):\n    id = 'good'\n"
_GOOD_USER = "class UserGood(Plugin):\n    id = 'user_good'\n"
_RAISES_ON_IMPORT = "raise FAILURE\n"
_RAISES_ON_CONSTRUCTION = (
    "class Angry(Plugin):\n    id = 'angry'\n\n    def __init__(self):\n        raise FAILURE\n"
)
_NO_ID = "class Nameless(Plugin):\n    pass\n"


@dataclass(frozen=True)
class _Scenario:
    builtin_files: dict[str, str] = field(default_factory=dict)
    user_files: dict[str, str] = field(default_factory=dict)
    # Text the logged message must contain so the reader can find the plugin.
    names: str = ""


_FAILURES = {
    "built-in module raises on import": _Scenario(
        builtin_files={"broken.py": _RAISES_ON_IMPORT}, names="broken"
    ),
    "user file raises on load": _Scenario(
        user_files={"broken.py": _RAISES_ON_IMPORT}, names="broken.py"
    ),
    "built-in constructor raises": _Scenario(
        builtin_files={"angry.py": _RAISES_ON_CONSTRUCTION}, names="Angry"
    ),
    "user constructor raises": _Scenario(
        user_files={"angry.py": _RAISES_ON_CONSTRUCTION}, names="Angry"
    ),
}


def _plugin_package(tmp_path, monkeypatch, builtin_files: dict[str, str]):
    """Create and import a uniquely named built-in package holding ``builtin_files``."""
    name = f"fake_plugins_{tmp_path.name.replace('-', '_')}"
    package_dir = tmp_path / "src" / name
    package_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text(textwrap.dedent(_PACKAGE_INIT))
    for filename, body in {"good.py": _GOOD_BUILTIN, **builtin_files}.items():
        (package_dir / filename).write_text(f"from {name} import *\n{body}")
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    return importlib.import_module(name)


def _user_dir(tmp_path, package_name: str, user_files: dict[str, str]) -> str:
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    for filename, body in {"user_good.py": _GOOD_USER, **user_files}.items():
        (user_dir / filename).write_text(f"from {package_name} import *\n{body}")
    return str(user_dir)


def _kind(package) -> PluginKind:
    return PluginKind(
        base=package.Plugin,
        excluded=(package.Plugin, package.AbstractPlugin),
        builtin_package=package,
        user_module_prefix=f"{package.__name__}_user_",
        label="[Fakes]",
    )


def _discover(tmp_path, monkeypatch, scenario: _Scenario):
    package = _plugin_package(tmp_path, monkeypatch, scenario.builtin_files)
    user_dir = _user_dir(tmp_path, package.__name__, scenario.user_files)
    return package, discover_plugins(_kind(package), user_dir=user_dir, log=_LOG)


@pytest.mark.parametrize("scenario", _FAILURES.values(), ids=_FAILURES.keys())
def test_a_failing_plugin_is_logged_with_its_traceback_and_the_rest_register(
    tmp_path, monkeypatch, caplog, scenario
):
    # Regression: each failure was logged as a one-line warning holding only the
    # exception's text, so no record carries the error and the count below is 0.
    # A boundary that stopped catching would instead raise out of discovery, and
    # one that skipped too much would drop "good" or "user_good" from the ids.
    caplog.set_level(logging.DEBUG)

    package, plugins = _discover(tmp_path, monkeypatch, scenario)

    assert sorted(plugins) == ["good", "user_good"]
    carrying = records_carrying(caplog, package.FAILURE)
    assert len(carrying) == 1
    assert carrying[0].levelno == logging.ERROR
    assert carrying[0].getMessage().startswith("[Fakes] ")
    assert scenario.names in carrying[0].getMessage()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == carrying


def test_a_plugin_without_an_id_is_skipped_with_a_warning(tmp_path, monkeypatch, caplog):
    # A missing id is a plugin authoring mistake with no exception behind it, so it
    # stays a warning naming the class. Fails if the class registers under "" (the
    # ids gain an empty key) or if the skip goes unlogged (no warning record).
    caplog.set_level(logging.DEBUG)

    _, plugins = _discover(tmp_path, monkeypatch, _Scenario(user_files={"nameless.py": _NO_ID}))

    assert sorted(plugins) == ["good", "user_good"]
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelno, r.exc_info) for r in warnings] == [(logging.WARNING, None)]
    assert "Nameless" in warnings[0].getMessage()


def test_framework_classes_and_a_missing_user_directory_register_nothing(tmp_path, monkeypatch):
    # The excluded framework classes are importable from every plugin module, and
    # a user directory that does not exist is the default on a fresh device. Fails
    # if either produces an entry (an extra id) or raises.
    package = _plugin_package(tmp_path, monkeypatch, {})

    plugins = discover_plugins(_kind(package), user_dir=str(tmp_path / "absent"), log=_LOG)

    assert sorted(plugins) == ["good"]
