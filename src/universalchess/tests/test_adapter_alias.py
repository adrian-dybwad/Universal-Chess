# Tests for Bluetooth adapter alias derivation
#
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Unit tests for :mod:`universalchess.managers.adapter_alias`.

These guard the branded-alias contract: the alias must be ``Universal Chess ``
plus the device-unique MAC tail, and malformed MACs must yield ``None`` (so
callers fall back to their prior identity) rather than a fabricated, meaningless
name.
"""

import logging
import unittest

from universalchess.managers.adapter_alias import (
    derive_adapter_alias,
    resolve_adapter_alias,
)
from universalchess.managers.bluez_pairing import BluezUnavailableError
from universalchess.tests.log_records import records_carrying

_LOG = logging.getLogger("test_adapter_alias")


class TestDeriveAdapterAlias(unittest.TestCase):
    def test_uses_last_two_octets_uppercase_without_separators(self):
        # The canonical case: a Raspberry Pi MAC (B8:27:EB OUI) must yield
        # "Universal Chess " + the last two octets, uppercase, no colons. A
        # regression that took the wrong octets or kept separators would change
        # the branded name every board advertises.
        assert derive_adapter_alias("B8:27:EB:21:D2:51") == "Universal Chess D251"

    def test_lowercase_mac_is_normalised_to_uppercase(self):
        # BlueZ reports uppercase, but a lowercase MAC from any source must
        # still produce the same uppercase alias so the name is stable
        # regardless of input casing.
        assert derive_adapter_alias("b8:27:eb:aa:bb:cc") == "Universal Chess BBCC"

    def test_empty_mac_returns_none(self):
        # No MAC (adapter absent / unread) must return None so the caller keeps
        # its existing identity instead of advertising a bare "Universal Chess ".
        assert derive_adapter_alias("") is None

    def test_malformed_mac_returns_none(self):
        # A non-MAC string must not be coerced into an alias; returning None
        # (not a fabricated value) is what lets callers fall back safely.
        assert derive_adapter_alias("not-a-mac") is None

    def test_too_few_octets_returns_none(self):
        # Fewer than two octets cannot form the device-unique tail; this must
        # be rejected rather than padded or partially used.
        assert derive_adapter_alias("51") is None

    def test_non_hex_octet_returns_none(self):
        # An octet with non-hex characters (right shape, wrong content) must be
        # rejected; a lax parser would emit a garbage alias.
        assert derive_adapter_alias("B8:27:EB:21:D2:ZZ") is None


class _FakeManager:
    """Stand-in exposing only ``get_adapter_info`` for resolution tests."""

    def __init__(self, info):
        self._info = info

    def get_adapter_info(self):
        return self._info


class TestResolveAdapterAlias(unittest.TestCase):
    def test_resolves_alias_from_manager_address(self):
        # resolve_adapter_alias must read the MAC from the injected manager and
        # run it through the same derivation, so board wiring gets the branded
        # alias without touching D-Bus in the test.
        manager = _FakeManager({"address": "B8:27:EB:21:D2:51", "name": "x"})
        assert resolve_adapter_alias(manager=manager) == "Universal Chess D251"

    def test_returns_none_when_address_missing(self):
        # An adapter with no address (BlueZ unreachable/absent) must yield None
        # so the caller keeps its prior identity rather than crashing.
        assert resolve_adapter_alias(manager=_FakeManager({"address": ""})) is None


class _RaisingManager:
    """Stand-in whose adapter read raises ``error``."""

    def __init__(self, error):
        self._error = error

    def get_adapter_info(self):
        raise self._error


class _AliasDefectError(Exception):
    """A defect in the adapter read, distinct from BlueZ not answering."""


def test_unreachable_bluez_falls_back_with_a_warning_and_no_traceback(caplog):
    # Why: at boot bluetoothd may not answer yet, an expected condition; the
    # board keeps its device name as the alias. Manifests as None not returned
    # (bring-up stops), or the outage logged with a traceback as if a defect.
    error = BluezUnavailableError("org.freedesktop.DBus.Error.ServiceUnknown")

    with caplog.at_level(logging.WARNING):
        assert resolve_adapter_alias(manager=_RaisingManager(error), log=_LOG) is None

    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert records_carrying(caplog, error) == []


def test_a_defect_reading_the_adapter_falls_back_and_is_logged_with_its_traceback(caplog):
    # Why: Bluetooth bring-up follows, so a defect here must not stop it, but it
    # is a bug and must be findable. It was one warning line like an outage,
    # and nothing at all when no logger was passed. Manifests as the defect
    # raising out of startup, or no record carrying its traceback.
    error = _AliasDefectError("bug")

    with caplog.at_level(logging.WARNING):
        assert resolve_adapter_alias(manager=_RaisingManager(error)) is None

    assert len(records_carrying(caplog, error)) == 1


if __name__ == "__main__":
    unittest.main()
