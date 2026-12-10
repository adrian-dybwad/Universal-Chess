# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the WiFi status module reads its fields and handles failing tools and subscribers.

``get_wifi_status`` runs ``ip`` and ``hostname``, reads the adapter's MAC
address from sysfs, and names the web UI's mDNS URL while the adapter has an
address. A tool that is missing, times out, or prints something
unparseable leaves its field blank with a warning; a defect raises. A defect in
a status subscriber, or in the monitor thread's loop, is logged with its
traceback.

``subprocess.run`` and the radio queries are replaced on the module; the
monitor thread is real, and each test waits on what it logs.
"""

import subprocess
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from universalchess.epaper import wifi_info
from universalchess.tests.log_records import records_carrying

IP_ADDR_OUTPUT = "3: wlan0    inet 192.168.20.111/24 brd 192.168.20.255 scope global wlan0\n"
ROUTE_OUTPUT = "default via 192.168.20.1 dev wlan0\n"
MAC_ADDRESS = "b8:27:eb:12:34:56"
EVENT_WAIT_SECONDS = 5.0
POLL_SECONDS = 0.01
# Short enough that a stop which cannot finish gives up within the test.
STOP_TIMEOUT_SECONDS = 0.05
MONITOR_THREAD_NAME = "wifi-monitor"


class _Tools:
    """``subprocess.run`` for the module: each command's output, or the error it raises."""

    def __init__(self):
        self.outputs = {
            ("ip", "-o"): IP_ADDR_OUTPUT,
            ("hostname", "-I"): "192.168.20.111\n",
            ("ip", "route"): ROUTE_OUTPUT,
        }
        self.errors: dict[tuple, BaseException] = {}

    def __call__(self, argv, **_kwargs):
        command = tuple(argv[:2])
        if command in self.errors:
            raise self.errors[command]
        return SimpleNamespace(returncode=0, stdout=self.outputs[command], stderr="")


@pytest.fixture
def tools(monkeypatch, tmp_path):
    """A connected adapter whose tools answer from ``_Tools`` and whose MAC is in tmp_path."""
    built = _Tools()
    mac_file = tmp_path / "address"
    mac_file.write_text(MAC_ADDRESS + "\n")
    monkeypatch.setattr(wifi_info.subprocess, "run", built)
    monkeypatch.setattr(wifi_info, "WLAN_MAC_ADDRESS_PATH", mac_file)
    monkeypatch.setattr(wifi_info.wifi_radio, "wifi_enabled", lambda: True)
    monkeypatch.setattr(
        wifi_info.wifi_radio,
        "link_status",
        lambda: {"connected": True, "ssid": "Home", "signal_dbm": None, "frequency": ""},
    )
    return built


def _warnings(caplog):
    return [r for r in caplog.records if r.levelname == "WARNING"]


def test_the_mac_address_is_read_from_sysfs(tools):
    """The adapter's MAC address is read from its sysfs file, upper-cased.

    Why: it was read by starting ``cat`` on every status poll (every five
    seconds while subscribed). How a regression manifests: the MAC is blank
    or not upper-cased, or a ``cat`` command reaches subprocess.run (KeyError).
    """
    del tools

    assert wifi_info.get_wifi_status()["mac_address"] == MAC_ADDRESS.upper()


def test_the_status_names_the_web_url_for_the_board_hostname(tools, monkeypatch):
    """A connected adapter's status carries ``http://<hostname>.local`` as ``web_url``.

    Why: the board's Wi-Fi screen and the web Connectivity card both show the
    address to open in a browser, and both read it from this status, so it has
    to be spelled here once. The hostname is mixed-case with a domain suffix
    because ``gethostname`` can return it that way.

    Failure: ``web_url`` is missing (KeyError), keeps the raw case or the
    ``.lan`` suffix, or names some other host.
    """
    del tools
    monkeypatch.setattr(
        "universalchess.connectivity.mdns.socket.gethostname", lambda: "DGT-Test.lan"
    )

    assert wifi_info.get_wifi_status()["web_url"] == "http://dgt-test.local"


