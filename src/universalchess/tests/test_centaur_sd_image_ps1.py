# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Source contract for tools/centaur-import/make-centaur-image.ps1.

The Windows imager cannot be driven end-to-end here (raw PhysicalDrive
access needs elevated PowerShell on Windows), so these tests pin the
path-resolution contract that issue #7 proved was broken: a relative
``-Output`` must be turned into a PowerShell-location absolute path
before any imaging dispatch, because elevated sessions often have
``[IO.Directory]::GetCurrentDirectory()`` at ``C:\\Windows\\System32``
while ``$PWD`` is the user's Downloads folder.
"""

from pathlib import Path

_SCRIPT = (
    Path(__file__).resolve().parents[3] / "tools" / "centaur-import" / "make-centaur-image.ps1"
)

_RESOLVER = (
    "$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)"
)


def test_output_path_resolved_via_powershell_location_before_imaging():
    """Relative -Output must follow $PWD, not the .NET process cwd.

    Why this exists: with Administrator PowerShell, FileStream wrote
    centaur-sd.img.gz under System32 while Get-Item looked under Downloads
    (GitHub issue #7). Resolving with GetUnresolvedProviderPathFromPSPath
    once, before imaging dispatch, keeps every write path on the caller's
    location.

    How a regression manifests: the resolver call disappears or moves after
    ``$produced = @()``, so an elevated relative Output lands in System32
    again and the script fails on Get-Item.
    """
    text = _SCRIPT.read_text(encoding="utf-8")
    assert _RESOLVER in text

    resolve_at = text.index(_RESOLVER)
    assert_admin_call = text.index("\nAssert-Administrator\n")
    imaging_dispatch = text.index("$produced = @()")
    assert assert_admin_call < resolve_at < imaging_dispatch


def test_output_resolution_assigns_script_level_output_not_pack_local_only():
    """AllLinux and single-partition paths also write through $Output.

    Why this exists: resolving only a function-local ``$outPath`` inside
    Pack-RootAndDataBundle would leave Read-PartitionToGzip callers (one
    ext partition, or -AllLinux) broken the same way.

    How a regression manifests: only ``$outPath = ...GetUnresolved...``
    appears inside the pack helper; script-level ``$Output`` stays relative
    and single-partition imaging still writes to System32.
    """
    text = _SCRIPT.read_text(encoding="utf-8")
    assert _RESOLVER in text
    assert (
        "$outPath = $ExecutionContext.SessionState.Path."
        "GetUnresolvedProviderPathFromPSPath($outPath)"
    ) not in text
