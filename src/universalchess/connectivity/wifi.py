# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""UI-agnostic WiFi operations (scan, connect, saved networks, forget, status).

Pure wrappers over ``iw``/``iwlist``/``nmcli``/``iwgetid`` returning plain data, with no
board or e-paper dependencies. The board's keyboard/splash UX lives in
``utils/wifi.py`` which delegates the actual system calls here; the Flask web API
calls these directly. Keeping the logic in one place means scan parsing and the
stale-profile handling cannot drift between the two surfaces.

Privileged steps go through the pinned ``uc-wifi-admin`` helper with ``sudo -n``,
never by running iwlist/nmcli under sudo directly. Those direct calls had no
sudoers grant, so on a board without a blanket passwordless rule the scan, the
connect and the forget were all denied and the UI showed an empty network list.
``sudo -n`` makes a missing grant fail immediately rather than stall on a prompt
no service can answer. Read-only queries (the profile listing, the AP list,
iwgetid / ``iw link``) need no privilege and still run directly.

Note on ``forget``/``connect`` and the active network: deleting or replacing the
profile of the network the caller is currently using will drop that connection.
Callers (especially the web API, which may be reaching the board over that same
WiFi) are responsible for warning the user; these functions do not refuse the
operation.
"""

import logging
import re
import subprocess  # nosec B404  # trusted, fixed-arg helper/nmcli/iwgetid calls below

from universalchess.connectivity.radio import find_tool, parse_iw_link, parse_scan_output
from universalchess.paths import WIFI_ADMIN

_DEFAULT_LOG = logging.getLogger(__name__)

WLAN_INTERFACE = "wlan0"

# IEEE 802.11 SSIDs are at most 32 bytes; reject lengths and control characters
# that no real SSID contains before spending a connect attempt on them.
_MAX_SSID_LENGTH = 64  # generous limit for multibyte encodings
_SSID_REJECT_RE = re.compile(r"[\x00-\x1f]")  # no control characters


def _validate_ssid(ssid: str) -> bool:
    """Return True if ``ssid`` is plausibly a real SSID.

    A plausibility check only: it rejects empty, over-long and control-character
    names. It is deliberately not the defence for anything reaching a command
    line -- a leading dash or an nmcli keyword passes it. What makes the argv
    safe is ``shell=False`` plus, on the fallback path, resolving the name
    through :func:`_resolve_visible_ssid`; see the invariant in
    :func:`connect_network`.
    """
    if not ssid or len(ssid) > _MAX_SSID_LENGTH:
        return False
    if _SSID_REJECT_RE.search(ssid):
        return False
    return True


_SCAN_TIMEOUT_SECONDS = 30
_CONNECT_TIMEOUT_SECONDS = 90
_NMCLI_TIMEOUT_SECONDS = 10
_AP_LIST_TIMEOUT_SECONDS = 30

# nmcli terse output escapes ":" and "\" with a backslash; one pass over
# "\<char>" decodes both without the double-unescaping a chained replace risks.
_TERSE_ESCAPE_RE = re.compile(r"\\(.)")


def _admin_argv(verb: str, *args: str) -> list[str]:
    """Argv for a privileged Wi-Fi operation through the pinned helper.

    ``sudo -n`` so a board missing the grant reports "a password is required"
    instead of stalling on a prompt. The helper validates the verb and its
    arguments; nothing here may add an argument the helper does not expect.
    """
    return ["sudo", "-n", WIFI_ADMIN, verb, *args]


def _resolve_log(log: logging.Logger | None) -> logging.Logger:
    return log if log is not None else _DEFAULT_LOG


def _unescape_terse(value: str) -> str:
    r"""Decode nmcli terse-mode escaping (``\:`` -> ``:``, ``\\`` -> ``\``)."""
    return _TERSE_ESCAPE_RE.sub(r"\1", value)


def _resolve_visible_ssid(ssid: str, log: logging.Logger) -> str | None:
    """Return ``ssid`` as reported by NetworkManager's AP list, or None if absent.

    The returned string originates from nmcli's output rather than from the
    caller. That is the point: :func:`_connect_wpa2_psk_fallback` builds a
    privileged argv, and sourcing the value from a trusted listing keeps
    request-derived text off it (CodeQL ``py/command-line-injection``, alerts
    #200/#201) -- the same barrier :mod:`universalchess.services.timezone_service`
    applies to the zoneinfo set for alert #195. A membership test alone would
    leave the caller's string in play, which is why this returns the listing's
    copy instead of a bool.

    ``--rescan auto`` keeps nmcli's documented freshness guarantee (a list no
    older than 30 seconds). Declining the rescan would risk missing an AP that is
    present, which silently skips the WPA2-PSK retry and reintroduces the "Wrong
    password for a correct password" misdiagnosis that retry exists to prevent.

    Hidden APs are listed with an empty SSID, so they are skipped and can never
    match; a hidden network is consequently not eligible for the fallback. No
    caller offers manual SSID entry, so every reachable SSID comes from a scan.
    """
    try:
        listing = subprocess.run(  # nosec B603 B607
            ["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "auto"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=_AP_LIST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning(f"[WiFi] Could not list access points: {e}")
        return None

    if listing.returncode != 0:
        log.debug(f"[WiFi] nmcli device wifi list failed: {listing.stderr}")
        return None

    for line in listing.stdout.splitlines():
        candidate = _unescape_terse(line.strip())
        if candidate and candidate == ssid:
            return candidate
    return None


def scan_networks(log: logging.Logger | None = None) -> list[dict]:
    """Scan for nearby WiFi networks via the pinned helper's ``scan`` verb.

    Returns a list of ``{"ssid", "signal", "security"}`` dicts, de-duplicated by
    SSID and sorted by signal strength descending. Returns an empty list, with a
    warning, when the helper is refused, times out or exits non-zero (the caller
    decides how to surface that); any other exception is a defect and raises.
    Blank/hidden SSIDs are skipped because they are not selectable.
    """
    log = _resolve_log(log)
    networks: list[dict] = []
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            _admin_argv("scan"),
            capture_output=True,
            text=True,
            timeout=_SCAN_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.warning("[WiFi] Network scan timed out")
        return networks
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not scan networks: %s", e)
        return networks

    if result.returncode != 0:
        log.warning("[WiFi] scan failed: %s", result.stderr)
        return networks

    networks = parse_scan_output(result.stdout)
    log.info(f"[WiFi] Found {len(networks)} networks")
    return networks


def get_active_ssid(log: logging.Logger | None = None) -> str | None:
    """Return the SSID currently associated, or None if not connected.

    ``iwgetid`` is wireless-tools (Raspberry Pi OS). Armbian ships ``iw``
    instead; FileNotFoundError or an empty SSID falls through to ``iw link``.
    """
    log = _resolve_log(log)
    try:
        result = subprocess.run(
            ["iwgetid", "-r"],  # noqa: S607  # nosec B603 B607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        result = None
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Failed to get active SSID: %s", e)
        result = None
    if result is not None:
        ssid = result.stdout.strip()
        if ssid:
            return ssid
    # ``or "iw"`` so a mocked subprocess still sees the fallback argv when
    # ``iw`` is not installed on the machine running the tests.
    iw = find_tool("iw") or "iw"
    try:
        link = subprocess.run(  # noqa: S603  # nosec B603
            [iw, "dev", WLAN_INTERFACE, "link"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Failed to get active SSID from iw: %s", e)
        return None
    parsed = parse_iw_link(link.stdout or "")
    return parsed["ssid"] or None


def list_saved_networks(log: logging.Logger | None = None) -> list[dict]:
    """List saved NetworkManager WiFi profiles.

    Returns ``{"ssid", "active"}`` dicts where ``active`` marks the profile of the
    network currently in use, so a UI can warn before forgetting it. Returns an
    empty list when the listing tool fails; any other exception raises.
    """
    log = _resolve_log(log)
    active_ssid = get_active_ssid(log)
    saved: list[dict] = []
    try:
        listing = subprocess.run(  # nosec B603 B607
            ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=_NMCLI_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return _list_saved_netplan(log, active_ssid)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not list saved networks: %s", e)
        return saved

    if listing.returncode != 0:
        log.debug(f"[WiFi] nmcli connection show failed: {listing.stderr}")
        return saved

    seen = set()
    for line in listing.stdout.splitlines():
        # -t output is colon-separated; the NAME may contain an escaped colon
        # ("\:"), so split off the trailing TYPE field and unescape the rest.
        parts = line.split(":")
        if len(parts) < 2:
            continue
        conn_type = parts[-1]
        name = ":".join(parts[:-1]).replace("\\:", ":")
        if "wireless" not in conn_type or name in seen:
            continue
        seen.add(name)
        saved.append({"ssid": name, "active": name == active_ssid})
    return saved


def remove_profiles(ssid: str, log: logging.Logger | None = None) -> int:
    """Delete saved NetworkManager profiles whose name matches ``ssid``.

    Returns the number of profiles deleted. Matching is by exact connection name
    AND a wireless type so a non-WiFi or differently-named connection is never
    removed. Used both to clear a stale profile before a retry (a prior wrong
    password leaves a profile that nmcli then fails to *update*) and to implement
    "forget network".

    A listing or deletion the tools refuse or time out is a warning and counts
    as nothing deleted. FileNotFoundError from the listing propagates, so the
    caller can take the netplan path; any other exception is a defect and raises.
    """
    log = _resolve_log(log)
    deleted = 0
    try:
        listing = subprocess.run(  # nosec B603 B607
            ["nmcli", "-t", "-f", "UUID,NAME,TYPE", "connection", "show"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=_NMCLI_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        raise
    except subprocess.TimeoutExpired:
        log.warning("[WiFi] Timed out listing profiles to remove")
        return deleted
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not list profiles to remove: %s", e)
        return deleted

    if listing.returncode != 0:
        log.debug(f"[WiFi] Could not list connections: {listing.stderr}")
        return deleted

    for line in listing.stdout.splitlines():
        parts = line.split(":")
        if len(parts) < 3:
            continue
        uuid = parts[0]
        conn_type = parts[-1]
        name = ":".join(parts[1:-1]).replace("\\:", ":")
        if name == ssid and "wireless" in conn_type:
            log.info(f"[WiFi] Removing profile for '{ssid}' (uuid={uuid})")
            try:
                proc = subprocess.run(  # noqa: S603  # nosec B603
                    _admin_argv("forget", uuid),
                    capture_output=True,
                    text=True,
                    timeout=_NMCLI_TIMEOUT_SECONDS,
                    check=False,
                )
                if proc.returncode == 0:
                    deleted += 1
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("[WiFi] Could not delete profile %s: %s", uuid, e)
    return deleted


def _drop_stale_profiles(ssid: str, log: logging.Logger) -> None:
    """Remove NM profiles for ``ssid``; no-op when nmcli is absent (Armbian)."""
    try:
        remove_profiles(ssid, log)
    except FileNotFoundError:
        # No NetworkManager on this image, so there is no profile that could be
        # stale. The netplan helper replaces its whole file on every Connect,
        # which achieves the same clean start this call exists to give.
        log.debug("[WiFi] nmcli absent; no saved profile to drop for '%s'", ssid)


def _list_saved_netplan(log: logging.Logger, active_ssid: str | None) -> list[dict]:
    """List SSIDs from the netplan file the helper writes on Armbian."""
    saved: list[dict] = []
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            _admin_argv("saved"),
            capture_output=True,
            text=True,
            timeout=_NMCLI_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not list netplan networks: %s", e)
        return saved
    if result.returncode != 0:
        log.debug(f"[WiFi] netplan saved listing failed: {result.stderr}")
        return saved
    for line in result.stdout.splitlines():
        name = line.strip()
        if name:
            saved.append({"ssid": name, "active": name == active_ssid})
    return saved


def _forget_netplan_ssid(ssid: str, log: logging.Logger) -> bool:
    """Delete the Armbian netplan AP named ``ssid`` via the helper."""
    try:
        proc = subprocess.run(  # noqa: S603  # nosec B603
            _admin_argv("forget-ssid", ssid),
            capture_output=True,
            text=True,
            timeout=_NMCLI_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not forget netplan SSID '%s': %s", ssid, e)
        return False
    return proc.returncode == 0


def forget_network(ssid: str, log: logging.Logger | None = None) -> bool:
    """Forget a saved WiFi network. Returns True if a profile was removed."""
    log = _resolve_log(log)
    try:
        return remove_profiles(ssid, log) > 0
    except FileNotFoundError:
        return _forget_netplan_ssid(ssid, log)


def connect_network(
    ssid: str, password: str | None = None, log: logging.Logger | None = None
) -> tuple[bool, str]:
    """Connect to ``ssid``, returning ``(success, message)``.

    Raspberry Pi OS uses NetworkManager (``nmcli``). Armbian has no
    NetworkManager; the helper writes a netplan Wi-Fi file and runs
    ``netplan apply`` instead.

    Any stale saved profile for the SSID is removed first so a retry after a
    failed attempt (e.g. a mistyped password) starts from a clean, fully
    specified profile instead of failing with a "key-mgmt: property is missing"
    profile-update error. On failure the half-created profile is removed too. The
    message is a short, human-readable reason suitable for either surface.

    WPA3-SAE fallback: the primary ``nmcli device wifi connect`` lets
    NetworkManager pick the AP's advertised security. For a WPA3 (or WPA2/WPA3
    transition) AP that is SAE, and the Raspberry Pi's Broadcom ``brcmfmac``
    driver frequently fails to complete the SAE handshake -- wpa_supplicant logs
    "Authentication ... timed out" and NetworkManager reports a no-secrets error
    that is indistinguishable from a wrong PSK (observed against a real
    ``STARLINK_5G`` AP, where a correct password was shown as "Wrong password").
    So when the auto attempt fails with an authentication/secrets error and a
    password was given, retry forcing WPA2-PSK, which a transition AP still
    accepts. The WPA2-PSK 4-way handshake actually verifies the passphrase, so a
    failure there is a genuine wrong-password (or a WPA3-only AP that refuses
    PSK) and is reported as such.
    """
    log = _resolve_log(log)
    if not ssid:
        return False, "No network specified"
    if not _validate_ssid(ssid):
        return False, "Invalid network name"

    _drop_stale_profiles(ssid, log)

    # SECURITY INVARIANT (do not break): every call here uses shell=False with a
    # list argv, so no shell ever parses these values -- shell metacharacters in
    # an SSID or password are inert, and a value cannot word-split into extra
    # arguments. Keep it that way; switching to shell=True or a string-built
    # command makes command injection real.
    #
    # That invariant is about the shell only, and does not by itself make the
    # CodeQL py/command-line-injection findings false positives -- an earlier
    # version of this comment claimed it did. Two real defects lived behind that
    # claim (alerts #200/#201): an SSID reaching `connection up` as an ambiguous
    # ID, and the passphrase sitting in the process argv. Both are now handled
    # inside the helper, which selects profiles with an explicit `id` and takes
    # the passphrase on stdin.
    #
    # The passphrase is written to the helper's stdin rather than passed as an
    # argument, so it is absent from this process's and sudo's command line. The
    # helper still hands it to nmcli in argv on this path, because `device wifi
    # connect` has no passwd-file option, so it remains readable via `ps` for the
    # length of that one call (CWE-214) -- narrowed from before, not closed.
    try:
        # shell=False (see SECURITY INVARIANT above): each value is one argv slot.
        result = subprocess.run(  # noqa: S603  # nosec B603
            _admin_argv("connect", ssid),
            input=password or "",
            capture_output=True,
            text=True,
            timeout=_CONNECT_TIMEOUT_SECONDS,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.warning("[WiFi] Connection timed out")
        _drop_stale_profiles(ssid, log)
        return False, "Connection timed out"
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] Could not connect: %s", e)
        return False, "Connection failed"

    if result.returncode == 0:
        log.info(f"[WiFi] Connected to {ssid}")
        return True, "Connected"

    stderr = (result.stderr or "").strip()
    log.warning("[WiFi] Failed to connect: %s", stderr)
    _drop_stale_profiles(ssid, log)

    # A secrets/auth failure with a password may be the brcmfmac SAE timeout
    # rather than a wrong key (see docstring); retry forcing WPA2-PSK before
    # trusting the "wrong password" verdict. The retry runs on the SSID as
    # reported by NetworkManager, not the caller's string, so nothing
    # request-derived reaches the profile it builds; an SSID that is not in the
    # AP list gets no retry and keeps the verdict computed here.
    if password and _is_auth_failure(stderr):
        resolved_ssid = _resolve_visible_ssid(ssid, log)
        if resolved_ssid is not None:
            return _connect_wpa2_psk_fallback(resolved_ssid, password, log)
        log.warning(f"[WiFi] '{ssid}' absent from the AP list; skipping WPA2-PSK retry")

    return False, format_connect_error(stderr, bool(password))


def _connect_wpa2_psk_fallback(
    resolved_ssid: str, password: str, log: logging.Logger
) -> tuple[bool, str]:
    """Retry a failed connect by forcing a WPA2-PSK profile, bypassing WPA3-SAE.

    See :func:`connect_network` for why this exists (brcmfmac cannot complete the
    SAE handshake on many WPA3/transition APs). Builds an explicit ``wpa-psk``
    profile with PMF optional -- a WPA2/WPA3 transition AP accepts it -- and
    brings it up. Returns ``(success, message)``; on any failure the partial
    profile is removed so a later retry starts clean, and the message is derived
    from the real WPA2-PSK handshake result (which, unlike the SAE timeout, does
    validate the passphrase).

    ``resolved_ssid`` MUST come from :func:`_resolve_visible_ssid`, i.e. be the
    string NetworkManager itself reported, not a caller-supplied one. It equals
    the requested SSID whenever it is not None, so profile naming and the
    ``remove_profiles`` cleanup below are unaffected by the indirection.

    Two CodeQL "uncontrolled command line" findings (#200/#201) were raised
    against the privileged calls this path used to make directly, and both named a
    real defect. Each is now the helper's responsibility, under the helper's own
    tests:

      * ``nmcli connection up <ID>`` resolves ``ID`` against connection names,
        UUIDs and D-Bus paths alike (nmcli(1) notes a path may be given as "just
        num"), so an AP named e.g. "4" could activate an unrelated profile. The
        helper selects with an explicit ``id``.
      * the passphrase was an argv element and so readable by any local user via
        ``ps`` for the duration of the call. It now goes to the helper on stdin,
        which writes it to a 0600 ``passwd-file`` and removes that file before
        returning.

    ``wifi-sec.psk-flags 0`` (system-owned) is what keeps the passphrase off the
    argv from costing anything: NetworkManager stores the secret it receives at
    activation, so the profile still auto-reconnects after a reboot.

    The helper performs the profile add and the activation as one step and fails
    without activating if the add fails, so a partial profile is never brought up.
    """
    log.info(f"[WiFi] Auto connect failed as SAE; retrying '{resolved_ssid}' forcing WPA2-PSK")
    try:
        # shell=False + the passphrase on stdin (see SECURITY INVARIANT above).
        result = subprocess.run(  # noqa: S603  # nosec B603
            _admin_argv("connect-wpa2", resolved_ssid),
            input=password,
            capture_output=True,
            text=True,
            timeout=_CONNECT_TIMEOUT_SECONDS,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.warning("[WiFi] WPA2-PSK fallback timed out")
        _drop_stale_profiles(resolved_ssid, log)
        return False, "Connection timed out"
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("[WiFi] WPA2-PSK fallback could not run: %s", e)
        _drop_stale_profiles(resolved_ssid, log)
        return False, "Connection failed"

    if result.returncode == 0:
        log.info(f"[WiFi] Connected to {resolved_ssid} via WPA2-PSK fallback")
        return True, "Connected"

    stderr = (result.stderr or "").strip()
    log.warning("[WiFi] WPA2-PSK fallback failed: %s", stderr)
    _drop_stale_profiles(resolved_ssid, log)
    return False, format_connect_error(stderr, True)


def _is_auth_failure(stderr: str) -> bool:
    """Return True if an nmcli failure looks like an authentication/secrets error.

    NetworkManager emits these messages both for a genuinely wrong PSK and for a
    WPA3-SAE handshake that never completed (the brcmfmac SAE timeout);
    :func:`connect_network` uses this to decide whether the WPA2-PSK fallback is
    worth trying, and :func:`format_connect_error` uses it for the password
    verdict. Kept as one predicate so the two stay in sync.
    """
    lowered = stderr.lower()
    return "secret" in lowered or "no-secrets" in lowered or "802-1x" in lowered


def format_connect_error(stderr: str, had_password: bool) -> str:
    """Map an nmcli failure to a short, human-readable reason.

    A wrong PSK surfaces from nmcli as a "Secrets were required, but not
    provided" / "no-secrets" style message; treat that as a bad password so the
    user knows to re-enter it rather than assuming a system fault. Note this is
    only a reliable "wrong password" signal after the WPA2-PSK path has run (see
    :func:`connect_network`): the same message from a raw WPA3-SAE attempt can be
    a brcmfmac handshake timeout, not a bad key.
    """
    lowered = stderr.lower()
    if had_password and _is_auth_failure(stderr):
        return "Wrong password"
    if "property is missing" in lowered:
        # Should no longer happen now that stale profiles are removed first.
        return "Profile error, try again"
    return "Connection failed"
