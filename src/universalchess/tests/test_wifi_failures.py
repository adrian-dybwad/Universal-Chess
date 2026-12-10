# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Wi-Fi operations handle a failing system tool, and a defect.

Why these tests exist
---------------------
Every call to ``iwgetid``, ``iw``, ``nmcli`` and the ``uc-wifi-admin`` helper
caught ``Exception``, so a defect read as a missing or refused tool: an empty
network list, no saved networks, or "Connection failed", with one log line and
no traceback. A scan or connect that timed out or was refused was logged as an
error, though each is an ordinary condition the caller already shows.

A tool that is refused or times out is now a warning, and the operation
returns what it returns for any failed tool. A defect raises: the board's menu
action boundary and the web app's error handler log it with its traceback.

``subprocess.run`` is replaced on the module: the tools are the boundary.
"""

import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from universalchess.connectivity import wifi

SSID = "Home"
PASSPHRASE = "correct horse"
SECRETS_ERROR = "Error: Secrets were required, but not provided."
FAILED_EXIT_CODE = 4
HELPER_PREFIX = ["sudo", "-n", wifi.WIFI_ADMIN]
TOOL_FAILURES = [
    pytest.param(PermissionError(13, "Permission denied"), id="refused"),
    pytest.param(subprocess.TimeoutExpired("tool", 5), id="timeout"),
]


def _command(argv: list[str]) -> str:
    """Name a call: the helper's verb, nmcli's field list, or the tool's name."""
    if argv[: len(HELPER_PREFIX)] == HELPER_PREFIX:
        return argv[len(HELPER_PREFIX)]
    if argv[0] == "nmcli":
        return f"nmcli {argv[3]}"
    return Path(argv[0]).name


class _Tools:
    """``subprocess.run`` for the module: each command's output, exit, or the error it raises."""

    def __init__(self) -> None:
        self.outputs: dict[str, str] = {}
        self.failed_exits: dict[str, str] = {}
        self.errors: dict[str, BaseException] = {}

    def __call__(self, argv, **_kwargs):
        command = _command(argv)
        if command in self.errors:
            raise self.errors[command]
        if command in self.failed_exits:
            return SimpleNamespace(
                returncode=FAILED_EXIT_CODE, stdout="", stderr=self.failed_exits[command]
            )
        return SimpleNamespace(returncode=0, stdout=self.outputs.get(command, ""), stderr="")


def _connect_failed(failure: BaseException) -> tuple[bool, str]:
    if isinstance(failure, subprocess.TimeoutExpired):
        return False, "Connection timed out"
    return False, "Connection failed"


@dataclass(frozen=True)
class _Scenario:
    failing: str
    call: Callable[[], object]
    expected: Callable[[BaseException], object]
    outputs: dict[str, str] = field(default_factory=dict)
    failed_exits: dict[str, str] = field(default_factory=dict)
    errors: dict[str, BaseException] = field(default_factory=dict)
    # A connect that falls back to WPA2-PSK first logs the failed auto connect.
    warning_count: int = 1


NMCLI_ABSENT = FileNotFoundError(2, "No such file or directory: 'nmcli'")

SCENARIOS = [
    pytest.param(
        _Scenario("scan", wifi.scan_networks, lambda _failure: []),
        id="scan",
    ),
    pytest.param(
        _Scenario("iwgetid", wifi.get_active_ssid, lambda _failure: None),
        id="active-ssid-iwgetid",
    ),
    # iwgetid answers with no SSID, so iw is asked.
    pytest.param(
        _Scenario("iw", wifi.get_active_ssid, lambda _failure: None),
        id="active-ssid-iw",
    ),
    pytest.param(
        _Scenario("nmcli NAME,TYPE", wifi.list_saved_networks, lambda _failure: []),
        id="saved-networks",
    ),
    pytest.param(
        _Scenario(
            "saved",
            wifi.list_saved_networks,
            lambda _failure: [],
            errors={"nmcli NAME,TYPE": NMCLI_ABSENT},
        ),
        id="saved-networks-netplan",
    ),
    pytest.param(
        _Scenario("nmcli UUID,NAME,TYPE", lambda: wifi.remove_profiles(SSID), lambda _failure: 0),
        id="list-profiles",
    ),
    pytest.param(
        _Scenario(
            "forget",
            lambda: wifi.remove_profiles(SSID),
            lambda _failure: 0,
            outputs={"nmcli UUID,NAME,TYPE": f"31d389fa:{SSID}:802-11-wireless\n"},
        ),
        id="delete-profile",
    ),
    pytest.param(
        _Scenario(
            "forget-ssid",
            lambda: wifi.forget_network(SSID),
            lambda _failure: False,
            errors={"nmcli UUID,NAME,TYPE": NMCLI_ABSENT},
        ),
        id="forget-netplan",
    ),
    pytest.param(
        _Scenario("connect", lambda: wifi.connect_network(SSID, PASSPHRASE), _connect_failed),
        id="connect",
    ),
    pytest.param(
        _Scenario(
            "connect-wpa2",
            lambda: wifi.connect_network(SSID, PASSPHRASE),
            _connect_failed,
            outputs={"nmcli SSID": f"{SSID}\n"},
            failed_exits={"connect": SECRETS_ERROR},
            warning_count=2,
        ),
        id="connect-wpa2-fallback",
    ),
]


@pytest.fixture
def tools(monkeypatch) -> _Tools:
    built = _Tools()
    monkeypatch.setattr(wifi.subprocess, "run", built)
    return built


def _arrange(tools: _Tools, scenario: _Scenario, failure: BaseException) -> None:
    tools.outputs.update(scenario.outputs)
    tools.failed_exits.update(scenario.failed_exits)
    tools.errors.update(scenario.errors)
    tools.errors[scenario.failing] = failure


def _wifi_records(caplog, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == wifi.__name__ and r.levelno == level]


@pytest.mark.parametrize("failure", TOOL_FAILURES)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_tool_that_fails_is_a_warning_and_the_operation_reports_failure(
    tools, caplog, scenario, failure
):
    """A refused or timed-out tool gives the operation's failure result and warnings only.

    How a regression manifests: the error escapes, the result differs, a
    record is logged at error, or the number of warnings changes.
    """
    caplog.set_level(logging.DEBUG, logger=wifi.__name__)
    _arrange(tools, scenario, failure)

    assert scenario.call() == scenario.expected(failure)

    assert _wifi_records(caplog, logging.ERROR) == []
    assert len(_wifi_records(caplog, logging.WARNING)) == scenario.warning_count


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_defect_calling_a_tool_raises(tools, scenario):
    """A failure that is not a tool failure raises out of the operation.

    How a regression manifests: the operation returns its failure result, so
    the defect reads as a refused tool.
    """
    defect = TypeError("defect in the tool call")
    _arrange(tools, scenario, defect)

    with pytest.raises(TypeError) as raised:
        scenario.call()

    assert raised.value is defect
