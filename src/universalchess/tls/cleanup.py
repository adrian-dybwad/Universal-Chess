"""Per-platform instructions to list and remove trusted root certificates.

Deleting the old CA on the device does not remove it from the phones and
computers that installed it. ``build_cleanup_guides`` returns, for every
platform the install page covers, three groups of steps:

  * list   -- read-only: show every locally added root, so users can find the
              device's old root or any other root they do not want;
  * remove -- remove the device's old root, targeted by fingerprint;
  * verify -- read-only: confirm the root is gone.

Commands are copied into terminals, often with admin rights. Only validated
hex fingerprints are ever interpolated into them; the root's common name is
read from a file on the device and appears in descriptions only (templates
HTML-escape it). When no fingerprint is known, remove and verify steps carry
instructions but no command, rather than a placeholder that could fail
confusingly or match the wrong certificate.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from .legacy import LegacyCaRecord, colon_fingerprint


class Platform(StrEnum):
    """Install-page platform tabs; values match the tabs' data-platform."""

    IOS = "ios"
    ANDROID = "android"
    MAC = "mac"
    WIN = "win"
    LINUX = "linux"


@dataclass(frozen=True)
class CleanupStep:
    description: str
    command: str | None = None


@dataclass(frozen=True)
class PlatformGuide:
    platform: Platform
    label: str
    list_steps: tuple[CleanupStep, ...]
    remove_steps: tuple[CleanupStep, ...]
    verify_steps: tuple[CleanupStep, ...]


@dataclass(frozen=True)
class _Target:
    """The validated identity of the root to remove, as each tool needs it."""

    name: str
    sha1_upper: str | None
    sha256_colons: str | None


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_SHA1_HEX = re.compile(r"[0-9a-f]{40}")

_DEBIAN_ANCHORS = "/usr/local/share/ca-certificates/*.crt /usr/local/share/ca-certificates/*/*.crt"
_FEDORA_ANCHORS = "/etc/pki/ca-trust/source/anchors/*"
_NSS_DB = "sql:$HOME/.pki/nssdb"
_MAC_KEYCHAINS = (
    ("your login keychain", "~/Library/Keychains/login.keychain-db", ""),
    (
        "the System keychain (where mkcert -install puts roots)",
        "/Library/Keychains/System.keychain",
        "sudo ",
    ),
)
_WIN_STORES = ("Cert:\\LocalMachine\\Root", "Cert:\\CurrentUser\\Root")

_FIREFOX_LIST = CleanupStep(
    "Firefox keeps its own list: Settings > Privacy & Security > Certificates > "
    "View Certificates > Authorities. Roots you imported show "
    '"Software Security Device"; built-in roots show "Builtin Object Token".'
)


def build_cleanup_guides(record: LegacyCaRecord | None) -> dict[Platform, PlatformGuide]:
    """Return a guide for every platform.

    Raises:
        ValueError: if the record carries a fingerprint that is not exactly
            the right length of hex; fingerprints are the only record values
            placed into commands, so they are validated here.
    """
    target = _target_for(record)
    return {platform: _BUILDERS[platform](target) for platform in Platform}


def _target_for(record: LegacyCaRecord | None) -> _Target | None:
    if record is None:
        return None
    sha256 = _validated(record.sha256, _SHA256_HEX, "SHA-256")
    sha1 = _validated(record.sha1, _SHA1_HEX, "SHA-1")
    return _Target(
        name=f'the root "{record.common_name}"' if record.common_name else "the old root",
        sha1_upper=sha1.upper() if sha1 else None,
        sha256_colons=colon_fingerprint(sha256) if sha256 else None,
    )


def _validated(value: str | None, pattern: re.Pattern[str], label: str) -> str | None:
    if value is None:
        return None
    if not pattern.fullmatch(value.lower()):
        raise ValueError(f"malformed {label} fingerprint: {value!r}")
    return value.lower()


def _identity(target: _Target) -> str:
    if target.sha256_colons:
        return f"{target.name} (SHA-256 {target.sha256_colons})"
    return f"{target.name} (its fingerprint could not be read; match it by name)"


def _no_fingerprint_remove(where: str) -> tuple[CleanupStep, ...]:
    return (
        CleanupStep(
            f"Use the list above to find the root you want to remove, then remove it in {where}."
        ),
    )