@pytest.mark.parametrize(
    "state",
    ["not-connected", "connected-awaiting-dhcp"],
)
def test_the_status_names_no_web_url_without_an_address(tools, monkeypatch, state):
    """``web_url`` is empty whenever the adapter has no IP address.

    Why: without an address the URL cannot answer, so naming it would send the
    user to a page that does not load. ``connected-awaiting-dhcp`` is
    associated with a network while neither ``ip`` nor ``hostname -I`` reports
    an address yet.

    Failure: ``web_url`` is a ``.local`` URL in one of these states, or the key
    is missing (KeyError).
    """
    monkeypatch.setattr("universalchess.connectivity.mdns.socket.gethostname", lambda: "dgt-test")
    if state == "not-connected":
        monkeypatch.setattr(
            wifi_info.wifi_radio,
            "link_status",
            lambda: {"connected": False, "ssid": "", "signal_dbm": None, "frequency": ""},
        )
    else:
        tools.outputs[("ip", "-o")] = ""
        tools.outputs[("hostname", "-I")] = ""

    status = wifi_info.get_wifi_status()

    assert (status["ip_address"], status["web_url"]) == ("", "")


def test_a_board_without_a_wifi_adapter_has_a_blank_mac_and_no_warning(
    tools, caplog, monkeypatch, tmp_path
):
    """A missing sysfs MAC file leaves the MAC blank without logging a warning.

    Why: ``cat`` failing on a missing file was silent, and the status is
    polled every five seconds. How a regression manifests: a warning is
    logged, or reading the status raises.
    """
    del tools
    monkeypatch.setattr(wifi_info, "WLAN_MAC_ADDRESS_PATH", tmp_path / "missing")

    assert wifi_info.get_wifi_status()["mac_address"] == ""
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    ("command", "failure"),
    [
        pytest.param(("ip", "-o"), FileNotFoundError(2, "No such file or directory"), id="ip"),
        pytest.param(("ip", "route"), subprocess.TimeoutExpired("ip", 5), id="route-timeout"),
    ],
)
def test_a_network_tool_that_fails_leaves_its_field_blank_with_a_warning(
    tools, caplog, command, failure
):
    """A tool that is missing or times out leaves its field blank, logged as a warning.

    Why: the handlers were narrowed from every exception to what running a
    tool raises; this guards that those still read as a blank field. How a
    regression manifests: the error escapes, or no warning names it.
    """
    tools.errors[command] = failure
    tools.errors[("hostname", "-I")] = FileNotFoundError(2, "No such file or directory")

    status = wifi_info.get_wifi_status()

    blanked = "ip_address" if command == ("ip", "-o") else "gateway"
    assert status[blanked] == ""
    assert any(str(failure) in r.getMessage() for r in _warnings(caplog))


def test_an_unparseable_prefix_leaves_the_netmask_blank_with_a_warning(tools, caplog):
    """An ``ip`` address whose prefix is not a number blanks the netmask, with a warning.

    Why: the parse runs inside the narrowed handler; this guards that
    malformed tool output is still treated as a tool failure. How a
    regression manifests: ValueError escapes, the address is lost, or no
    warning is logged.
    """
    tools.outputs[("ip", "-o")] = "3: wlan0    inet 192.168.20.111/xx scope global wlan0\n"

    status = wifi_info.get_wifi_status()

    assert (status["ip_address"], status["netmask"]) == ("192.168.20.111", "")
    assert len(_warnings(caplog)) == 1


@pytest.mark.parametrize("command", [("ip", "-o"), ("hostname", "-I"), ("ip", "route")])
def test_a_defect_reading_the_status_raises(tools, command):
    """A failure that is not a tool failure raises out of get_wifi_status.

    Why: every handler caught every exception, so a defect read as a missing
    tool: a blank field and a one-line warning. How a regression manifests:
    get_wifi_status returns instead of raising.
    """
    # No address from ip, so the hostname fallback runs too.
    tools.outputs[("ip", "-o")] = ""
    tools.errors[command] = TypeError("defect in the tool call")

    with pytest.raises(TypeError):
        wifi_info.get_wifi_status()


