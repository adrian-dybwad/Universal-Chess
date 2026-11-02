"""Per-platform instructions to list and remove trusted certificates.

Deleting the old certificate on the device does not remove it from the
phones and computers that installed it. ``build_cleanup_guides`` returns, for
every platform the install page covers, four groups of steps:

  * list   -- read-only: show every locally added certificate, so users can
              find the device's old one or any other they do not want;
  * remove -- remove the device's old certificate, targeted by fingerprint;
  * verify -- read-only: confirm it is gone;
  * other  -- where to remove any other certificate the user added, which
              can make fake websites look genuine just as the old one can.

With no recorded certificate there is nothing to target, so the remove
steps are the generic ones and ``other_steps`` is empty instead of repeating
them.

Descriptions say "certificate", not "root" or "CA", except where they quote a
name the operating system shows (``Trusted Root Certification Authorities``).

Commands are copied into terminals, often with admin rights. Only validated
hex fingerprints are ever interpolated into them; the certificate's common
name is read from a file on the device and appears in descriptions only
(templates HTML-escape it). When no fingerprint is known, remove and verify
steps carry instructions but no command, rather than a placeholder that could
fail confusingly or match the wrong certificate. Steps for other certificates
never carry a command, since no fingerprint identifies them.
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
    other_steps: tuple[CleanupStep, ...] = ()


@dataclass(frozen=True)
class _Target:
    """The validated identity of the certificate to remove, as each tool needs it."""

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
        "the System keychain (where mkcert -install puts its certificate)",
        "/Library/Keychains/System.keychain",
        "sudo ",
    ),
)
_WIN_STORES = ("Cert:\\LocalMachine\\Root", "Cert:\\CurrentUser\\Root")

# The trust lists print names only, so each name is looked up in the keychains
# for its SHA-1. The label must match the whole name: ``-c`` matches substrings,
# and "mkcert root@DGT-64" must not pick up "mkcert root@DGT-64-ZERO-2W". A
# trusted name in no keychain is printed too, since it is still trusted.
_MAC_TRUSTED_LIST = (
    "{ security dump-trust-settings 2>/dev/null; sudo security dump-trust-settings -d; }"
    " | sed -n 's/^Cert [0-9]*: //p'"
    ' | while IFS= read -r n; do security find-certificate -a -Z -c "$n"'
    ' | awk -v n="$n" \'/^SHA-1 hash:/ {h=$3}'
    ' index($0, "\\"labl\\"<blob>=\\"" n "\\"") {print h "  " n; found=1}'
    ' END {if (!found) print "(in no keychain)  " n}\'; done | sort -u'
)

_UNWANTED = "a certificate you no longer want"

_FIREFOX_LIST = CleanupStep(
    "Firefox keeps its own list: Settings > Privacy & Security > Certificates > "
    "View Certificates > Authorities. Certificates you imported show "
    '"Software Security Device"; built-in ones show "Builtin Object Token".'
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
        name=(
            f'the certificate "{record.common_name}"'
            if record.common_name
            else "the old certificate"
        ),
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


def _sha1_identity(target: _Target) -> str:
    """Name the target by SHA-1, for steps whose command deletes by SHA-1."""
    return f"{target.name} (SHA-1 {target.sha1_upper})"


def _find_by_name(target: _Target, where: str) -> CleanupStep:
    return CleanupStep(f"Use the list above to find {target.name}, then remove it in {where}.")


def _firefox_remove(subject: str) -> CleanupStep:
    return CleanupStep(
        f"Firefox: in the Authorities list, select {subject} and click Delete or Distrust."
    )


_Steps = tuple[CleanupStep, ...]


_LABELS: dict[Platform, str] = {
    Platform.IOS: "iOS",
    Platform.ANDROID: "Android",
    Platform.MAC: "macOS",
    Platform.WIN: "Windows",
    Platform.LINUX: "Linux",
}


def _guide(
    platform: Platform,
    target: _Target | None,
    list_steps: _Steps,
    targeted: Callable[[_Target], tuple[_Steps, _Steps]],
    generic: _Steps,
) -> PlatformGuide:
    """Assemble a guide, using the generic removal steps when nothing is targeted.

    ``targeted`` returns (remove, verify) for the recorded certificate; the
    generic steps then become the guide's steps for other certificates.
    """
    label = _LABELS[platform]
    if target is None:
        return PlatformGuide(platform, label, list_steps, generic, ())
    remove_steps, verify_steps = targeted(target)
    return PlatformGuide(platform, label, list_steps, remove_steps, verify_steps, generic)


# -- iOS ------------------------------------------------------------------


def _ios(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "Settings > General > About > Certificate Trust Settings lists every "
            "certificate you installed that has full trust."
        ),
        CleanupStep(
            "Settings > General > VPN & Device Management lists installed profiles, "
            "including certificate profiles."
        ),
    )
    generic = (
        CleanupStep(
            "In Settings > General > VPN & Device Management, open the profile for "
            f"{_UNWANTED} and tap Remove Profile."
        ),
    )
    return _guide(Platform.IOS, target, list_steps, _ios_targeted, generic)


def _ios_targeted(target: _Target) -> tuple[_Steps, _Steps]:
    remove_steps = (
        CleanupStep(
            "In Settings > General > VPN & Device Management, open the profile "
            f"containing {_identity(target)} and tap Remove Profile."
        ),
    )
    return remove_steps, (CleanupStep("Certificate Trust Settings no longer lists it."),)


# -- Android --------------------------------------------------------------


def _android(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "Settings > Security & privacy > More security settings > Encryption & "
            "credentials > Trusted credentials, then the User tab, lists certificates "
            "you installed. Menu names vary by manufacturer; search Settings for "
            '"Trusted credentials".'
        ),
    )
    generic = (CleanupStep(f"In Trusted credentials > User, tap {_UNWANTED} and choose Remove."),)
    return _guide(Platform.ANDROID, target, list_steps, _android_targeted, generic)


def _android_targeted(target: _Target) -> tuple[_Steps, _Steps]:
    remove_steps = (
        CleanupStep(f"In Trusted credentials > User, tap {_identity(target)} and choose Remove."),
    )
    return remove_steps, (CleanupStep("The User tab of Trusted credentials no longer lists it."),)


# -- macOS ----------------------------------------------------------------


def _mac(target: _Target | None) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            "In Terminal, list the SHA-1 fingerprint and name of every certificate this Mac "
            "trusts to vouch for websites, for your account and for every user (asks for "
            "your password). The removal commands below use the same SHA-1:",
            _MAC_TRUSTED_LIST,
        ),
        _FIREFOX_LIST,
    )
    generic = (
        CleanupStep(
            "In Keychain Access, open the login or System keychain, select "
            f"{_UNWANTED} under Certificates, and press Delete."
        ),
        _firefox_remove(_UNWANTED),
    )
    return _guide(Platform.MAC, target, list_steps, _mac_targeted, generic)


def _mac_targeted(target: _Target) -> tuple[_Steps, _Steps]:
    firefox_remove = _firefox_remove(_identity(target))
    if target.sha1_upper is None:
        return (_find_by_name(target, "Keychain Access"), firefox_remove), ()
    sha1 = target.sha1_upper
    remove_steps = (
        *(
            CleanupStep(
                f"Remove {_sha1_identity(target)} and its trust setting from {label} "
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
            "Prints nothing once it is gone from both keychains:",
            f"security find-certificate -a -Z {keychains} | grep {sha1}",
        ),
    )
    return remove_steps, verify_steps


# -- Windows --------------------------------------------------------------


def _win(target: _Target | None) -> PlatformGuide:
    stores = ", ".join(_WIN_STORES)
    list_steps = (
        CleanupStep(
            "In PowerShell, list every self-signed certificate in the Trusted Root "
            "Certification Authorities stores, newest first. Windows also adds "
            "certificates Microsoft trusts automatically, so a recent date alone "
            "does not mean you added it:",
            f"Get-ChildItem {stores} | Where-Object {{ $_.Subject -eq $_.Issuer }} | "
            "Sort-Object NotBefore -Descending | "
            "Format-Table NotBefore, Thumbprint, Subject, PSParentPath -AutoSize -Wrap",
        ),
        _FIREFOX_LIST,
    )
    generic = (
        CleanupStep(
            "Run certmgr.msc for your account, or certlm.msc as Administrator for every "
            "user, open Trusted Root Certification Authorities > Certificates, "
            f"right-click {_UNWANTED}, and choose Delete."
        ),
        _firefox_remove(_UNWANTED),
    )
    return _guide(Platform.WIN, target, list_steps, _win_targeted, generic)


def _win_targeted(target: _Target) -> tuple[_Steps, _Steps]:
    stores = ", ".join(_WIN_STORES)
    firefox_remove = _firefox_remove(_identity(target))
    if target.sha1_upper is None:
        return (_find_by_name(target, "certlm.msc and certmgr.msc"), firefox_remove), ()
    sha1 = target.sha1_upper
    remove_steps = (
        *(
            CleanupStep(
                f"In PowerShell run as Administrator, remove {_sha1_identity(target)} from "
                f'{store} ("Cannot find path" means it was not there):',
                f"Remove-Item {store}\\{sha1}",
            )
            for store in _WIN_STORES
        ),
        firefox_remove,
    )
    verify_steps = (
        CleanupStep(
            "Prints nothing once it is gone from both stores:",
            f"Get-ChildItem {stores} | Where-Object Thumbprint -eq '{sha1}'",
        ),
    )
    return remove_steps, verify_steps


# -- Linux ----------------------------------------------------------------


def _fingerprint_loop(globs: str, action: str) -> str:
    return f'for f in {globs}; do [ -f "$f" ] && {action}; done'


def _nss_remove(subject: str) -> CleanupStep:
    return CleanupStep(
        f"Chrome / Chromium: find the nickname of {subject} in the certutil list, then run "
        f'certutil -D -d {_NSS_DB} -n "<nickname>", or remove it under '
        "Settings > Privacy and security > Security > Manage certificates."
    )


def _linux(target: _Target | None) -> PlatformGuide:
    show = 'echo "$f: $(openssl x509 -in "$f" -noout -subject -fingerprint -sha256 | tr "\\n" " ")"'
    list_steps = (
        CleanupStep(
            "Debian / Ubuntu: certificates added locally:", _fingerprint_loop(_DEBIAN_ANCHORS, show)
        ),
        CleanupStep(
            "Fedora / RHEL: certificates added locally:", _fingerprint_loop(_FEDORA_ANCHORS, show)
        ),
        CleanupStep(
            "Chrome and Chromium keep their own store (certutil is in libnss3-tools or nss-tools):",
            f"certutil -L -d {_NSS_DB}",
        ),
        _FIREFOX_LIST,
    )
    generic = (
        CleanupStep(
            f"Debian / Ubuntu: delete the file of {_UNWANTED} from the list above, then "
            "rebuild the store with sudo update-ca-certificates --fresh."
        ),
        CleanupStep(
            f"Fedora / RHEL: delete the file of {_UNWANTED} from the list above, then "
            "rebuild the store with sudo update-ca-trust."
        ),
        _nss_remove(_UNWANTED),
        _firefox_remove(_UNWANTED),
    )
    return _guide(Platform.LINUX, target, list_steps, _linux_targeted, generic)


def _linux_targeted(target: _Target) -> tuple[_Steps, _Steps]:
    nss_remove = _nss_remove(target.name)
    firefox_remove = _firefox_remove(_identity(target))
    if target.sha256_colons is None:
        return (
            _find_by_name(target, "the anchors directory, then rebuild the store"),
            nss_remove,
            firefox_remove,
        ), ()
    match = (
        f"openssl x509 -in \"$f\" -noout -fingerprint -sha256 | grep -qi '{target.sha256_colons}'"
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
            "Prints nothing once it is gone from both anchor directories:",
            _fingerprint_loop(
                f"{_DEBIAN_ANCHORS} {_FEDORA_ANCHORS}",
                f'{match} && echo "still present: $f"',
            ),
        ),
    )
    return remove_steps, verify_steps


_BUILDERS: dict[Platform, Callable[[_Target | None], PlatformGuide]] = {
    Platform.IOS: _ios,
    Platform.ANDROID: _android,
    Platform.MAC: _mac,
    Platform.WIN: _win,
    Platform.LINUX: _linux,
}