# -- iOS ------------------------------------------------------------------


def _ios(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "Settings > General > About > Certificate Trust Settings lists every "
            "root you installed that has full trust."
        ),
        CleanupStep(
            "Settings > General > VPN & Device Management lists installed profiles, "
            "including certificate profiles."
        ),
    )
    if target is None:
        remove_steps = (
            CleanupStep(
                "In Settings > General > VPN & Device Management, open the profile for a "
                "certificate you no longer want and tap Remove Profile."
            ),
        )
    else:
        remove_steps = (
            CleanupStep(
                "In Settings > General > VPN & Device Management, open the profile "
                f"containing {_identity(target)} and tap Remove Profile."
            ),
        )
    verify_steps = (CleanupStep("Certificate Trust Settings no longer lists the root."),)
    return PlatformGuide(Platform.IOS, "iOS", list_steps, remove_steps, verify_steps)


# -- Android --------------------------------------------------------------


def _android(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "Settings > Security & privacy > More security settings > Encryption & "
            "credentials > Trusted credentials, then the User tab, lists roots you "
            "installed. Menu names vary by manufacturer; search Settings for "
            '"Trusted credentials".'
        ),
    )
    if target is None:
        remove_steps = (
            CleanupStep(
                "In Trusted credentials > User, tap a root you no longer want and choose Remove."
            ),
        )
    else:
        remove_steps = (
            CleanupStep(
                f"In Trusted credentials > User, tap {_identity(target)} and choose Remove."
            ),
        )
    verify_steps = (CleanupStep("The User tab of Trusted credentials no longer lists the root."),)
    return PlatformGuide(Platform.ANDROID, "Android", list_steps, remove_steps, verify_steps)


# -- macOS ----------------------------------------------------------------


def _mac(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "Roots you trusted yourself (Keychain Access, or the install page's command):",
            "security dump-trust-settings",
        ),
        CleanupStep(
            "Roots trusted for every user on this Mac, such as those added by mkcert -install:",
            "sudo security dump-trust-settings -d",
        ),
        *(
            CleanupStep(
                f"Name and SHA-1 fingerprint of every certificate in {label}:",
                f"security find-certificate -a -Z {path} | grep -E 'SHA-1 hash|\"labl\"'",
            )
            for label, path, _ in _MAC_KEYCHAINS
        ),
        _FIREFOX_LIST,
    )
    firefox_remove = CleanupStep(
        "Firefox: in the Authorities list, select "
        + (_identity(target) if target else "the root")
        + " and click Delete or Distrust."
    )
    if target is None or target.sha1_upper is None:
        remove_steps = (*_no_fingerprint_remove("Keychain Access"), firefox_remove)
        verify_steps: tuple[CleanupStep, ...] = ()
    else:
        sha1 = target.sha1_upper
        remove_steps = (
            *(
                CleanupStep(
                    f"Remove {_identity(target)} and its trust setting from {label} "
                    '("could not be found" means it was not there):',
                    f"{sudo}security delete-certificate -t -Z {sha1} {path}",
                )
                for label, path, sudo in _MAC_KEYCHAINS
            ),
            firefox_remove,
        )
        keychains = " ".join(path for _, path, _ in _MAC_KEYCHAINS)
        verify_steps = (
            CleanupStep(
                "Prints nothing once the root is gone from both keychains:",
                f"security find-certificate -a -Z {keychains} | grep {sha1}",
            ),
        )
    return PlatformGuide(Platform.MAC, "macOS", list_steps, remove_steps, verify_steps)


# -- Windows --------------------------------------------------------------


