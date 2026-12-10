# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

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

Descriptions come from the ``cert_cleanup.step.*`` strings of the i18n
bundles through the injected ``translate``, so the steps match the language
of the page around them. Menu paths, button names, and messages the
operating systems and browsers show are passed into those strings as the
English constants below rather than translated, so a translation cannot
change them. Descriptions say "certificate", not "root" or "CA", except
where they quote such a name (``Trusted Root Certification Authorities``).

Commands are copied into terminals, often with admin rights. Only validated
hex fingerprints are ever interpolated into them; the certificate's common
name is read from a file on the device and appears in descriptions only
(templates HTML-escape it). When no fingerprint is known, remove and verify
steps carry instructions but no command, rather than a placeholder that could
fail confusingly or match the wrong certificate. Steps for other certificates
never carry a command, since no fingerprint identifies them. Commands never
pass through ``translate``.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .legacy import LegacyCaRecord, colon_fingerprint

Translate = Callable[..., str]
"""``translate(key, **placeholders)`` returning the string in the page's language."""


class Platform(Enum):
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
    ("cert_cleanup.step.mac_keychain_login", "~/Library/Keychains/login.keychain-db", ""),
    ("cert_cleanup.step.mac_keychain_system", "/Library/Keychains/System.keychain", "sudo "),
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

# Names the operating systems and browsers show, quoted as written.
_IOS_TRUST_SETTINGS = "Certificate Trust Settings"
_IOS_TRUST_SETTINGS_PATH = f"Settings > General > About > {_IOS_TRUST_SETTINGS}"
_IOS_PROFILES_PATH = "Settings > General > VPN & Device Management"
_IOS_REMOVE_PROFILE = "Remove Profile"
_ANDROID_TRUSTED = "Trusted credentials"
_ANDROID_TRUSTED_PATH = f"Settings > Security & privacy > More security settings > Encryption & credentials > {_ANDROID_TRUSTED}"
_ANDROID_USER_TAB = "User"
_ANDROID_SETTINGS = "Settings"
_ANDROID_REMOVE = "Remove"
_MAC_KEYCHAIN_ACCESS = "Keychain Access"
_MAC_CERTIFICATES = "Certificates"
_MAC_LOGIN = "login"
_MAC_SYSTEM = "System"
_MAC_DELETE_KEY = "Delete"
_MAC_NOT_FOUND = '"could not be found"'
_WIN_ROOT_STORE = "Trusted Root Certification Authorities"
_WIN_CERTMGR = "certmgr.msc"
_WIN_CERTLM = "certlm.msc"
_WIN_DELETE = "Delete"
_WIN_NOT_FOUND = '"Cannot find path"'
_DEBIAN = "Debian / Ubuntu"
_FEDORA = "Fedora / RHEL"
_DEBIAN_REBUILD = "sudo update-ca-certificates --fresh"
_FEDORA_REBUILD = "sudo update-ca-trust"
_CHROME_CERTIFICATES_PATH = "Settings > Privacy and security > Security > Manage certificates"
_FIREFOX_AUTHORITIES = "Authorities"
_FIREFOX_AUTHORITIES_PATH = (
    f"Settings > Privacy & Security > Certificates > View Certificates > {_FIREFOX_AUTHORITIES}"
)


def build_cleanup_guides(
    record: LegacyCaRecord | None, translate: Translate
) -> dict[Platform, PlatformGuide]:
    """Return a guide for every platform, described through ``translate``.

    Raises:
        ValueError: if the record carries a fingerprint that is not exactly
            the right length of hex; fingerprints are the only record values
            placed into commands, so they are validated here.

    """
    target = _target_for(record, translate)
    return {platform: _BUILDERS[platform](target, translate) for platform in Platform}