def test_a_defect_toggling_the_radio_raises(monkeypatch):
    """A failure toggling the radio that is not a tool failure raises.

    Why: the handler caught every exception and reported a failed toggle, so
    a defect read like a denied sudo. How a regression manifests: enable_wifi
    returns False instead of raising.
    """
    error = TypeError("defect building the helper command")

    def defect(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(wifi_info.subprocess, "run", defect)

    with pytest.raises(TypeError):
        wifi_info.enable_wifi()


def _eventually(predicate) -> bool:
    deadline = time.monotonic() + EVENT_WAIT_SECONDS
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


@pytest.fixture
def monitored(monkeypatch):
    """Subscribe ``callback`` to a monitor whose status read is ``read``; unsubscribed after."""
    subscribed = []

    def start(callback, read):
        monkeypatch.setattr(wifi_info, "get_wifi_status", read)
        subscribed.append(callback)
        wifi_info.subscribe(callback)

    yield start
    for callback in subscribed:
        wifi_info.unsubscribe(callback)


def _unique_status():
    """A status the monitor has not seen, so it notifies whatever it cached before."""
    return {"enabled": True, "connected": True, "ssid": uuid.uuid4().hex, "ip_address": ""}


def test_a_defect_in_a_subscriber_is_logged_with_its_traceback(monitored, caplog):
    """A subscriber that raises is logged with its traceback.

    Why: it was a one-line warning. How a regression manifests: no record
    carries the error.
    """
    error = TypeError("defect redrawing the WiFi menu")
    status = _unique_status()

    def subscriber(_status):
        raise error

    monitored(subscriber, lambda: status)

    assert _eventually(lambda: records_carrying(caplog, error))
    assert len(records_carrying(caplog, error)) == 1


def test_a_defect_in_the_monitor_loop_is_logged_with_its_traceback(monitored, caplog):
    """A defect reading the status in the monitor thread is logged with its traceback.

    Why: it was one error line with no traceback. How a regression manifests:
    no record carries the error.
    """
    error = TypeError("defect in the status read")

    def read():
        raise error

    monitored(lambda _status: None, read)

    assert _eventually(lambda: records_carrying(caplog, error))


def _blocking_read(status):
    """A status read that blocks until ``release`` is set, signalling ``entered``."""
    entered = threading.Event()
    release = threading.Event()

    def read():
        entered.set()
        release.wait(EVENT_WAIT_SECONDS)
        return status

    return read, entered, release


def test_a_subscriber_leaving_during_a_notification_does_not_hide_the_next(monitored):
    """Every subscriber present when a status arrives is notified.

    Why: subscribers were notified by iterating the live list, so one that
    unsubscribed in its callback shifted the list under the loop. The read is
    held until both are subscribed, so both are present for the one
    notification the status produces. How a regression manifests: the second
    subscriber is never called.
    """
    read, _entered, release = _blocking_read(_unique_status())
    received = []

    def leaves(_status):
        wifi_info.unsubscribe(leaves)

    monitored(leaves, read)
    monitored(received.append, read)
    release.set()

    assert _eventually(lambda: received)


def _monitor_threads() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == MONITOR_THREAD_NAME and t.is_alive()}


def test_subscribing_after_a_stop_that_timed_out_leaves_one_monitor(monitored, monkeypatch):
    """A monitor whose stop timed out still stops once it is free to.

    Why: the stop signal was one shared event and a running flag, and
    subscribing again cleared the one and set the other, so a monitor that had
    not finished stopping carried on beside the new one, each notifying every
    subscriber. The first monitor is held inside its read until the second has
    started, which is the overlap the timed-out stop leaves. How a regression
    manifests: two monitor threads are still alive after the read is released.
    """
    monkeypatch.setattr(wifi_info, "MONITOR_STOP_TIMEOUT_SECONDS", STOP_TIMEOUT_SECONDS)
    before = _monitor_threads()
    read, entered, release = _blocking_read(_unique_status())

    def first(_status):
        return None

    monitored(first, read)
    assert entered.wait(EVENT_WAIT_SECONDS)
    wifi_info.unsubscribe(first)
    monitored(lambda _status: None, read)
    release.set()

    assert _eventually(lambda: len(_monitor_threads() - before) == 1)