def _win(target: _Target | None) -> PlatformGuide:
    stores = ", ".join(_WIN_STORES)
    list_steps = (
        CleanupStep(
            "In PowerShell, list every self-signed root, newest first. Windows also "
            "adds Microsoft-trusted roots automatically, so a recent date alone does "
            "not mean you added it:",
            f"Get-ChildItem {stores} | Where-Object {{ $_.Subject -eq $_.Issuer }} | "
            "Sort-Object NotBefore -Descending | "
            "Format-Table NotBefore, Thumbprint, Subject, PSParentPath -AutoSize -Wrap",
        ),
        _FIREFOX_LIST,
    )
    firefox_remove = CleanupStep(
        "Firefox: in the Authorities list, select "
        + (_identity(target) if target else "the root")
        + " and click Delete or Distrust."
    )
    if target is None or target.sha1_upper is None:
        remove_steps = (*_no_fingerprint_remove("certlm.msc and certmgr.msc"), firefox_remove)
        verify_steps: tuple[CleanupStep, ...] = ()
    else:
        sha1 = target.sha1_upper
        remove_steps = (
            *(
                CleanupStep(
                    f"In PowerShell run as Administrator, remove {_identity(target)} from "
                    f'{store} ("Cannot find path" means it was not there):',
                    f"Remove-Item {store}\\{sha1}",
                )
                for store in _WIN_STORES
            ),
            firefox_remove,
        )
        verify_steps = (
            CleanupStep(
                "Prints nothing once the root is gone from both stores:",
                f"Get-ChildItem {stores} | Where-Object Thumbprint -eq '{sha1}'",
            ),
        )
    return PlatformGuide(Platform.WIN, "Windows", list_steps, remove_steps, verify_steps)


# -- Linux ----------------------------------------------------------------


def _fingerprint_loop(globs: str, action: str) -> str:
    return f'for f in {globs}; do [ -f "$f" ] && {action}; done'


def _linux(target: _Target | None) -> PlatformGuide:
    show = 'echo "$f" && openssl x509 -in "$f" -noout -subject -fingerprint -sha256'
    list_steps = (
        CleanupStep(
            "Debian / Ubuntu: roots added locally:", _fingerprint_loop(_DEBIAN_ANCHORS, show)
        ),
        CleanupStep(
            "Fedora / RHEL: roots added locally:", _fingerprint_loop(_FEDORA_ANCHORS, show)
        ),
        CleanupStep(
            "Chrome and Chromium keep their own store (certutil is in libnss3-tools or nss-tools):",
            f"certutil -L -d {_NSS_DB}",
        ),
        _FIREFOX_LIST,
    )
    nss_remove = CleanupStep(
        "Chrome / Chromium: find the root's nickname in the certutil list, then run "
        f'certutil -D -d {_NSS_DB} -n "<nickname>", or remove it under '
        "Settings > Privacy and security > Security > Manage certificates."
    )
    firefox_remove = CleanupStep(
        "Firefox: in the Authorities list, select "
        + (_identity(target) if target else "the root")
        + " and click Delete or Distrust."
    )
    if target is None or target.sha256_colons is None:
        remove_steps = (
            *_no_fingerprint_remove("the anchors directory, then rebuild the store"),
            nss_remove,
            firefox_remove,
        )
        verify_steps: tuple[CleanupStep, ...] = ()
    else:
        match = (
            'openssl x509 -in "$f" -noout -fingerprint -sha256'
            f" | grep -qi '{target.sha256_colons}'"
        )
        remove_steps = (
            CleanupStep(
                f"Debian / Ubuntu: remove {_identity(target)} and rebuild the store:",
                _fingerprint_loop(_DEBIAN_ANCHORS, f'{match} && sudo rm -v "$f"')
                + "; sudo update-ca-certificates --fresh",
            ),
            CleanupStep(
                f"Fedora / RHEL: remove {_identity(target)} and rebuild the store:",
                _fingerprint_loop(_FEDORA_ANCHORS, f'{match} && sudo rm -v "$f"')
                + "; sudo update-ca-trust",
            ),
            nss_remove,
            firefox_remove,
        )
        verify_steps = (
            CleanupStep(
                "Prints nothing once the root is gone from both anchor directories:",
                _fingerprint_loop(
                    f"{_DEBIAN_ANCHORS} {_FEDORA_ANCHORS}",
                    f'{match} && echo "still present: $f"',
                ),
            ),
        )
    return PlatformGuide(Platform.LINUX, "Linux", list_steps, remove_steps, verify_steps)


_BUILDERS: dict[Platform, Callable[[_Target | None], PlatformGuide]] = {
    Platform.IOS: _ios,
    Platform.ANDROID: _android,
    Platform.MAC: _mac,
    Platform.WIN: _win,
    Platform.LINUX: _linux,
}