def _target_for(record: LegacyCaRecord | None, tr: Translate) -> _Target | None:
    if record is None:
        return None
    sha256 = _validated(record.sha256, _SHA256_HEX, "SHA-256")
    sha1 = _validated(record.sha1, _SHA1_HEX, "SHA-1")
    return _Target(
        name=(
            tr("cert_cleanup.step.target_named", name=record.common_name)
            if record.common_name
            else tr("cert_cleanup.step.target_unnamed")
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


def _identity(target: _Target, tr: Translate) -> str:
    if target.sha256_colons:
        return tr(
            "cert_cleanup.step.identity_sha256",
            target=target.name,
            fingerprint=target.sha256_colons,
        )
    return tr("cert_cleanup.step.identity_unreadable", target=target.name)


def _sha1_identity(target: _Target, tr: Translate) -> str:
    """Name the target by SHA-1, for steps whose command deletes by SHA-1."""
    return tr("cert_cleanup.step.identity_sha1", target=target.name, fingerprint=target.sha1_upper)


def _unwanted(tr: Translate) -> str:
    return tr("cert_cleanup.step.unwanted")


def _firefox_list(tr: Translate) -> CleanupStep:
    return CleanupStep(
        tr(
            "cert_cleanup.step.firefox_list",
            path=_FIREFOX_AUTHORITIES_PATH,
            imported='"Software Security Device"',
            builtin='"Builtin Object Token"',
        )
    )


def _firefox_remove(subject: str, tr: Translate) -> CleanupStep:
    return CleanupStep(
        tr(
            "cert_cleanup.step.firefox_remove",
            list=_FIREFOX_AUTHORITIES,
            subject=subject,
            delete="Delete",
            distrust="Distrust",
        )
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


def _ios(target: _Target | None, tr: Translate) -> PlatformGuide:
    list_steps = (
        CleanupStep(tr("cert_cleanup.step.ios_list_trust", path=_IOS_TRUST_SETTINGS_PATH)),
        CleanupStep(tr("cert_cleanup.step.ios_list_profiles", path=_IOS_PROFILES_PATH)),
    )
    generic = (
        CleanupStep(
            tr(
                "cert_cleanup.step.ios_remove_generic",
                path=_IOS_PROFILES_PATH,
                subject=_unwanted(tr),
                button=_IOS_REMOVE_PROFILE,
            )
        ),
    )
    return _guide(Platform.IOS, target, list_steps, lambda t: _ios_targeted(t, tr), generic)


def _ios_targeted(target: _Target, tr: Translate) -> tuple[_Steps, _Steps]:
    remove_steps = (
        CleanupStep(
            tr(
                "cert_cleanup.step.ios_remove",
                path=_IOS_PROFILES_PATH,
                subject=_identity(target, tr),
                button=_IOS_REMOVE_PROFILE,
            )
        ),
    )
    verify_steps = (CleanupStep(tr("cert_cleanup.step.ios_verify", screen=_IOS_TRUST_SETTINGS)),)
    return remove_steps, verify_steps


# -- Android --------------------------------------------------------------


def _android(target: _Target | None, tr: Translate) -> PlatformGuide:
    list_steps = (
        CleanupStep(
            tr(
                "cert_cleanup.step.android_list",
                path=_ANDROID_TRUSTED_PATH,
                tab=_ANDROID_USER_TAB,
                settings=_ANDROID_SETTINGS,
                search=f'"{_ANDROID_TRUSTED}"',
            )
        ),
    )
    generic = (_android_remove(_unwanted(tr), tr),)
    return _guide(Platform.ANDROID, target, list_steps, lambda t: _android_targeted(t, tr), generic)


def _android_remove(subject: str, tr: Translate) -> CleanupStep:
    return CleanupStep(
        tr(
            "cert_cleanup.step.android_remove",
            path=f"{_ANDROID_TRUSTED} > {_ANDROID_USER_TAB}",
            subject=subject,
            button=_ANDROID_REMOVE,
        )
    )


def _android_targeted(target: _Target, tr: Translate) -> tuple[_Steps, _Steps]:
    verify_steps = (
        CleanupStep(
            tr("cert_cleanup.step.android_verify", tab=_ANDROID_USER_TAB, screen=_ANDROID_TRUSTED)
        ),
    )
    return (_android_remove(_identity(target, tr), tr),), verify_steps


# -- macOS ----------------------------------------------------------------


def _mac(target: _Target | None, tr: Translate) -> PlatformGuide:
    list_steps = (
        CleanupStep(tr("cert_cleanup.step.mac_list"), _MAC_TRUSTED_LIST),
        _firefox_list(tr),
    )
    generic = (
        CleanupStep(
            tr(
                "cert_cleanup.step.mac_remove_generic",
                app=_MAC_KEYCHAIN_ACCESS,
                login=_MAC_LOGIN,
                system=_MAC_SYSTEM,
                subject=_unwanted(tr),
                certificates=_MAC_CERTIFICATES,
                key=_MAC_DELETE_KEY,
            )
        ),
        _firefox_remove(_unwanted(tr), tr),
    )
    return _guide(Platform.MAC, target, list_steps, lambda t: _mac_targeted(t, tr), generic)


def _mac_targeted(target: _Target, tr: Translate) -> tuple[_Steps, _Steps]:
    firefox_remove = _firefox_remove(_identity(target, tr), tr)
    if target.sha1_upper is None:
        find = CleanupStep(
            tr("cert_cleanup.step.mac_find_by_name", target=target.name, app=_MAC_KEYCHAIN_ACCESS)
        )
        return (find, firefox_remove), ()
    sha1 = target.sha1_upper
    remove_steps = (
        *(
            CleanupStep(
                tr(
                    "cert_cleanup.step.mac_remove",
                    subject=_sha1_identity(target, tr),
                    keychain=tr(label_key, command="mkcert -install"),
                    message=_MAC_NOT_FOUND,
                ),
                f"{sudo}security delete-certificate -t -Z {sha1} {path}",
            )
            for label_key, path, sudo in _MAC_KEYCHAINS
        ),
        firefox_remove,
    )
    keychains = " ".join(path for _, path, _ in _MAC_KEYCHAINS)
    verify_steps = (
        CleanupStep(
            tr("cert_cleanup.step.mac_verify"),
            f"security find-certificate -a -Z {keychains} | grep {sha1}",
        ),
    )
    return remove_steps, verify_steps


# -- Windows --------------------------------------------------------------


def _win(target: _Target | None, tr: Translate) -> PlatformGuide:
    stores = ", ".join(_WIN_STORES)
    list_steps = (
        CleanupStep(
            tr("cert_cleanup.step.win_list", store=_WIN_ROOT_STORE),
            f"Get-ChildItem {stores} | Where-Object {{ $_.Subject -eq $_.Issuer }} | "
            "Sort-Object NotBefore -Descending | "
            "Format-Table NotBefore, Thumbprint, Subject, PSParentPath -AutoSize -Wrap",
        ),
        _firefox_list(tr),
    )
    generic = (
        CleanupStep(
            tr(
                "cert_cleanup.step.win_remove_generic",
                certmgr=_WIN_CERTMGR,
                certlm=_WIN_CERTLM,
                path=f"{_WIN_ROOT_STORE} > Certificates",
                subject=_unwanted(tr),
                button=_WIN_DELETE,
            )
        ),
        _firefox_remove(_unwanted(tr), tr),
    )
    return _guide(Platform.WIN, target, list_steps, lambda t: _win_targeted(t, tr), generic)


def _win_targeted(target: _Target, tr: Translate) -> tuple[_Steps, _Steps]:
    stores = ", ".join(_WIN_STORES)
    firefox_remove = _firefox_remove(_identity(target, tr), tr)
    if target.sha1_upper is None:
        find = CleanupStep(
            tr(
                "cert_cleanup.step.win_find_by_name",
                target=target.name,
                certlm=_WIN_CERTLM,
                certmgr=_WIN_CERTMGR,
            )
        )
        return (find, firefox_remove), ()
    sha1 = target.sha1_upper
    remove_steps = (
        *(
            CleanupStep(
                tr(
                    "cert_cleanup.step.win_remove",
                    subject=_sha1_identity(target, tr),
                    store=store,
                    message=_WIN_NOT_FOUND,
                ),
                f"Remove-Item {store}\\{sha1}",
            )
            for store in _WIN_STORES
        ),
        firefox_remove,
    )
    verify_steps = (
        CleanupStep(
            tr("cert_cleanup.step.win_verify"),
            f"Get-ChildItem {stores} | Where-Object Thumbprint -eq '{sha1}'",
        ),
    )
    return remove_steps, verify_steps


# -- Linux ----------------------------------------------------------------


def _fingerprint_loop(globs: str, action: str) -> str:
    return f'for f in {globs}; do [ -f "$f" ] && {action}; done'


def _nss_remove(subject: str, tr: Translate) -> CleanupStep:
    return CleanupStep(
        tr(
            "cert_cleanup.step.linux_nss_remove",
            subject=subject,
            tool="certutil",
            command=f'certutil -D -d {_NSS_DB} -n "<nickname>"',
            path=_CHROME_CERTIFICATES_PATH,
        )
    )


def _linux(target: _Target | None, tr: Translate) -> PlatformGuide:
    show = 'echo "$f: $(openssl x509 -in "$f" -noout -subject -fingerprint -sha256 | tr "\\n" " ")"'
    list_steps = (
        CleanupStep(
            tr("cert_cleanup.step.linux_list_anchors", distro=_DEBIAN),
            _fingerprint_loop(_DEBIAN_ANCHORS, show),
        ),
        CleanupStep(
            tr("cert_cleanup.step.linux_list_anchors", distro=_FEDORA),
            _fingerprint_loop(_FEDORA_ANCHORS, show),
        ),
        CleanupStep(
            tr(
                "cert_cleanup.step.linux_list_nss",
                tool="certutil",
                debian_package="libnss3-tools",
                fedora_package="nss-tools",
            ),
            f"certutil -L -d {_NSS_DB}",
        ),
        _firefox_list(tr),
    )
    generic = (
        *(
            CleanupStep(
                tr(
                    "cert_cleanup.step.linux_remove_generic",
                    distro=distro,
                    subject=_unwanted(tr),
                    command=rebuild,
                )
            )
            for distro, rebuild in ((_DEBIAN, _DEBIAN_REBUILD), (_FEDORA, _FEDORA_REBUILD))
        ),
        _nss_remove(_unwanted(tr), tr),
        _firefox_remove(_unwanted(tr), tr),
    )
    return _guide(Platform.LINUX, target, list_steps, lambda t: _linux_targeted(t, tr), generic)


def _linux_targeted(target: _Target, tr: Translate) -> tuple[_Steps, _Steps]:
    nss_remove = _nss_remove(target.name, tr)
    firefox_remove = _firefox_remove(_identity(target, tr), tr)
    if target.sha256_colons is None:
        find = CleanupStep(tr("cert_cleanup.step.linux_find_by_name", target=target.name))
        return (find, nss_remove, firefox_remove), ()
    match = (
        f"openssl x509 -in \"$f\" -noout -fingerprint -sha256 | grep -qi '{target.sha256_colons}'"
    )
    remove_steps = (
        *(
            CleanupStep(
                tr("cert_cleanup.step.linux_remove", distro=distro, subject=_identity(target, tr)),
                _fingerprint_loop(anchors, f'{match} && sudo rm -v "$f"') + f"; {rebuild}",
            )
            for distro, anchors, rebuild in (
                (_DEBIAN, _DEBIAN_ANCHORS, _DEBIAN_REBUILD),
                (_FEDORA, _FEDORA_ANCHORS, _FEDORA_REBUILD),
            )
        ),
        nss_remove,
        firefox_remove,
    )
    verify_steps = (
        CleanupStep(
            tr("cert_cleanup.step.linux_verify"),
            _fingerprint_loop(
                f"{_DEBIAN_ANCHORS} {_FEDORA_ANCHORS}",
                f'{match} && echo "still present: $f"',
            ),
        ),
    )
    return remove_steps, verify_steps


_BUILDERS: dict[Platform, Callable[[_Target | None, Translate], PlatformGuide]] = {
    Platform.IOS: _ios,
    Platform.ANDROID: _android,
    Platform.MAC: _mac,
    Platform.WIN: _win,
    Platform.LINUX: _linux,
}
