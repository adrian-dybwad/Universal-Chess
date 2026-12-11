# This file is part of the DGTCentaur Mods open source software
# ( https://github.com/EdNekebno/DGTCentaur )
#
# DGTCentaur Mods is free software: you can redistribute
# it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either
# version 3 of the License, or (at your option) any later version.
#
# DGTCentaur Mods is distributed in the hope that it will
# be useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this file.  If not, see
#
# https://github.com/EdNekebno/DGTCentaur/blob/master/LICENSE.md
#
# This and any other notices must remain intact and unaltered in any
# distribution, modification, variant, or derivative of this software.

from __future__ import annotations

import base64
import contextlib
import datetime
import functools
import hashlib
import hmac
import io
import json
import os
import pathlib
import pwd
import re
import subprocess  # nosec B404 - subprocess is only ever invoked with fixed argv lists, never shell=True
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, TypeGuard
from xml.sax.saxutils import (  # nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
    escape,  # nosec B406  # saxutils.escape performs output encoding (escaping), not XML parsing
)

import chess
import chess.pgn
import psutil
from flask import (
    Flask,
    Response,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    stream_with_context,
    url_for,
)
from PIL import Image, ImageDraw, UnidentifiedImageError
from sqlalchemy import Select, delete, select
from sqlalchemy.orm import sessionmaker
from werkzeug.exceptions import InternalServerError, NotFound, ServiceUnavailable
from werkzeug.utils import secure_filename

from universalchess.board import display_settings
from universalchess.board.settings import SettingsWriteError
from universalchess.db import models
from universalchess.epaper.framework.waveshare import panel_models
from universalchess.epaper.framework.waveshare import waveform_profiles as wp
from universalchess.paths import (
    CONFIG_DIR,
    EPAPER_STATIC_JPG,
    get_current_fen,
    get_current_placement,
    get_resource_path,
)

# Shared with the import service so the upload endpoint, the background worker
# and the installer all stamp the same Event Log category (Settings > System).
from universalchess.services.centaur_import.events import format_bytes, log_import_event
from universalchess.services.chromecast import (
    CAST_SOURCES,
    SOURCE_CLASSIC,
    parse_config_bool,
    read_cast_source,
    read_use_live_board,
    write_use_live_board,
)
from universalchess.services.game_broadcast import GameState, get_subscriber
from universalchess.services.pgn_time import annotate_node_times, pgn_time_control_headers
from universalchess.services.usb_gadget_service import reconcile_desired_mode
from universalchess.tls import (
    CertManager,
    InvalidRouterSuffixError,
    TlsChange,
    parse_router_suffix,
    request_router_suffix,
    request_tls_change,
    start_legacy_probe_server,
    suggested_router_suffix,
)
from universalchess.utils.holders import Cell, Lazy
from universalchess.utils.safe_path import safe_under_base
from universalchess.utils.timeutils import to_utc_iso
from universalchess.web.credential_cache import VerifiedCredentialCache
from universalchess.web.login_sessions import REMEMBERED_SESSION_SECONDS, LoginSessionStore
from universalchess.web.piece_svg import (
    get_piece_images,
)

if TYPE_CHECKING:
    from universalchess.managers.engine_manager import EngineManager
from universalchess.web.start_up_steps import run_start_up_step

# Conditionally import crypt (removed in Python 3.13+, may not be available)
try:
    import crypt

    HAS_CRYPT = True
except ImportError:
    HAS_CRYPT = False

# Conditionally import spwd (removed in Python 3.13+, may not be available)
try:
    import spwd

    HAS_SPWD = True
except ImportError:
    HAS_SPWD = False

# Password-hash values that are not hashes at all and must never be compared
# against a user-supplied password: '*' and '!' mark a locked/disabled account,
# and 'x' is the sentinel meaning the real hash lives in /etc/shadow. Treating any
# of them as a comparable hash risks authenticating a disabled account.
_UNUSABLE_PASSWORD_HASHES = frozenset({"*", "!", "x"})


def _crypt_hash_matches(password, stored_hash, *, crypt_fn=None):
    """Constant-time check of ``password`` against a crypt(3) ``stored_hash``.

    Uses :func:`hmac.compare_digest` rather than ``==``: a plain string comparison
    short-circuits at the first differing byte, which leaks a timing signal about
    the stored hash.

    ``crypt_fn`` is injected (defaulting to :func:`crypt.crypt`) because the stdlib
    ``crypt`` module was removed in Python 3.13, which is the Python the board
    actually runs. Injection keeps this logic testable there instead of only on
    interpreters that still ship the module.

    The salt is the whole hash for modern ``$``-prefixed formats, and the first two
    characters for legacy DES hashes that older Pi images may still carry.

    Returns False -- never raises -- for an absent, locked or unparseable hash, and
    when no crypt implementation is available at all.
    """
    if not stored_hash or stored_hash in _UNUSABLE_PASSWORD_HASHES:
        return False

    if crypt_fn is None:
        if not HAS_CRYPT:
            return False
        crypt_fn = crypt.crypt

    salt = stored_hash if stored_hash.startswith("$") else stored_hash[:2]
    try:
        computed = crypt_fn(password, salt)
    except (ValueError, TypeError, OSError):
        # A malformed or unsupported salt must deny, not surface as a 500 on the
        # authentication path.
        return False

    if not computed:
        return False
    return hmac.compare_digest(computed, stored_hash)


# Preferred password-auth backend: the PyPI "python-pam" module, whose
# pam.pam().authenticate(username, password) API is what verify_webdav_authentication
# relies on. This is required on Python 3.13+ where the crypt/spwd fallbacks below
# no longer exist in the stdlib.
#
# Note: do NOT fall back to Debian's "PAM" (uppercase, the PyPAM C extension). It
# imports successfully but exposes a conversation-callback API with no
# (username, password) authenticate() - aliasing it here would set HAS_PAM=True
# while every authentication silently fails. When python-pam is absent we leave
# HAS_PAM False and rely on the crypt/spwd fallbacks (older OS/Python).
HAS_PAM = False
try:
    import pam

    HAS_PAM = True
except ImportError as e:
    import sys

    print(
        f"Warning: python-pam module not available: {e}. "
        "Install it into the venv with: pip install python-pam",
        file=sys.stderr,
    )

app = Flask(__name__)

# React app static files directory (built during deb package build)
# In production: /opt/universalchess/web/react-app
# In development: ../web-app/dist (relative to this file)
REACT_APP_DIR = pathlib.Path(__file__).parent.parent / "web" / "react-app"
REACT_DEV_DIR = pathlib.Path(__file__).parent.parent / "web-app" / "dist"


def get_react_app_dir():
    """Get the React app directory, preferring production path."""
    if REACT_APP_DIR.exists():
        return REACT_APP_DIR
    if REACT_DEV_DIR.exists():
        return REACT_DEV_DIR
    return None


# A year, which is as long as browsers treat a freshness lifetime as meaningful.
# Paired with ``immutable``: while the entry is fresh the browser does not
# revalidate, including on reload. Safe only for a URL whose name changes when
# the bytes change. The Vite build writes every such file under ``/assets/``.
CACHE_IMMUTABLE_SECONDS = 31536000
IMMUTABLE_CACHE_CONTROL = f"public, max-age={CACHE_IMMUTABLE_SECONDS}, immutable"

# Origin the opt-in deep-analysis engine is fetched from. Reached only when the
# game.deep_analysis setting is on, and only by fetch() -- never as a script
# source; see build_content_security_policy.
DEEP_ANALYSIS_CDN_ORIGIN = "https://cdn.jsdelivr.net"


def tls_check_connect_origins(host_header: str | None) -> tuple[str, ...]:
    """Return the CSP ``connect-src`` origins of the two TLS trust checks.

    The legacy-CA probe (:8443) and the new-leaf readiness check (:8444) are
    served on dedicated HTTPS ports, not ``'self'``, so the install page and
    the React banner must be allowed to fetch them. A CSP block fails the
    fetch exactly like an untrusted certificate: a blocked probe reads as
    "root removed" while the old root is still trusted, and a blocked
    readiness check tells a ready browser to install what it already trusts.
    """
    if not host_header:
        return ()
    from universalchess.tls import DEFAULT_PROBE_PORT, READY_PORT

    host = host_header.strip()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return ()
        hostname = host[1:end]
        display = f"[{hostname}]"
    elif host.count(":") == 1:
        hostname = host.rsplit(":", 1)[0]
        display = hostname
    else:
        hostname = host
        display = host
    if not hostname:
        return ()
    return tuple(f"https://{display}:{port}" for port in (DEFAULT_PROBE_PORT, READY_PORT))


def build_content_security_policy(
    deep_analysis: bool,
    *,
    extra_connect_src: tuple[str, ...] = (),
) -> str:
    """Build the Content-Security-Policy header for this install.

    Baseline relaxations, each required by an existing trusted feature:
      - ``script-src 'unsafe-inline'``: the ca_install.html certificate-install
        page (served over plain HTTP before the device leaf is trusted) embeds
        inline ``<script>`` and onclick handlers. The React build uses external
        bundles and does not rely on this.
      - ``connect-src 'self'``: SSE (/events) and the JSON API are same-origin.
      - ``connect-src https://<host>:8443`` and ``:8444``: the legacy-CA trust
        probe and the new-leaf readiness check (see
        :func:`tls_check_connect_origins`).

    ``object-src 'none'``, ``base-uri 'self'`` and ``frame-ancestors 'self'`` are
    the meaningful hardening (no plugins, no <base> hijack, no framing).

    The default install executes no WebAssembly and creates no worker, so it
    grants neither ``'wasm-unsafe-eval'`` nor ``worker-src blob:``. Both existed
    for the bundled Stockfish WASM that has been removed.

    Args:
        deep_analysis: When True, permit the opt-in CDN engine: WebAssembly, a
            Blob worker, and jsDelivr on ``connect-src`` *only*. Keeping the CDN
            off ``script-src`` is deliberate -- the page fetches all three assets
            and verifies each SHA-256 before creating the worker, and an origin
            on ``script-src`` would let the CDN serve executable script that
            bypasses that check entirely. ``blob:`` is granted on ``connect-src``
            for the same reason: the worker reads its WebAssembly and its neural
            net back from object URLs holding the already-verified bytes, so it
            makes no network request of its own.
        extra_connect_src: Additional ``connect-src`` origins for this response
            (the legacy probe host:port).

    Returns:
        The header value.

    """
    script_src = ["'self'", "'unsafe-inline'"]
    connect_src = ["'self'", *extra_connect_src]
    worker_src = ["'self'"]
    if deep_analysis:
        script_src.append("'wasm-unsafe-eval'")
        connect_src.extend(["blob:", DEEP_ANALYSIS_CDN_ORIGIN])
        worker_src.append("blob:")

    return "; ".join(
        [
            "default-src 'self'",
            f"script-src {' '.join(script_src)}",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data:",
            "font-src 'self' data:",
            f"connect-src {' '.join(connect_src)}",
            f"worker-src {' '.join(worker_src)}",
            "object-src 'none'",
            "base-uri 'self'",
            "frame-ancestors 'self'",
        ]
    )


# Cached (config mtime, flag) for deep_analysis. The CSP is emitted on every
# response, so the setting cannot be re-parsed each time; keying the cache on the
# file's mtime keeps it correct no matter which process wrote the change (the
# board's menus write the same file).
_deep_analysis_cache: Cell[tuple[float | None, bool]] = Cell((None, False))


def reset_deep_analysis_cache() -> None:
    """Discard the cached deep-analysis flag, forcing a re-read."""
    _deep_analysis_cache.set((None, False))


def deep_analysis_enabled() -> bool:
    """Whether opt-in CDN deep analysis is turned on for this install.

    Fails closed: an unreadable or malformed config yields False, so a broken
    centaur.ini cannot quietly hand every install the widened policy.
    """
    import configparser
    import os

    from universalchess.board.settings import Settings

    try:
        mtime = os.stat(Settings.configfile).st_mtime
    except OSError:
        return False

    cached_mtime, cached_value = _deep_analysis_cache.get()
    if cached_mtime == mtime:
        return cached_value

    config = configparser.ConfigParser()
    try:
        config.read(Settings.configfile)
        value = config.getboolean("game", "deep_analysis", fallback=False)
    except configparser.Error:
        return False

    _deep_analysis_cache.set((mtime, value))
    return value


def apply_security_headers(response):
    """Attach baseline security headers to a response.

    Sets nosniff, anti-clickjacking, a strict referrer policy and the CSP.
    Applied to all responses so API/SSE/media paths are covered too; the CSP
    only constrains document/script execution contexts.
    """
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        build_content_security_policy(
            deep_analysis_enabled(),
            extra_connect_src=tls_check_connect_origins(request.host),
        ),
    )
    return response


# Path prefixes whose filenames change when the file contents change. The Vite
# build hashes every file it emits under ``/assets/`` (scripts, stylesheets,
# fonts). The service worker, the manifest, and the HTML shell keep stable
# names, so they are not in this list: a year-long cache of those would keep
# the previous version until the year ended.
STATIC_ASSET_PREFIXES = ("/assets/",)

# Packaged images keep their filenames. The build appends ``?v=<content hash>``
# and the browser's cache key includes that query, so a replaced file is a new
# address. The header cannot see the query; only a request that carries ``v``
# is immutable. A bare URL still revalidates, and so does anything that is not
# an image (the SPA shell falls through to these paths when the file is
# missing). ``/screen.jpg`` is not here: the board rewrites it in place.
_PACKAGED_IMAGE_PREFIXES = ("/icons/", "/images/")
_PACKAGED_IMAGE_PATHS = frozenset({"/logo"})


def _is_versioned_packaged_image(path, response):
    """True when this response is a packaged image addressed by its content hash."""
    if not request.args.get("v"):
        return False
    if path not in _PACKAGED_IMAGE_PATHS and not path.startswith(_PACKAGED_IMAGE_PREFIXES):
        return False
    content_type = response.content_type or ""
    return content_type.startswith("image/")


# Sprite previews are generated, and the sheet id in the path does not change
# when the file does. The list endpoint puts a hash of that file in ``?v=``.
# Only a request that carries it is immutable. ``/screen.jpg`` is unrelated.
_SPRITE_PREVIEW_PATH = re.compile(r"^/api/sprites/[^/]+/image$")


def _is_versioned_sprite_preview(path, response):
    """True when this response is a sprite preview addressed by its content hash."""
    if not request.args.get("v"):
        return False
    if _SPRITE_PREVIEW_PATH.match(path) is None:
        return False
    content_type = response.content_type or ""
    return content_type.startswith("image/")


@app.after_request
def add_cache_headers(response):
    """Add security headers (always) and cache headers (by content/path)."""
    # Security headers apply to every response, including the early returns
    # below for already-cached or dynamic content.
    apply_security_headers(response)

    path = request.path

    # Hashed build output, and a packaged image whose URL carries ?v=<hash>.
    # This runs before the "header already set" return because send_file marks
    # every file ``no-cache`` (Flask's default max-age is unset). Leaving that
    # header in place made the browser revalidate the file on every load.
    # The URL changes with the bytes, so a stored copy is the right version
    # until the next build points the shell at a new name.
    # A non-200 is not cached: a transient 404 must not stick for a year.
    if response.status_code == 200 and (
        path.startswith(STATIC_ASSET_PREFIXES)
        or _is_versioned_packaged_image(path, response)
        or _is_versioned_sprite_preview(path, response)
    ):
        response.headers["Cache-Control"] = IMMUTABLE_CACHE_CONTROL
        return response

    # A view that chose its own policy (the event stream, the video feed) keeps
    # it. send_file's ``no-cache`` on everything else is also left as-is: those
    # names do not change between versions, so the browser may store them but
    # must revalidate (a conditional GET, not a year-long copy).
    if "Cache-Control" in response.headers:
        return response

    # HTML pages - always revalidate so a new build/SPA shell is picked up.
    if response.content_type and "text/html" in response.content_type:
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    # Everything else is dynamic: the JSON API (including the legacy non-/api/
    # endpoints /getgames, /getpgn, ...), SSE, generated media, the service
    # worker and the web manifest. Never cache it.
    #
    # Defaulting to no-store -- rather than a blanket public max-age -- is
    # deliberate and fixes a real bug: the
    # games list (/getgames) fell through to that default and was cached for an
    # hour, so after deleting a game the list re-fetch was served stale from the
    # browser cache and the deleted row remained on screen (while the game was
    # genuinely gone from the DB, so opening it 404'd). Caching is now opt-in for
    # static assets only; a newly added data endpoint is safe by default instead
    # of silently cacheable.
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


# ---------------------------------------------------------------------------
# Inactivity timer reset: a genuine user action in the web UI resets the board's
# sleep countdown.  Only state-changing requests (POST/PUT/PATCH/DELETE) to an
# API or legacy action endpoint count.
#
# Reads (GET) never reset the timer -- deliberately.  The frontend polls many
# GET status endpoints on timers regardless of user interaction (the
# always-mounted background-activity banner every ~4s, the update, engine,
# centaur and connectivity indicators, system stats, ...).  If any read reset
# the timer, an idle-but-open browser tab would pin the board awake forever and
# it would never reach its inactivity power-off (the reported "never times out").
# Enumerating those polls proved to be whack-a-mole (a newly added poll silently
# defeats the timer), so the rule keys off intent instead: a poll/view is a GET,
# a user action is a mutation.  Physical board use (keys, piece moves) resets the
# timer through its own path, and a purely-reading web session still gets the
# 2-minute on-board countdown warning before power-off.
#
# Best-effort: failures are silently ignored so a broken IPC socket never blocks
# the web response.
# ---------------------------------------------------------------------------
_INACTIVITY_RESET_PREFIXES = ("/api/",)
_INACTIVITY_RESET_EXACT = (
    "/deletegame/",
    "/uploadengine",
    "/delengine/",
)
_INACTIVITY_RESET_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@app.after_request
def reset_board_inactivity(response):
    """Signal user activity to the board so the sleep timer resets."""
    # Reads (GET/HEAD/OPTIONS) are polls or passive views, not user activity.
    if request.method not in _INACTIVITY_RESET_METHODS:
        return response
    path = request.path
    if any(path.startswith(p) for p in _INACTIVITY_RESET_PREFIXES) or any(
        path.startswith(p) for p in _INACTIVITY_RESET_EXACT
    ):
        from universalchess.services.game_broadcast import send_board_command

        send_board_command("reset_inactivity")
    return response


# System paths for conditional features
ENGINES_DIR = "/opt/universalchess/engines"

# WebDAV security constants
WEBDAV_BASE_PATH = str(pathlib.Path.home())


@app.errorhandler(SettingsWriteError)
def api_settings_write_refused(error: SettingsWriteError) -> tuple[Response, int]:
    """Answer a save whose centaur.ini write was refused with a fixed JSON 500.

    Routes let the error propagate, so a refused save never reaches the code
    after it -- the settings_changed broadcast, a live apply, the OS timezone
    call -- and the page, which treats any non-2xx as a failed save, says so.
    The message names the file, so it is logged and not sent (CWE-209).
    """
    app.logger.error("A save on %s was refused", request.path, exc_info=error)
    return jsonify({"success": False, "error": "Could not save the setting."}), 500


@app.errorhandler(InternalServerError)
def api_internal_server_error(error: InternalServerError):
    """Answer an unhandled error in an ``/api/`` route with a fixed JSON 500.

    Routes do not catch ``Exception`` themselves. Flask logs the traceback of an
    unhandled error on ``app.logger`` with the request path before calling this,
    and the client gets a body with no exception text (CWE-209). A route-wide
    ``except Exception`` also caught werkzeug's ``HTTPException`` -- turning a
    client's 415 into a 500 -- and under testing mode hid programming errors as
    responses a failure-path test accepted. Other paths keep Flask's HTML page.
    """
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Internal server error"}), 500
    return error


# How long the su fallback may take to accept or refuse a password.
_SU_TIMEOUT_SECONDS = 2

# How long a verified password is accepted without asking PAM, crypt or su
# again. It is also how long a password changed outside the web app, or an
# account locked, keeps signing in to it.
_VERIFIED_CREDENTIAL_TTL_SECONDS = 60
_verified_credentials = VerifiedCredentialCache(_VERIFIED_CREDENTIAL_TTL_SECONDS)


def _usable_login(username: str, password: str) -> tuple[str, str] | None:
    """Return ``(username, password)`` when the pair could be a local account login, else None.

    None for an empty username or password, the placeholder name macOS Finder
    sends before the user signs in, or a NUL byte. Both come from the client,
    and ``pwd.getpwnam`` and PAM both raise ValueError on a NUL, so letting one
    through answered a login with a server error instead of a refusal.

    The password is returned exactly as sent. The change-password route stores
    it as typed, so stripping it here locked out a password with surrounding
    spaces. The username is stripped: no account name contains whitespace.
    """
    username = username.strip()
    if not username or not password or "\x00" in username or "\x00" in password:
        return None
    if username.lower().startswith("no user"):
        return None
    return (username, password)


def _decode_basic_credentials(auth_header):
    """Return ``(username, password)`` from a Basic ``Authorization`` header, or None.

    None when the header is not Basic, not base64, not UTF-8 or has no ``:``
    separator, or when ``_usable_login`` refuses the pair.
    """
    if not auth_header.startswith("Basic "):
        return None

    try:
        decoded = base64.b64decode(auth_header[6:], validate=True).decode("utf-8")
    except ValueError as e:  # binascii.Error and UnicodeDecodeError
        app.logger.warning(f"WebDAV auth: credentials are not base64-encoded UTF-8: {e}")
        return None

    if ":" not in decoded:
        app.logger.warning("WebDAV auth: Invalid credential format")
        return None

    username, password = decoded.split(":", 1)
    return _usable_login(username, password)


def _pam_verdict(username, password):
    """Return whether PAM accepts ``password`` for ``username``, or None if PAM did not run.

    libpam failing to load, or the controlling TTY failing to be read, raises
    OSError; that is logged and answered None so the other backends decide.
    """
    try:
        return bool(pam.pam().authenticate(username, password))
    except OSError as e:
        app.logger.warning(f"WebDAV auth: PAM unavailable: {e}")
        return None


def _pam_judges_account(pwd_entry):
    """Return whether a PAM refusal for this account is final.

    ``pam_unix`` checks passwords through ``unix_chkpwd``, which for a caller
    that is not root only checks the caller's own account and refuses every
    other one whatever the password. So a refusal is final as root, or for the
    service's own account; for another account it means PAM could not tell.
    """
    process_uid = os.geteuid()
    return process_uid == 0 or pwd_entry.pw_uid == process_uid


def _stored_password_hash(username, pwd_entry):
    """Return the account's crypt(3) hash, or None when this process cannot read it.

    Prefers ``/etc/shadow``, which needs privilege; otherwise the passwd field,
    unless that is the ``x`` sentinel meaning the hash lives in shadow.
    """
    # KeyError: the account has no shadow entry. OSError: this process may not
    # read /etc/shadow. Either way the passwd field is what remains.
    if HAS_SPWD:
        with contextlib.suppress(KeyError, OSError):
            return spwd.getspnam(username).sp_pwd
    stored_hash = pwd_entry.pw_passwd
    if stored_hash == "x":  # noqa: S105  # nosec B105 - shadow-file sentinel 'x' (password lives in /etc/shadow), not a credential
        return None
    return stored_hash


def _su_accepts_password(username, password):
    """Return whether ``su`` accepts ``password`` for ``username``.

    The last resort when neither PAM nor crypt can decide. A missing ``su`` or one
    that does not answer within the timeout is a refusal; the process is always
    reaped, and killed first when it timed out.
    """
    try:
        with subprocess.Popen(  # noqa: S603  # nosec B603 B607 - argv list (no shell); 'su' is a standard system binary; deliberate credential probe
            ["su", username, "-c", "echo SUCCESS"],  # noqa: S607 - argv list (no shell); 'su' is a standard system binary; deliberate credential probe
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                stdout, _stderr = proc.communicate(
                    input=password + "\n", timeout=_SU_TIMEOUT_SECONDS
                )
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                return False
    except OSError:
        return False
    return proc.returncode == 0 and "SUCCESS" in stdout


def _password_accepted(username, pwd_entry, password):
    """Return whether ``password`` signs in to the account, asking the first backend able to judge.

    PAM decides when it ran and either accepted or can judge the account. The
    crypt(3) hash decides when this process can read it: an empty or locked
    hash, or a mismatch, is a refusal. ``su`` is asked only when neither could
    decide, and never as root, because ``su`` started by root asks for no
    password and would accept any.
    """
    pam_verdict = _pam_verdict(username, password) if HAS_PAM else None
    if pam_verdict or (pam_verdict is False and _pam_judges_account(pwd_entry)):
        return pam_verdict

    stored_hash = _stored_password_hash(username, pwd_entry)
    if stored_hash is not None and (not stored_hash or stored_hash in _UNUSABLE_PASSWORD_HASHES):
        return False
    if HAS_CRYPT and stored_hash is not None:
        return _crypt_hash_matches(password, stored_hash)

    if os.geteuid() == 0:
        return False
    return _su_accepts_password(username, password)


def _account_accepts(username: str, password: str) -> bool:
    """Return whether ``password`` signs in to the local account ``username``.

    The account is looked up on every call, before the cache, so a deleted
    account stops signing in at once instead of when its remembered password
    expires.
    """
    try:
        pwd_entry = pwd.getpwnam(username)
    except KeyError:
        return False
    return _verified_credentials.is_accepted(
        username, password, lambda: _password_accepted(username, pwd_entry, password)
    )


def verify_webdav_authentication() -> tuple[bool, str | None]:
    """Verifies HTTP Basic Authentication for WebDAV requests.

    Checks that the user is a valid local system user and password is correct.
    Only the WebDAV share accepts Basic credentials; the web app's routes take
    the login session (``signed_in_username``).

    Returns:
        Tuple (is_authenticated, username) where is_authenticated is True if
        the request has valid credentials for a local system user, username is
        the authenticated username or None.

    """
    credentials = _decode_basic_credentials(request.headers.get("Authorization", ""))
    if credentials is None or not _account_accepts(*credentials):
        return (False, None)
    return (True, credentials[0])


# The ``__Host-`` prefix makes the browser refuse the cookie unless it is
# Secure, has Path=/ and names no Domain, so no other host can set or read it.
SESSION_COOKIE = "__Host-universal-chess-session"
_login_sessions = LoginSessionStore()


def _session_token() -> str:
    """Return the session token the request's cookie carries, or '' without one."""
    return request.cookies.get(SESSION_COOKIE, "")


def signed_in_username() -> str | None:
    """Return the account the request's login session signs in to, or None.

    The account is looked up on every request, as for Basic credentials, so a
    deleted account's sessions stop signing in at once.
    """
    username = _login_sessions.username_for(_session_token())
    if username is None:
        return None
    try:
        pwd.getpwnam(username)
    except KeyError:
        return None
    return username


def require_webdav_authentication():
    """Checks if WebDAV request is authenticated. If not, returns 401 response.

    Returns:
        Response object with 401 status if not authenticated, None if authenticated

    """
    is_authenticated, _ = verify_webdav_authentication()
    if not is_authenticated:
        response = Response("Authentication required", mimetype="text/plain", status=401)
        response.headers["WWW-Authenticate"] = 'Basic realm="WebDAV"'
        return response
    return None


def requires_auth(f):
    """Decorator to require a login session for a web app route.

    The session is opened by ``POST /api/auth/login`` with a local account's
    password. Basic credentials are not accepted here: a browser given the
    WebDAV password at its own prompt attaches it to every request to the board,
    including ones another site starts. Returns 401 when nobody is signed in.

    Note: Uses 'xBasic' instead of 'Basic' to prevent browser from showing
    its native login dialog. The React app handles authentication UI instead.
    """
    from functools import wraps

    @wraps(f)
    def decorated(*args, **kwargs):
        if signed_in_username() is None:
            response = Response(
                json.dumps({"error": "Authentication required"}),
                mimetype="application/json",
                status=401,
            )
            # Use 'xBasic' to suppress browser's native auth dialog
            # The frontend React app shows its own LoginDialog instead
            response.headers["WWW-Authenticate"] = 'xBasic realm="Universal Chess"'
            return response
        return f(*args, **kwargs)

    return decorated


def _is_login_request(data: object) -> TypeGuard[dict[str, Any]]:
    """Return whether ``data`` has the login body's shape: two strings and a boolean."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("username"), str)
        and isinstance(data.get("password"), str)
        and isinstance(data.get("remember"), bool)
    )


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login() -> Response | tuple[Response, int]:
    """Check a local account's password and open a login session for this browser.

    Body: ``{"username": str, "password": str, "remember": bool}``. The session
    token goes only into an ``HttpOnly`` cookie, so no script in the page can
    read it; ``remember`` gives the cookie a Max-Age, and without it the cookie
    ends with the browser. A wrong password and an unknown account get the same
    401, so the answer does not reveal which accounts exist.
    """
    data = request.get_json(force=True, silent=True)
    if not _is_login_request(data):
        return jsonify({"success": False, "error": "Invalid login request"}), 400

    login = _usable_login(data["username"], data["password"])
    if login is None or not _account_accepts(*login):
        return jsonify({"success": False, "error": "Invalid username or password"}), 401

    username = login[0]
    remembered = data["remember"]
    token = _login_sessions.open_session(username, remembered=remembered)
    response = jsonify({"success": True, "username": username})
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=REMEMBERED_SESSION_SECONDS if remembered else None,
        path="/",
        secure=True,
        httponly=True,
        samesite="Strict",
    )
    return response


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout() -> Response:
    """End this browser's login session on the board and clear its cookie.

    The board forgets the token as well, so a copy of the cookie kept elsewhere
    signs in nobody. Answers success with no session too: the browser is then
    signed out either way.
    """
    _login_sessions.close_session(_session_token())
    response = jsonify({"success": True})
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="Strict")
    return response


@app.route("/api/auth/session", methods=["GET"])
def api_auth_session() -> Response:
    """Report which account this browser's session signs in to.

    The page cannot read its ``HttpOnly`` cookie, so this is how it knows
    whether to offer Log out and which name to fill in.
    """
    username = signed_in_username()
    return jsonify({"authenticated": username is not None, "username": username})


def sanitize_path(request_path):
    """Sanitizes and validates a request path to prevent path traversal attacks.

    Args:
        request_path: The raw path from the request

    Returns:
        A tuple (is_valid, sanitized_path) where is_valid is True if the path
        is safe, and sanitized_path is the normalized path.

    """
    if not request_path:
        return (False, None)

    # Remove newlines and other control characters
    sanitized = request_path.replace("\n", "").replace("\r", "").replace("\t", "")

    # Decode URL encoding to detect encoded path traversal attempts. On a str,
    # unquote replaces an invalid escape rather than raising.
    sanitized = urllib.parse.unquote(sanitized)

    # Check for path traversal attempts before normalization
    if ".." in request_path or ".." in sanitized:
        return (False, None)

    # Normalize and contain under the WebDAV base using the shared guard. This
    # avoids pathlib.Path.resolve()/relative_to (not recognized as a path
    # sanitizer by static analysis) in favour of os.path.realpath + startswith.
    # The guard returns None for a decoded NUL as well as for an escape.
    base_real = os.path.realpath(WEBDAV_BASE_PATH)
    contained = safe_under_base(WEBDAV_BASE_PATH, sanitized.lstrip("/") or ".")
    if contained is None:
        return (False, None)
    relative_str = os.path.relpath(contained, base_real)
    # Return as absolute path starting with /
    return (True, "/" + relative_str if relative_str != "." else "/")


def escape_xml(text):
    """Escapes XML special characters to prevent XML injection attacks.

    Args:
        text: The text to escape

    Returns:
        Escaped text safe for XML

    """
    if text is None:
        return ""
    return escape(str(text), {"'": "&apos;", '"': "&quot;"})


def normalize_path(path):
    """Normalizes a path by removing trailing slashes.

    Args:
        path: The path to normalize

    Returns:
        Normalized path

    """
    if path != "/" and path[-1:] == "/":
        return path[: len(path) - 1]
    return path


def format_date_iso(timestamp):
    """Formats a Unix timestamp as an ISO 8601 UTC string (``...Z``).

    Uses ``time.gmtime`` (not ``localtime``) so the ``Z`` designator is
    truthful: the value is UTC. A ``localtime`` value labelled ``Z`` is local
    time mislabelled as UTC, which a WebDAV client would parse as an instant
    shifted by the device's offset.

    Args:
        timestamp: Unix timestamp (seconds since the epoch)

    Returns:
        ISO 8601 UTC date string, e.g. ``2026-07-10T01:22:33Z``

    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))


def format_date_rfc(timestamp):
    """Formats a Unix timestamp as an RFC 1123 date string in GMT.

    HTTP dates must be GMT (RFC 7231); ``time.gmtime`` with a literal ``GMT``
    keeps the value and its label consistent. A ``localtime``/``%Z`` value emits
    a local zone abbreviation, which is both non-conformant and off by the
    device's offset.

    Args:
        timestamp: Unix timestamp (seconds since the epoch)

    Returns:
        RFC 1123 date string, e.g. ``Fri, 10 Jul 2026 01:22:33 GMT``

    """
    return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(timestamp))


def build_file_properties_xml(file_path, href_path):
    """Builds XML properties for a file or directory.

    Args:
        file_path: Full filesystem path to the file/directory
        href_path: WebDAV path for href (will be escaped)

    Returns:
        XML string with file properties

    """
    props = []
    props.append("<D:response>")
    props.append("<D:href>" + escape_xml(href_path) + "</D:href>")
    props.append("<D:propstat>")
    props.append("<D:prop>")

    if os.path.isfile(file_path):
        props.append(
            "<D:getcontentlength>" + str(os.path.getsize(file_path)) + "</D:getcontentlength>"
        )

    props.append("<D:resourcetype>")
    if os.path.isdir(file_path):
        props.append("<D:collection/>")
    props.append("</D:resourcetype>")

    props.append(
        "<D:creationdate>" + format_date_iso(os.path.getctime(file_path)) + "</D:creationdate>"
    )
    props.append(
        "<D:lastmodified>" + format_date_rfc(os.path.getmtime(file_path)) + "</D:lastmodified>"
    )

    props.append("</D:prop>")
    props.append("<D:status>HTTP/1.1 200 OK</D:status>")
    props.append("</D:propstat>")
    props.append("</D:response>")

    return "\n".join(props)


def build_collection_properties_xml(href_path, creation_date=None, last_modified=None):
    """Builds XML properties for a virtual collection (like /PGNs).

    Args:
        href_path: WebDAV path for href (will be escaped)
        creation_date: Optional creation date string (ISO format)
        last_modified: Optional last modified date string (RFC format)

    Returns:
        XML string with collection properties

    """
    if creation_date is None:
        creation_date = "2003-07-01T01:01:00Z"
    if last_modified is None:
        last_modified = "Thu, 21 Sep 2023 18:50:14 BST"

    props = []
    props.append("<D:response>")
    props.append("<D:href>" + escape_xml(href_path) + "</D:href>")
    props.append("<D:propstat>")
    props.append("<D:prop>")
    props.append("<D:resourcetype>")
    props.append("<D:collection/>")
    props.append("</D:resourcetype>")
    props.append("<D:creationdate>" + creation_date + "</D:creationdate>")
    props.append("<D:lastmodified>" + last_modified + "</D:lastmodified>")
    props.append("</D:prop>")
    props.append("<D:status>HTTP/1.1 200 OK</D:status>")
    props.append("</D:propstat>")
    props.append("</D:response>")

    return "\n".join(props)


def build_pgn_properties_xml(gameitem, href_base="/PGNs/"):
    """Builds XML properties for a PGN file entry.

    Args:
        gameitem: Dictionary with game data (id, source, event, created_at)
        href_base: Base path for href (default "/PGNs/")

    Returns:
        XML string with PGN file properties

    """
    pgn_name = f"{gameitem['id']}_{gameitem['source']}_{gameitem['event'].replace(' ', '_')}.pgn"
    safe_pgn_name = escape_xml(pgn_name)
    href_path = href_base + safe_pgn_name

    # created_at is already an ISO-8601 UTC string (e.g. 2026-07-10T01:22:33+00:00),
    # which is a valid WebDAV creationdate; use it directly. Empty when absent.
    creation_date_iso = gameitem["created_at"]

    props = []
    props.append("<D:response>")
    props.append("<D:href>" + href_path + "</D:href>")
    props.append("<D:propstat>")
    props.append("<D:prop>")
    props.append("<D:getcontentlength>0</D:getcontentlength>")
    props.append("<D:resourcetype></D:resourcetype>")
    props.append("<D:creationdate>" + creation_date_iso + "</D:creationdate>")
    props.append("<D:lastmodified>" + creation_date_iso + "</D:lastmodified>")
    props.append("</D:prop>")
    props.append("<D:status>HTTP/1.1 200 OK</D:status>")
    props.append("</D:propstat>")
    props.append("</D:response>")

    return "\n".join(props)


def build_multistatus_xml(responses):
    """Builds a complete WebDAV multistatus XML response.

    Args:
        responses: List of XML response strings

    Returns:
        Complete multistatus XML string

    """
    xml = ['<?xml version="1.0" encoding="utf-8" ?><D:multistatus xmlns:D="DAV:">']
    xml.extend(responses)
    xml.append("</D:multistatus>")
    return "\n".join(xml)


def _select_game_summaries() -> Select:
    """Select the columns of a game summary, in the order build_gameitem_from_gamedata reads.

    One select for every summary listing (Games API, /getgames, WebDAV) so a
    column added to the summary reaches all of them.
    """
    return select(
        models.Game.created_at,
        models.Game.source,
        models.Game.event,
        models.Game.site,
        models.Game.round,
        models.Game.white,
        models.Game.black,
        models.Game.result,
        models.Game.id,
        models.Game.practice,
    )


def get_game_data_from_session(session, game_id):
    """Retrieves game data from the database session.

    Args:
        session: SQLAlchemy session
        game_id: Game ID to retrieve

    Returns:
        Tuple of game data or None if not found

    """
    return session.execute(_select_game_summaries().where(models.Game.id == game_id)).first()


def _game_status_from_result(result):
    """Classify a game's lifecycle status from its stored PGN result.

    NULL means the game is still in progress; "*" is the PGN code the app writes
    when a game is abandoned/interrupted; any other value ("1-0", "0-1",
    "1/2-1/2") is a finished game. Drives the web Games screen, which offers
    Resume only for in-progress and abandoned games.
    """
    if result is None:
        return "in_progress"
    if result == "*":
        return "abandoned"
    return "finished"


def build_gameitem_from_gamedata(gamedata):
    """Builds a gameitem dictionary from database gamedata tuple.

    Args:
        gamedata: Row from :func:`_select_game_summaries`

    Returns:
        Dictionary with game item data

    """
    gameitem = {}
    # An integer, not a string: the web client posts these ids back to
    # /api/games/delete, which accepts only JSON integers.
    gameitem["id"] = int(gamedata[8])
    # created_at is stored as naive UTC; serialize with an explicit +00:00 so the
    # browser parses it as UTC and renders it in the viewer's local timezone.
    # Empty string (not "None") when absent so the UI can omit it cleanly.
    gameitem["created_at"] = to_utc_iso(gamedata[0]) or ""
    src = os.path.basename(str(gamedata[1]))
    src = src.removesuffix(".py")
    gameitem["source"] = src
    gameitem["event"] = str(gamedata[2])
    gameitem["site"] = str(gamedata[3])
    gameitem["round"] = str(gamedata[4])
    gameitem["white"] = str(gamedata[5])
    gameitem["black"] = str(gamedata[6])
    # result may be NULL (in progress), "*" (abandoned), or a PGN result code for
    # a finished game. Serialize NULL as JSON null rather than the string "None"
    # so the UI can distinguish states, and expose a derived lifecycle status the
    # Games screen gates the Resume action on.
    raw_result = gamedata[7]
    gameitem["result"] = None if raw_result is None else str(raw_result)
    gameitem["status"] = _game_status_from_result(raw_result)
    # NULL for games stored before the practice column existed: none were practice.
    gameitem["practice"] = bool(gamedata[9])
    return gameitem


def join_path(base_path, *parts):
    """Safely joins path components, handling edge cases.

    Args:
        base_path: Base path (should not end with /)
        *parts: Additional path components

    Returns:
        Joined path string

    """
    if base_path == "/":
        return "/" + "/".join(str(p) for p in parts if p)
    parts_str = "/".join(str(p) for p in parts if p)
    if parts_str:
        return base_path + "/" + parts_str
    return base_path


def get_engine_path():
    """Gets the engine directory path.

    Returns:
        Path string to the engines directory

    """
    return str(pathlib.Path(__file__).parent.resolve()) + "/../engines/"


def resolve_engine_file(filename):
    """Resolve an engine filename to a safe path inside the engines directory.

    Defends /uploadengine and /delengine against path traversal: the name is
    run through secure_filename (which strips directory separators and parent
    references) and safe_under_base then verifies the result is contained in the
    engines directory. A direct-child check rejects any residual nesting.
    Returns the resolved absolute path string, or None if the name is empty or
    would escape the engines directory.
    """
    if not filename:
        return None
    safe = secure_filename(filename)
    if not safe:
        return None
    target = safe_under_base(get_engine_path(), safe)
    if target is None or os.path.dirname(target) != os.path.realpath(get_engine_path()):
        return None
    return target


def extract_game_id_from_path(path):
    """Extracts game ID from a PGN path string.

    Args:
        path: Path like "/PGNs/123_source_event.pgn"

    Returns:
        Game ID as integer if valid, None otherwise

    """
    if not path or len(path) < 7:
        return None
    idnum = path[6:]  # Skip "/PGNs/"
    idnum = idnum[: idnum.find("_")] if "_" in idnum else idnum[: idnum.find(".")]
    if idnum.isdigit():
        return int(idnum)
    return None


def parse_fen_to_board_string(fen):
    """Converts FEN notation to a board string representation.

    Args:
        fen: FEN string

    Returns:
        Board string with pieces in order

    """
    board = fen.replace("/", "")
    # Replace numbers with spaces
    for num in range(1, 9):
        board = board.replace(str(num), " " * num)
    return board


def paste_chess_piece(image, piece_image, x_offset, y_offset, col, row, sqsize):
    """Paste ``piece_image`` into the square at ``col``/``row`` of ``image``.

    Args:
        image: PIL Image to paste onto
        piece_image: PIL Image of the piece to paste
        x_offset: X offset for board position
        y_offset: Y offset for board position
        col: Column (0-7)
        row: Row (0-7)
        sqsize: Size of each square

    """
    x_pos = x_offset + 18 + int(col * sqsize + 1)
    y_pos = y_offset + 16 + int(row * sqsize + 1)
    image.paste(piece_image, (x_pos, y_pos), piece_image)


def draw_chess_board(draw, x_offset, y_offset, sqsize):
    """Draws a chess board background with alternating square colors.

    Args:
        draw: PIL ImageDraw object
        x_offset: X offset for board position
        y_offset: Y offset for board position
        sqsize: Size of each square

    """
    col = 229
    xp = x_offset + 16
    yp = y_offset + 16
    for r in range(8):
        if r / 2 == r // 2:
            col = 229
        else:
            col = 178
        for _ in range(8):
            draw.rectangle(
                [(xp, yp), (xp + sqsize, yp + sqsize)],
                fill=(col, col, col),
                outline=(col, col, col),
            )
            xp = xp + sqsize
            if col == 178:
                col = 229
            else:
                col = 178
        yp = yp + sqsize
        xp = x_offset + 16


def render_chess_pieces(image, curfen, piece_images, x_offset, y_offset, sqsize):
    """Renders chess pieces onto the board image based on FEN board string.

    Args:
        image: PIL Image to render onto
        curfen: Board string from FEN (64 characters)
        piece_images: Dictionary mapping piece chars to PIL Images
        x_offset: X offset for board position
        y_offset: Y offset for board position
        sqsize: Size of each square

    """
    row = 0
    col = 0
    for r in range(64):
        item = curfen[r]
        if item in piece_images:
            paste_chess_piece(image, piece_images[item], x_offset, y_offset, col, row, sqsize)
        col = col + 1
        if col == 8:
            col = 0
            row = row + 1


def build_chess_game_from_id(session, game_id):
    """Builds a chess.pgn.Game object from a game ID in the database.

    The game is rooted at the stored ``start_fen`` (with the ``chess960`` flag),
    not at the standard opening: a Chess960 or "play from here" game replayed
    from the wrong root produces a legal-looking movetext describing a different
    game, because ``add_variation`` does not validate moves. Each move is
    therefore checked against the board as it is replayed, and replay stops at
    the first move that is illegal in the position reached -- a short truthful
    game is recoverable, a long wrong one is not.

    Per-move time data is emitted as the PGN embedded commands ``[%emt]`` (from
    the measured move duration) and ``[%clk]`` (from the stored clock
    remainder). ``[%clk]`` is written only when the game has a known time
    control, because an untimed game stores a literal 0 in the clock columns and
    would otherwise export as though both players had flagged.

    Args:
        session: SQLAlchemy session
        game_id: Game ID to retrieve

    Returns:
        chess.pgn.Game object or None if not found

    """
    gamedata = session.execute(
        select(
            models.Game.created_at,
            models.Game.source,
            models.Game.event,
            models.Game.site,
            models.Game.round,
            models.Game.white,
            models.Game.black,
            models.Game.result,
            models.Game.start_fen,
            models.Game.chess960,
            models.Game.time_control,
        ).where(models.Game.id == game_id)
    ).first()

    if not gamedata:
        return None

    g = chess.pgn.Game()

    # Build source name
    src = os.path.basename(str(gamedata[1]))
    src = src.removesuffix(".py")

    # Set headers. created_at is a naive UTC datetime; emit standard PGN date/time
    # tags in UTC (Date is the PGN YYYY.MM.DD form, plus the explicit UTCDate/
    # UTCTime tags) instead of the raw datetime string. Unknown -> PGN placeholder.
    g.headers["Source"] = src
    created_at = gamedata[0]
    if isinstance(created_at, datetime.datetime):
        g.headers["Date"] = created_at.strftime("%Y.%m.%d")
        g.headers["UTCDate"] = created_at.strftime("%Y.%m.%d")
        g.headers["UTCTime"] = created_at.strftime("%H:%M:%S")
    else:
        g.headers["Date"] = "????.??.??"
    g.headers["Event"] = str(gamedata[2])
    g.headers["Site"] = str(gamedata[3])
    g.headers["Round"] = str(gamedata[4])
    g.headers["White"] = str(gamedata[5])
    g.headers["Black"] = str(gamedata[6])
    g.headers["Result"] = str(gamedata[7])

    # Clean up None values
    for key in g.headers:
        if g.headers[key] == "None":
            g.headers[key] = ""

    start_fen = gamedata[8]
    chess960 = bool(gamedata[9])
    time_control = gamedata[10]

    # Root the game at its real start. setup() writes [FEN]/[SetUp "1"], and
    # [Variant "Chess960"] only for a 960 game, so an ordinary game played from
    # a mid-game position is not mislabelled as a variant. A NULL start_fen is
    # the standard opening and needs no tags at all.
    board = chess.Board(start_fen or chess.STARTING_FEN, chess960=chess960)
    if start_fen or chess960:
        g.setup(board)

    # The per-move [%clk] values are uninterpretable without the control they
    # count down from, so it is emitted whenever it is known. A time-odds control
    # expands into per-side tags (see pgn_time_control_headers).
    g.headers.update(pgn_time_control_headers(time_control))

    # Get moves in the order they were played
    moves = session.execute(
        select(
            models.GameMove.move,
            models.GameMove.white_clock,
            models.GameMove.black_clock,
            models.GameMove.move_duration_ms,
        )
        .where(models.GameMove.gameid == game_id)
        .order_by(models.GameMove.id)
    ).all()

    # Add moves to game
    # First record is initial position (empty move), subsequent records are actual moves
    node = g
    for move_str, white_clock, black_clock, move_duration_ms in moves:
        if not move_str:  # Skip empty moves (initial position record)
            continue
        try:
            move = chess.Move.from_uci(move_str)
        except ValueError:
            # A malformed move string must not turn the whole game into a 404;
            # skip the row and keep exporting what is readable.
            app.logger.warning("Skipping unparseable move %r in game %s", move_str, game_id)
            continue

        if move not in board.legal_moves:
            # Replaying past this point would compute every later SAN from a
            # position that never occurred. Truncate instead.
            app.logger.warning(
                "Stopping PGN replay of game %s at illegal move %s", game_id, move_str
            )
            break

        # [%clk] belongs to the side that made this move, so read the remainder
        # for the colour on turn *before* the move is pushed.
        clock_seconds = None
        if time_control:
            clock_seconds = white_clock if board.turn == chess.WHITE else black_clock

        node = node.add_variation(move)
        annotate_node_times(node, clock_seconds=clock_seconds, duration_ms=move_duration_ms)
        board.push(move)

    return g


def get_db_session():
    """Creates and returns a new database session.

    Returns:
        SQLAlchemy session object

    """
    Session = sessionmaker(bind=models.engine)
    return Session()


def generate_pgn_string(game_id):
    """Generates a PGN string for a given game ID.

    Args:
        game_id: Game ID to export

    Returns:
        PGN string or None if game not found. A database failure raises: it is
        not evidence that the game is missing.

    """
    session = get_db_session()
    try:
        g = build_chess_game_from_id(session, game_id)
        if not g:
            return None

        exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
        return g.accept(exporter)
    finally:
        session.close()


# RFC 4918 section 9.1: a server that does not answer Depth: infinity on PROPFIND
# refuses it with 403 and this precondition. The share answers one level at a
# time, so a 207 to infinity would read to the client as the complete tree.
# PROPFIND without a Depth header is answered as depth 0, as it always has been,
# though the RFC reads an absent header as infinity.
_PROPFIND_FINITE_DEPTH_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<D:error xmlns:D="DAV:"><D:propfind-finite-depth/></D:error>'
)


def _is_webdav_client() -> bool:
    """Whether the request's User-Agent is a WebDAV client.

    Chooses what a GET is answered with -- a file from the share, or the web
    app -- and must not decide whether a login is needed: the client sets the
    header, so any other client can leave it out.
    """
    user_agent = request.headers.get("User-Agent", "").lower()
    return "webdav" in user_agent or "cyberduck" in user_agent


def _names_stored_game_file(sanitized_path: str) -> bool:
    """Whether ``sanitized_path`` is a game file in the virtual /PGNs collection.

    ``desktop.ini`` is excluded: Windows asks every folder for it, and it is not
    a game.
    """
    return "/PGNs/" in sanitized_path and sanitized_path != "/PGNs/desktop.ini"


_READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _hostname(authority: str) -> str | None:
    """Return the lowercased hostname of a ``host[:port]`` authority, or None without one."""
    return urllib.parse.urlsplit("//" + authority).hostname


@app.before_request
def refuse_cross_site_writes() -> tuple[Response, int] | None:
    """Refuse a state-changing request a browser sent for a page on another site.

    A browser attaches the session cookie, and any password typed into its own
    login prompt (the WebDAV share's), to a form another site posts to the
    board. Browsers name the page's origin in ``Origin`` on every such request;
    ``null`` from a sandboxed frame or a redirect names none and is refused.
    The board's own pages share its hostname, and the port and scheme are not
    compared: nginx serves the board's pages on 443 and only the certificate
    page on 80. Clients that are not browsers -- WebDAV, scripts -- send no
    ``Origin``, and no site can make them send a request, so they pass.

    Registered before ``handle_preflight`` so it runs first, ahead of WebDAV writes.
    """
    if request.method in _READ_ONLY_METHODS:
        return None
    origin = request.headers.get("Origin")
    if origin is None:
        return None
    origin_hostname = urllib.parse.urlsplit(origin).hostname
    if origin_hostname is not None and origin_hostname == _hostname(request.host):
        return None
    return jsonify({"success": False, "error": "Cross-site request refused"}), 403


@app.before_request
def handle_preflight():
    # WebDAV methods that require authentication
    webdav_methods = ["PROPFIND", "DELETE", "PUT", "MOVE", "MKCOL", "LOCK", "UNLOCK", "PROPPATCH"]

    # OPTIONS method doesn't require auth (needed for WebDAV discovery)
    if request.method == "OPTIONS":
        res = Response()
        res.headers["Allow"] = (
            "OPTIONS, GET, HEAD, PROPFIND, DELETE, PUT, MOVE, MKCOL, LOCK, UNLOCK, PROPPATCH"
        )
        res.headers["DAV"] = "1,2"
        return res

    # Check authentication for all WebDAV methods except OPTIONS
    if request.method in webdav_methods:
        auth_response = require_webdav_authentication()
        if auth_response:
            return auth_response

    if request.method == "GET":
        is_valid, sanitized_path = sanitize_path(request.path)
        names_stored_game = is_valid and _names_stored_game_file(sanitized_path)
        if names_stored_game or _is_webdav_client():
            auth_response = require_webdav_authentication()
            if auth_response:
                return auth_response

    # Override PROPFIND
    if request.method == "PROPFIND":
        depth_header = request.headers.get("Depth", "0").strip().lower()
        if depth_header == "infinity":
            return Response(_PROPFIND_FINITE_DEPTH_XML, mimetype="application/xml", status=403)
        if depth_header not in ("0", "1"):
            return Response("", mimetype="application/xml", status=400)
        depth = int(depth_header)

        # Sanitize and validate the path
        is_valid, thispath = sanitize_path(request.path)
        if not is_valid:
            return Response("", mimetype="application/xml", status=403)

        thispath = normalize_path(thispath)

        if thispath == "/":
            responses = []
            # Root directory properties - build as collection with explicit 0 size
            root_props = build_collection_properties_xml(
                "/",
                creation_date=format_date_iso(os.path.getctime(WEBDAV_BASE_PATH)),
                last_modified=format_date_rfc(os.path.getctime(WEBDAV_BASE_PATH)),
            )
            # Insert getcontentlength after resourcetype
            root_props = root_props.replace(
                "</D:resourcetype>", "</D:resourcetype>\n<D:getcontentlength>0</D:getcontentlength>"
            )
            responses.append(root_props)

            # Depth 1: list contents
            if depth == 1:
                full_base_dir = safe_under_base(WEBDAV_BASE_PATH, thispath)
                if full_base_dir is not None and os.path.isdir(full_base_dir):
                    for fn in os.listdir(full_base_dir):
                        full_file_path = join_path(WEBDAV_BASE_PATH, fn)
                        href_path = join_path(thispath, fn)
                        responses.append(build_file_properties_xml(full_file_path, href_path))

                # Add virtual PGNs directory
                responses.append(build_collection_properties_xml("/PGNs"))

            xml_response = build_multistatus_xml(responses)
            return Response(xml_response, mimetype="application/xml", status=207)
        if thispath == "/PGNs":
            # Return a list of PGN games
            responses = []
            responses.append(build_collection_properties_xml("/PGNs"))

            # Depth 1: list PGN files
            if depth == 1:
                session = get_db_session()
                try:
                    gamedata = session.execute(
                        _select_game_summaries().order_by(models.Game.id.desc())
                    ).all()

                    for x in range(min(100, len(gamedata))):
                        gameitem = build_gameitem_from_gamedata(gamedata[x])
                        responses.append(build_pgn_properties_xml(gameitem))
                finally:
                    session.close()

            xml_response = build_multistatus_xml(responses)
            return Response(xml_response, mimetype="application/xml", status=207)
        if thispath.find("/PGNs/") >= 0:
            # A PGN file properties request
            idnum = extract_game_id_from_path(thispath)

            if idnum is None:
                return Response("", mimetype="text/plain", status=404)
            session = get_db_session()
            try:
                gamedata = get_game_data_from_session(session, idnum)
                if not gamedata:
                    return Response("", mimetype="text/plain", status=404)

                gameitem = build_gameitem_from_gamedata(gamedata)
                responses = [build_pgn_properties_xml(gameitem)]
                xml_response = build_multistatus_xml(responses)
                return Response(xml_response, mimetype="application/xml", status=207)
            finally:
                session.close()
        else:
            # Regular file or directory
            full_path = safe_under_base(WEBDAV_BASE_PATH, thispath)
            if full_path is None or not os.path.exists(full_path):
                return Response("", mimetype="application/xml", status=404)

            responses = []
            responses.append(build_file_properties_xml(full_path, thispath))

            # Depth 1: list directory contents
            if depth == 1 and os.path.isdir(full_path):
                for fn in os.listdir(full_path):
                    full_file_path = join_path(full_path, fn)
                    href_path = join_path(thispath, fn)
                    responses.append(build_file_properties_xml(full_file_path, href_path))

            xml_response = build_multistatus_xml(responses)
            return Response(xml_response, mimetype="application/xml", status=207)

    if request.method == "DELETE":
        # Deletes file or folder
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid or sanitized_path == "/":
            return Response("", mimetype="application/xml", status=403)
        full_path = safe_under_base(WEBDAV_BASE_PATH, sanitized_path)
        if full_path is None:
            return Response("", mimetype="application/xml", status=403)
        if not os.path.lexists(full_path):
            return Response("", mimetype="application/xml", status=404)
        try:
            if os.path.isdir(full_path):
                os.rmdir(full_path)
            else:
                os.remove(full_path)
        except OSError as e:
            # A client shows the item as gone on a 2xx, so a refusal (a folder
            # that is not empty, no permission) must not be reported as success.
            app.logger.warning(f"WebDAV DELETE {sanitized_path} refused: {e}")
            return Response("", mimetype="application/xml", status=409)
        res = Response()
        return res

    if request.method == "MOVE":
        # Validate source path
        is_valid_src, sanitized_src = sanitize_path(request.path)
        if not is_valid_src or sanitized_src == "/":
            return Response("", mimetype="application/xml", status=403)

        # Validate destination path
        destination = request.headers.get("Destination", "")
        if not destination:
            return Response("", mimetype="application/xml", status=400)

        # Extract path from destination header (format: http://host/path or /path)
        if destination.startswith("http://") or destination.startswith("https://"):
            destination = destination[destination.find("/", 8) :]
        elif not destination.startswith("/"):
            destination = "/" + destination

        is_valid_dst, sanitized_dst = sanitize_path(destination)
        if not is_valid_dst or sanitized_dst == "/":
            return Response("", mimetype="application/xml", status=403)

        full_src = safe_under_base(WEBDAV_BASE_PATH, sanitized_src)
        full_dst = safe_under_base(WEBDAV_BASE_PATH, sanitized_dst)
        if full_src is None or full_dst is None:
            return Response("", mimetype="application/xml", status=403)
        if not os.path.lexists(full_src):
            return Response("", mimetype="application/xml", status=404)
        try:
            os.rename(full_src, full_dst)
        except OSError as e:
            # RFC 4918 answers a MOVE the target cannot take (a missing parent
            # collection, no permission) with 409; a 2xx would show it renamed.
            app.logger.warning(f"WebDAV MOVE {sanitized_src} -> {sanitized_dst} refused: {e}")
            return Response("", mimetype="application/xml", status=409)
        res = Response(status=200)
        return res

    if request.method == "PUT":
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid or sanitized_path == "/":
            return Response("", mimetype="application/xml", status=403)

        # Block writes to PGNs directory
        if sanitized_path.find("/PGNs/") >= 0:
            return Response("", mimetype="application/xml", status=404)

        full_path = safe_under_base(WEBDAV_BASE_PATH, sanitized_path)
        if full_path is None:
            return Response("", mimetype="application/xml", status=403)
        try:
            # Create parent directories if needed
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "wb") as f:
                # nosemgrep: request-data-write - full_path is contained by safe_under_base
                f.write(request.data)

            # NOTE: a DGT Centaur legacy feature used to interpret an uploaded
            # "777.txt" as a list of paths to chmod 0o777. It was removed: nothing
            # in Universal-Chess needs it, and its only effect was to make files
            # world-writable, which hands anyone with brief write access a
            # persistence foothold. A PUT now just stores the file like any other.
        except OSError as e:
            app.logger.warning(f"WebDAV PUT {sanitized_path} failed: {e}")
            return Response("", mimetype="application/xml", status=500)

        res = Response(status=201)
        return res

    if request.method == "MKCOL":
        # Makes a folder
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid or sanitized_path == "/":
            return Response("", mimetype="application/xml", status=403)
        full_path = safe_under_base(WEBDAV_BASE_PATH, sanitized_path)
        if full_path is None:
            return Response("", mimetype="application/xml", status=403)
        try:
            os.makedirs(full_path, exist_ok=True)
        except OSError as e:
            app.logger.warning(f"WebDAV MKCOL {sanitized_path} failed: {e}")
            return Response("", mimetype="application/xml", status=500)
        res = Response()
        return res

    if request.method == "LOCK":
        # Validate path
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid:
            return Response("", mimetype="application/xml", status=403)

        # Extract lock data from request
        s = str(request.data)

        def extract_xml_tag(content, tag):
            start_tag = "<D:" + tag + ">"
            end_tag = "</D:" + tag + ">"
            start_idx = content.find(start_tag)
            if start_idx < 0:
                return ""
            start_idx += len(start_tag)
            end_idx = content.find(end_tag, start_idx)
            if end_idx < 0:
                return ""
            return content[start_idx:end_idx]

        locktype = escape_xml(extract_xml_tag(s, "locktype"))
        lockscope = escape_xml(extract_xml_tag(s, "lockscope"))
        lockowner = escape_xml(extract_xml_tag(s, "owner"))
        safe_path = escape_xml(sanitized_path)

        # Build lock response XML
        lock_response = []
        lock_response.append("<D:response>")
        # safe_path is escape_xml(sanitized_path); this is WebDAV XML, not HTML.
        # nosemgrep: python.django.security.injection.raw-html-format.raw-html-format,python.flask.security.injection.raw-html-concat.raw-html-format
        lock_response.append("<D:href>" + safe_path + "</D:href>")
        lock_response.append("<D:propstat>")
        lock_response.append("<D:prop>")
        lock_response.append("<D:lockdiscovery>")
        lock_response.append("<D:activelock>")
        lock_response.append(locktype)
        lock_response.append(lockscope)
        lock_response.append("<D:depth>Infinity</D:depth>")
        lock_response.append(lockowner)
        lock_response.append("<D:timeout>Second-3600</D:timeout>")
        lock_response.append("<D:locktoken>")
        lock_response.append(
            "<D:href>opaquelocktoken:e71d4fae-5dec-22d6-fea5-00a0c91e6be4</D:href>"
        )
        lock_response.append("</D:locktoken>")
        lock_response.append("</D:activelock>")
        lock_response.append("</D:lockdiscovery>")
        lock_response.append("</D:prop>")
        lock_response.append("<D:status>HTTP/1.1 200 OK</D:status>")
        lock_response.append("</D:propstat>")
        lock_response.append("</D:response>")

        xml_response = build_multistatus_xml(["\n".join(lock_response)])
        return Response(xml_response, mimetype="application/xml", status=207)

    if request.method == "UNLOCK":
        return Response("", mimetype="text/html", status=204)

    if request.method == "PROPPATCH":
        # Validate path
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid:
            return Response("", mimetype="application/xml", status=403)

        # Build simple success response
        prop_response = []
        prop_response.append("<D:response>")
        # escape_xml is applied; this is WebDAV XML, not HTML.
        # nosemgrep: python.django.security.injection.raw-html-format.raw-html-format,python.flask.security.injection.raw-html-concat.raw-html-format
        prop_response.append("<D:href>" + escape_xml(sanitized_path) + "</D:href>")
        prop_response.append("<D:propstat>")
        prop_response.append("<D:status>HTTP/1.1 200 OK</D:status>")
        prop_response.append("</D:propstat>")
        prop_response.append("</D:response>")

        xml_response = build_multistatus_xml(["\n".join(prop_response)])
        return Response(xml_response, mimetype="application/xml", status=207)

    if request.method == "GET":
        # a webdav request
        is_valid, sanitized_path = sanitize_path(request.path)
        if not is_valid:
            return Response("", mimetype="text/plain", status=403)

        if _names_stored_game_file(sanitized_path):
            game_id = extract_game_id_from_path(sanitized_path)
            if game_id is None:
                return Response("", mimetype="text/plain", status=404)

            pgn_string = generate_pgn_string(game_id)
            if pgn_string is None:
                return Response("", mimetype="text/plain", status=404)

            return Response(pgn_string, mimetype="application/xml", status=207)
        if _is_webdav_client():
            full_path = safe_under_base(WEBDAV_BASE_PATH, sanitized_path)
            if full_path is None:
                return Response("", mimetype="text/plain", status=403)
            try:
                if os.path.isfile(full_path):
                    with open(full_path, "rb") as f:
                        contents = f.read()
                    resp = Response(contents, mimetype="application/binary", status=200)
                    return resp
                return Response("", mimetype="text/plain", status=404)
            except OSError as e:
                app.logger.warning(f"WebDAV GET {sanitized_path} failed: {e}")
                return Response("", mimetype="text/plain", status=500)

    return None


@app.route("/", methods=["GET"])
def index():
    """Serve the certificate install page over plain HTTP, and the React app otherwise.

    The board's address over plain HTTP is where a device that does not yet
    trust the board's certificate lands, and the app's bundle is HTTPS-only.
    nginx forwards ``X-Forwarded-Proto: http`` from its port-80 listener; over
    HTTPS, or reached directly with no forwarded scheme (development), the root
    is the app. The install page has no other address. The React build is
    required; there is no legacy fallback.
    """
    if request.headers.get("X-Forwarded-Proto") == "http":
        return _certificate_install_page()
    react_dir = get_react_app_dir()
    if react_dir:
        return send_file(react_dir / "index.html")
    # The legacy Jinja UI was removed; the React build must be present.
    raise ServiceUnavailable


@app.route("/assets/<path:filename>")
def react_assets(filename):
    """Serve React app static assets (JS, CSS, etc.)."""
    react_dir = get_react_app_dir()
    if not react_dir:
        raise NotFound
    return send_from_directory(react_dir / "assets", filename)


@app.route("/icons/<path:filename>")
def react_icons(filename):
    """Serve React app icons."""
    react_dir = get_react_app_dir()
    if not react_dir:
        raise NotFound
    return send_from_directory(react_dir / "icons", filename)


@app.route("/manifest.json")
def react_manifest():
    """Serve React app PWA manifest."""
    react_dir = get_react_app_dir()
    if not react_dir:
        raise NotFound
    return send_from_directory(react_dir, "manifest.json")


@app.route("/sw.js")
def react_service_worker():
    """Serve React app service worker."""
    react_dir = get_react_app_dir()
    if not react_dir:
        raise NotFound
    return send_from_directory(react_dir, "sw.js")


@app.route("/fen")
def fen():
    return get_current_placement()


@app.route("/deletegame/<gameid>", methods=["POST"])
@requires_auth
def deletegame(gameid):
    session = get_db_session()
    try:
        stmt = delete(models.GameMove).where(models.GameMove.gameid == gameid)
        session.execute(stmt)
        stmt = delete(models.Game).where(models.Game.id == gameid)
        session.execute(stmt)
        session.commit()
    finally:
        session.close()
    return "ok"


@app.route("/api/games/delete", methods=["POST"])
@requires_auth
def api_games_bulk_delete():
    """Delete many stored games in one authenticated request.

    Body: ``{"ids": [int, ...]}`` with at least one positive integer id. Matching
    ``GameMove`` rows are removed before their ``Game`` rows (same order as
    ``/deletegame/<id>``). Unknown ids are skipped so a stale selection does not
    fail the batch. Response: ``{"success": true, "deleted": <count>}`` where
    ``deleted`` is how many game rows were removed.
    """
    body = request.get_json(silent=True) or {}
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        abort(400)
    ids: list[int] = []
    for value in raw_ids:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            abort(400)
        ids.append(value)

    session = get_db_session()
    try:
        # Distinct so a duplicated id in the body cannot inflate the count.
        unique_ids = list(dict.fromkeys(ids))
        move_stmt = delete(models.GameMove).where(models.GameMove.gameid.in_(unique_ids))
        session.execute(move_stmt)
        game_stmt = delete(models.Game).where(models.Game.id.in_(unique_ids))
        result = session.execute(game_stmt)
        session.commit()
        deleted = int(result.rowcount or 0)
    finally:
        session.close()
    return jsonify({"success": True, "deleted": deleted})


def _whole_number_or_404(segment):
    """``segment`` as an int, or abort 404 when it is not a whole number.

    Converted here rather than by Flask's ``<int:...>`` converter, because a
    converter miss falls through to the React catch-all and answers 200 with
    ``index.html``.
    """
    try:
        return int(segment)
    except ValueError:
        abort(404)


@app.route("/getgames/<page>")
@requires_auth
def getGames(page):
    """Return page ``page`` of the stored games, 10 per page, newest first.

    Requires a login, as every read of a stored game does: a record names both
    players and dates the game, so open reads told anyone on the network who
    plays on the board and when. A page that is not a whole number is 404; a
    database failure raises and is answered as a server error.
    """
    page = _whole_number_or_404(page)
    session = get_db_session()
    try:
        gamedata = session.execute(_select_game_summaries().order_by(models.Game.id.desc())).all()
        t = (page * 10) - 10
        games = {}
        for x in range(10):
            if x + t < len(gamedata):
                games[x] = build_gameitem_from_gamedata(gamedata[x + t])
        return jsonify(games)
    finally:
        session.close()


@app.route("/api/games", methods=["GET"])
@requires_auth
def api_games_list():
    """Return every stored game's summary, newest first.

    The web Games page groups games by month in a side-nav, which needs the full
    set of dates rather than one paginated slice. This returns the same per-game
    summary as /getgames (via build_gameitem_from_gamedata) for all games in one
    array so the client can bucket them. Requires a login like /getgames: a
    summary holds no secret, but it names the players and dates the game. Shape:
        {"games": [{"id", "created_at", "source", "event", "site", "round",
                     "white", "black", "result", "status", "practice"}, ...]}
    """
    session = get_db_session()
    try:
        gamedata = session.execute(_select_game_summaries().order_by(models.Game.id.desc())).all()
        games = [build_gameitem_from_gamedata(row) for row in gamedata]
        return jsonify({"games": games})
    finally:
        session.close()


@app.route("/engines")
def engines():
    # Return a list of engines and uci files. Essentially the contents our our engines folder
    files = {}
    enginepath = get_engine_path()
    enginefiles = os.listdir(enginepath)
    for x, f in enumerate(enginefiles):
        files[x] = str(f)
    return jsonify(files)


@app.route("/uploadengine", methods=["POST"])
@requires_auth
def uploadengine():
    file = request.files.get("file")
    if file is None or file.filename == "":
        abort(400)
    target = resolve_engine_file(file.filename)
    if target is None:
        abort(400)
    file.save(str(target))
    # Engines are executed, so they need the execute bit, but must not be
    # world-writable (0o777 previously allowed any local user to replace the
    # binary). 0o755: owner-writable, group/other read+execute only.
    os.chmod(str(target), 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # engine needs the exec bit; 0o755 is least-permissive; path contained by safe_under_base
    return "ok"


@app.route("/delengine/<enginename>", methods=["POST"])
@requires_auth
def delengine(enginename):
    target = resolve_engine_file(enginename)
    if target is None or not target.is_file():
        abort(404)
    os.remove(str(target))
    return "ok"


@app.route("/getpgn/<gameid>")
@requires_auth
def makePGN(gameid):
    """Export the PGN of stored game ``gameid``; requires a login like /getgames."""
    pgn_string = generate_pgn_string(int(gameid))
    if pgn_string is None:
        return "", 404
    return pgn_string


@app.route("/api/games/<int:gameid>/positions")
@requires_auth
def api_game_positions(gameid):
    """Return authoritative per-ply positions for a stored game.

    Requires a login like /getgames, since the positions are the stored game.

    Response: ``{"chess960": bool, "start_fen": str,
                 "positions": [{"fen", "san", "uci", "eval", "best_move"}]}``
    with the start first.

    ``eval`` is the stored centipawn evaluation from White's perspective for the
    position after that ply (+/-10000 for forced mate) and ``best_move`` the
    engine's UCI recommendation, both NULL when the ply was never analysed. They
    come from the board's own analysis: the browser no longer ships an engine,
    so this is the source for the review page's eval chart and best-move arrow.

    The web analysis view navigates and lists a game's history by these
    server-computed FENs instead of replaying the PGN in the browser; the web no
    longer uses chess.js at all. Using python-chess as the single source of truth
    keeps both variants correct (chess.js mis-computes Chess960 castling). The
    FENs are the ones python-chess recorded per move; SAN is recomputed on a
    variant-aware board so a 960 castle reads as ``O-O``/``O-O-O``. 404 when the
    game or its moves are absent.
    """
    session = get_db_session()
    try:
        game = session.query(models.Game).filter(models.Game.id == gameid).first()
        if game is None:
            return jsonify({"error": "not_found"}), 404

        chess960 = bool(getattr(game, "chess960", False))
        move_rows = session.execute(
            select(
                models.GameMove.move,
                models.GameMove.fen,
                models.GameMove.eval_score,
                models.GameMove.best_move,
            )
            .where(models.GameMove.gameid == gameid)
            .order_by(models.GameMove.id)
        ).all()
        if not move_rows:
            return jsonify({"error": "not_found"}), 404

        # The initial-position row has an empty move; its FEN is the start. Fall
        # back to the game's stored start_fen (960 games) or the first row's FEN.
        played = [r for r in move_rows if r[0]]
        initial_row = next((r for r in move_rows if not r[0]), None)
        start_fen = (
            getattr(game, "start_fen", None)
            or (initial_row[1] if initial_row is not None else None)
            or (played[0][1] if played else chess.STARTING_FEN)
        )

        board = chess.Board(start_fen, chess960=chess960)
        initial_eval = initial_row[2] if initial_row is not None else None
        initial_best = initial_row[3] if initial_row is not None else None
        positions = [
            {
                "fen": board.fen(),
                "san": None,
                "uci": None,
                "eval": initial_eval,
                "best_move": initial_best,
            }
        ]
        for move_uci, stored_fen, eval_score, best_move in played:
            try:
                move = chess.Move.from_uci(move_uci)
            except ValueError:
                # A corrupt UCI can't be replayed; stop at the last good position
                # rather than fabricating one.
                break
            # SAN needs the pre-move board; the authoritative resulting FEN is the
            # stored one. If the move is illegal for this board (corrupt data),
            # fall back to the UCI text so the row still renders.
            try:
                san = board.san(move)
            except (ValueError, AssertionError):
                san = move_uci
            board.push(move)
            positions.append(
                {
                    "fen": stored_fen or board.fen(),
                    "san": san,
                    "uci": move_uci,
                    # NULL stays NULL: an unanalysed ply must draw a gap in the
                    # chart, not a point at 0.0 (a real "dead equal" evaluation).
                    "eval": eval_score,
                    "best_move": best_move,
                }
            )

        return jsonify({"chess960": chess960, "start_fen": start_fen, "positions": positions})
    finally:
        session.close()


@app.route("/logo")
def logo_image():
    """Serve the knight logo for the web UI (navbar, About card).

    Prefers the transparent PNG head crop so the white-bodied knight reads on the
    purple navbar and light cards; falls back to the 1-bit board bitmap, then the
    bundled icon, if the PNG is not present (e.g. an older install).
    """
    png_path = get_resource_path("knight_logo.png")
    if os.path.exists(png_path):
        return send_file(png_path, mimetype="image/png")
    bmp_path = get_resource_path("knight_logo.bmp")
    if os.path.exists(bmp_path):
        return send_file(bmp_path, mimetype="image/bmp")
    return redirect(url_for("static", filename="icons/icon.svg"))


# Piece images are generated from SVGs on-demand (lazy-loaded and cached)
# The size matches the original PNG pieces for video frame generation
_piece_images: Lazy[dict[str, Image.Image]] = Lazy(lambda: get_piece_images(size=120))


def _get_piece_images() -> dict[str, Image.Image]:
    """Lazy-load piece images from SVG generation.

    Returns:
        Dictionary mapping FEN piece characters to PIL Images.

    """
    return _piece_images.get()


logo = Image.open(str(pathlib.Path(__file__).parent.resolve()) + "/../web/static/logo_mods_web.png")


class EpaperSnapshotCache:
    """The e-paper snapshot the classic Chromecast frame shows, decoded on demand.

    Deliberately NOT primed at import: the board rewrites EPAPER_STATIC_JPG in
    place on every panel refresh, so decoding it at import could observe a
    half-written file and raise UnidentifiedImageError -- which at module scope
    kills the web process before it binds its port (seen on a board, recovered
    only by systemd's Restart=always). :meth:`current` reloads on an mtime change
    or an empty cache and handles a failed decode. Guarded by
    test_web_app_import_safety.
    """

    def __init__(self) -> None:
        """Create an empty cache; nothing is read until the first frame."""
        self._mtime = -1
        self._image: Image.Image | None = None

    def current(self) -> Image.Image:
        """Return the snapshot, reloaded if the file changed since the last frame.

        A snapshot that cannot be read keeps the last one decoded, or a blank
        frame when none has been.
        """
        try:
            mtime = os.stat(EPAPER_STATIC_JPG)[8]
            if mtime != self._mtime or self._image is None:
                with Image.open(EPAPER_STATIC_JPG) as snapshot:
                    self._image = snapshot.convert("RGB").copy()
                self._mtime = mtime
        except (OSError, UnidentifiedImageError) as e:
            app.logger.warning("Could not load e-paper snapshot for Chromecast classic mode: %s", e)
            if self._image is None:
                self._image = Image.new(mode="RGB", size=(400, 360), color=(255, 255, 255))
        return self._image


_epaper_snapshot = EpaperSnapshotCache()

# /video frame production is change-driven, not clock-driven. A 1920x1080 JPEG
# render takes longer than a frame interval on the board's single ARMv6 core, so
# rendering every tick pegged the core and starved the rest of the web server
# whenever any client (Chromecast, the board-control page, OBS) was connected.
# Instead a cheap fingerprint (position, plus the e-paper snapshot mtime for the
# classic layout) decides when a frame actually changed; unchanged frames reuse
# the cached JPEG. POLL is how quickly a move becomes a new frame; KEEPALIVE is
# the longest gap between frames sent on an idle board so Chromecast's LIVE
# receiver and <img>-based MJPEG viewers keep their connection open.
VIDEO_POLL_INTERVAL_SECONDS = 0.2
VIDEO_KEEPALIVE_SECONDS = 1.0

# Canonical 16:9 render size. Chromecast and OBS use the full size; the
# in-browser board-control view requests a smaller width (?w=) to cut JPEG
# encode and transfer cost. Width is clamped to [MIN, NATIVE]; upscaling is
# never done (a larger request just gets native).
VIDEO_NATIVE_WIDTH = 1920
VIDEO_NATIVE_HEIGHT = 1080
VIDEO_MIN_WIDTH = 320
VIDEO_JPEG_QUALITY = 30

try:
    _VIDEO_RESAMPLE = Image.Resampling.BILINEAR
except AttributeError:  # Pillow < 9.1
    _VIDEO_RESAMPLE = Image.BILINEAR


def _video_target_dimensions(requested_width) -> tuple[int, int]:
    """Clamp a requested frame width to a sane 16:9 (width, height).

    Returns the canonical 1920x1080 when no/invalid width is requested. A
    smaller width reduces encode and transfer cost; the height is derived to
    preserve the 16:9 aspect so the receiver never letterboxes or stretches.
    An out-of-range or non-numeric request is clamped (or falls back) rather
    than raising, because the value comes straight from a query string.
    """
    if requested_width is None:
        return VIDEO_NATIVE_WIDTH, VIDEO_NATIVE_HEIGHT
    try:
        width = int(requested_width)
    except (TypeError, ValueError):
        return VIDEO_NATIVE_WIDTH, VIDEO_NATIVE_HEIGHT
    width = max(VIDEO_MIN_WIDTH, min(width, VIDEO_NATIVE_WIDTH))
    height = round(width * VIDEO_NATIVE_HEIGHT / VIDEO_NATIVE_WIDTH)
    return width, height


def _epaper_snapshot_mtime():
    """Return the e-paper snapshot mtime, or None when it is absent.

    Cheap change signal for the classic layout, which composites the latest
    e-paper JPEG beside the board. Uses the stat tuple's index 8 (st_mtime) to
    match _render_classic_cast_frame's own snapshot-cache check, so the
    fingerprint and the render agree on what "changed" means. None (file
    missing) is a stable value, so a missing snapshot does not by itself force
    re-renders.
    """
    try:
        return os.stat(EPAPER_STATIC_JPG)[8]
    except OSError:
        return None


def _video_frame_fingerprint(source, fen):
    """Signature of everything that affects a rendered frame for ``source``.

    A frame is re-rendered only when this value changes, which is what lets an
    idle board cost ~0 CPU. The position affects both layouts; the classic
    layout additionally composites the e-paper snapshot, so its mtime
    participates only there - including it for live_board would force needless
    re-renders on every e-paper refresh.
    """
    if source == "classic":
        return (source, fen, _epaper_snapshot_mtime())
    return (source, fen)


class _VideoFrameCache:
    """Render-once-per-change JPEG cache shared by all /video clients.

    Concurrent clients at the same key (e.g. Chromecast plus the board-control
    page) share a single render: the first to observe a new fingerprint renders
    and stores the encoded bytes under the lock; the rest reuse it. CPU cost
    therefore tracks how often the board changes, not how many clients are
    connected. Rendering runs under the lock because the classic layout also
    reads/writes the e-paper snapshot cache; serializing renders on a
    single-core board is no loss and removes that latent data race.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._frames = {}  # key -> (fingerprint, jpeg_bytes)

    def get(self, key, fingerprint, render):
        """Return (jpeg_bytes, rendered).

        rendered is True when ``render`` was invoked (the fingerprint changed),
        letting the caller distinguish a fresh frame from a keepalive reuse.
        """
        with self._lock:
            cached = self._frames.get(key)
            if cached is not None and cached[0] == fingerprint:
                return cached[1], False
            jpeg = render()
            self._frames[key] = (fingerprint, jpeg)
            return jpeg, True


_video_frame_cache = _VideoFrameCache()


def _selected_chromecast_video_source() -> str:
    """Resolve the requested /video source.

    Bare /video is the long-standing classic feed. The Live Board checkbox is
    applied by Chromecast starts through an explicit source query parameter.
    """
    source = (request.args.get("source") or "").strip().lower()
    if source in CAST_SOURCES:
        return source
    return SOURCE_CLASSIC


def _render_live_board_frame(curfen, piece_images):
    """Render the refreshed Chromecast frame: Live Board content only.

    Built in RGB (not RGBA): pieces are pasted using their own alpha as the mask,
    so no full-image alpha channel is needed and the expensive per-frame
    RGBA->RGB convert before JPEG encoding is avoided.
    """
    image = Image.new(mode="RGB", size=(1920, 1080), color=(18, 18, 18))
    draw = ImageDraw.Draw(image)
    sqsize = 130.9
    board_width = int(8 * sqsize + 32)
    x_offset = int((1920 - board_width) / 2)
    y_offset = 0

    draw.rectangle(
        [(x_offset, 0), (x_offset + board_width, 1080)],
        fill=(33, 33, 33),
        outline=(33, 33, 33),
    )
    draw.rectangle(
        [(x_offset + 9, 9), (x_offset + board_width - 9, 1071)],
        fill=(225, 225, 225),
        outline=(225, 225, 225),
    )
    draw.rectangle(
        [(x_offset + 12, 12), (x_offset + board_width - 13, 1067)],
        fill=(33, 33, 33),
        outline=(33, 33, 33),
    )

    draw_chess_board(draw, x_offset, y_offset, sqsize)
    render_chess_pieces(image, curfen, piece_images, x_offset, 16, sqsize)
    return image


def _render_classic_cast_frame(curfen, piece_images):
    """Render the classic Chromecast frame with e-paper image beside the board.

    Built in RGB (see _render_live_board_frame): the board pieces and the logo
    are pasted with their own alpha masks, and the e-paper snapshot has no alpha,
    so the full-image RGBA->RGB convert is unnecessary.
    """
    x_offset = 345
    y_offset = 16
    sqsize = 130.9

    image = Image.new(mode="RGB", size=(1920, 1080), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle(
        [(x_offset, 0), (x_offset + 1329 - 100, 1080)], fill=(33, 33, 33), outline=(33, 33, 33)
    )
    draw.rectangle(
        [(x_offset + 9, 9), (x_offset + 1220 - 149, 1071)],
        fill=(225, 225, 225),
        outline=(225, 225, 225),
    )
    draw.rectangle(
        [(x_offset + 12, 12), (x_offset + 1216 - 149, 1067)],
        fill=(33, 33, 33),
        outline=(33, 33, 33),
    )

    draw_chess_board(draw, x_offset, 0, sqsize)
    render_chess_pieces(image, curfen, piece_images, x_offset, y_offset, sqsize)

    image.paste(_epaper_snapshot.current(), (x_offset + 1216 - 130, 635))
    image.paste(logo, (x_offset + 1216 - 130, 0), logo)
    return image


def _encode_video_jpeg(image, dimensions):
    """Resize (if needed) and JPEG-encode a rendered RGB frame.

    Frames render at native 1920x1080; a smaller client gets a single downscale
    here. BILINEAR is enough for the large flat board regions and far cheaper
    than higher-order filters on an ARMv6 core.
    """
    if (image.width, image.height) != tuple(dimensions):
        image = image.resize(tuple(dimensions), _VIDEO_RESAMPLE)
    output = io.BytesIO()
    image.save(output, "JPEG", quality=VIDEO_JPEG_QUALITY)
    return output.getvalue()


def _render_encoded_frame(source, curfen, piece_images, dimensions):
    """Render the requested layout for ``source`` and return JPEG bytes.

    Pure given its inputs, which is what makes the change-detection cache and
    its tests straightforward: identical inputs always yield the same frame.
    """
    if source == "classic":
        image = _render_classic_cast_frame(curfen, piece_images)
    else:
        image = _render_live_board_frame(curfen, piece_images)
    return _encode_video_jpeg(image, dimensions)


def _build_multipart_frame(jpeg: bytes) -> bytes:
    """Wrap encoded JPEG bytes as one multipart/x-mixed-replace part."""
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"Content-Length: " + f"{len(jpeg)}".encode() + b"\r\n"
        b"\r\n" + jpeg + b"\r\n"
    )


def generateVideoFrame(source="classic", dimensions=(VIDEO_NATIVE_WIDTH, VIDEO_NATIVE_HEIGHT)):
    """Yield an MJPEG stream, re-rendering only when the frame content changes.

    The board position is polled every VIDEO_POLL_INTERVAL_SECONDS so a move
    becomes a new frame quickly, but a frame is encoded only when the
    fingerprint changes (see _video_frame_fingerprint / _VideoFrameCache). When
    nothing changes, the cached JPEG is re-sent at most every
    VIDEO_KEEPALIVE_SECONDS to keep Chromecast's LIVE receiver and <img>-based
    viewers connected - no render or re-encode happens for that keepalive. An
    idle board therefore performs essentially no work regardless of how many
    clients are connected.

    source and dimensions are resolved by the caller (the view) so the generator
    never touches the request context while streaming.
    """
    piece_images = _get_piece_images()
    key = (source, tuple(dimensions))

    last_sent = 0.0
    while True:
        loop_started = time.monotonic()
        curfen = parse_fen_to_board_string(get_current_fen())
        fingerprint = _video_frame_fingerprint(source, curfen)
        render = functools.partial(_render_encoded_frame, source, curfen, piece_images, dimensions)
        jpeg, rendered = _video_frame_cache.get(key, fingerprint, render)

        now = time.monotonic()
        if rendered or (now - last_sent) >= VIDEO_KEEPALIVE_SECONDS:
            yield _build_multipart_frame(jpeg)
            last_sent = now

        elapsed = time.monotonic() - loop_started
        remaining = VIDEO_POLL_INTERVAL_SECONDS - elapsed
        if remaining > 0:
            time.sleep(remaining)


# Buttons the interactive board-control page may press. Mirrors
# board.INJECTABLE_KEYS but kept local so the web process validates names without
# importing the board/hardware modules. LONG_PLAY is intentionally absent: it is
# a derived hold gesture, not a real button; a PLAY long-press (shutdown) is
# reached via long_press=True, never as a tap.
_REMOTE_KEYS = frozenset({"BACK", "TICK", "UP", "DOWN", "HELP", "PLAY"})

# Shape of a UCI move the interactive board-control page may play: two squares
# and an optional promotion piece (e.g. "e2e4" or "e7e8q"). This validates the
# form only; legality for the current position is decided authoritatively by the
# board's GameManager, which rejects out-of-turn or illegal moves.
_UCI_MOVE_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")


@app.route("/video")
def video_feed():
    source = _selected_chromecast_video_source()
    dimensions = _video_target_dimensions(request.args.get("w"))
    return Response(
        stream_with_context(generateVideoFrame(source, dimensions)),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
        },
    )


def _read_epaper_snapshot_bytes():
    """Return the e-paper snapshot JPEG bytes, or None if absent/mid-write.

    The board rewrites ``web/static/epaper.jpg`` in place on every panel refresh,
    so a read can catch a truncated file. A cheap SOI/EOI marker check rejects a
    partial read (the caller retries on the next poll) without the cost of a full
    image decode.
    """
    try:
        with open(EPAPER_STATIC_JPG, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if len(data) < 4 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
        return None
    return data


@app.route("/screen.jpg")
def screen_snapshot():
    """Return the board's current e-paper snapshot as a single JPEG.

    Replaces the former ``/screen`` MJPEG (``multipart/x-mixed-replace``) stream,
    which does not render inside an ``<img>`` on iPad Safari. The board rewrites
    ``web/static/epaper.jpg`` on every panel refresh and pushes an
    ``epaper_changed`` SSE event; the board-control page reloads this endpoint
    (with a cache-busting ``?t=<mtime>``) on each event. That makes the live
    mirror a sequence of discrete, cache-safe image loads instead of a held-open
    stream.

    Returns 503 when the snapshot is absent (stopped board) or was caught
    mid-write, so the client simply retries on the next event rather than
    rendering a broken image.
    """
    data = _read_epaper_snapshot_bytes()
    if data is None:
        abort(503)
    return Response(
        data,
        mimetype="image/jpeg",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.route("/api/board/key", methods=["POST"])
@requires_auth
def api_board_key():
    """Press one of the board's physical buttons. Requires authentication.

    Backs the interactive board-control page. Forwards a ``key_press`` command to
    the main process, which injects it onto the board's key queue so it is
    handled exactly like a physical press. ``long_press`` reproduces a held
    button (e.g. PLAY long-press starts the shutdown countdown). Rejects unknown
    buttons; a short tap can never trigger the shutdown gesture because that
    requires an explicit long press of PLAY.

    Body: {"key": "BACK"|"TICK"|"UP"|"DOWN"|"HELP"|"PLAY", "long_press": bool}
    """
    body = request.get_json(silent=True) or {}
    key = (body.get("key") or "").strip().upper()
    if key not in _REMOTE_KEYS:
        return jsonify({"success": False, "error": "Unknown key"}), 400
    long_press = bool(body.get("long_press"))

    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("key_press", {"key": key, "long_press": long_press})
    if sent:
        action = "Long-pressed" if long_press else "Pressed"
        return jsonify({"success": True, "message": f"{action} {key}"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/board/move", methods=["POST"])
@requires_auth
def api_board_move():
    """Play a move from the interactive board-control page. Requires authentication.

    Forwards a ``make_move`` command to the main process, which applies it through
    the active game exactly like an on-board move, but as a "web move": the
    physical pieces stay put and the board is decoupled until a real piece is
    touched. The move shape is validated here; legality for the current position
    is decided by the board's GameManager (illegal/out-of-turn moves are dropped
    and the browser re-syncs from the live game state).

    Body: {"move": "e2e4"}  (5-char promotion form like "e7e8q" is accepted)
    """
    body = request.get_json(silent=True) or {}
    uci = (body.get("move") or "").strip().lower()
    if not _UCI_MOVE_RE.match(uci):
        return jsonify({"success": False, "error": "Invalid move"}), 400

    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("make_move", {"uci": uci})
    if sent:
        return jsonify({"success": True, "message": f"Played {uci}"})
    return jsonify({"success": False, "error": "Board not running"}), 503


def fenToImage(fen):
    piece_images = _get_piece_images()
    curfen = parse_fen_to_board_string(fen)
    image = Image.new(mode="RGBA", size=(1200, 1080), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle([(0, 0), (1329 - 100, 1080)], fill=(33, 33, 33), outline=(33, 33, 33))
    draw.rectangle([(9, 9), (1220 - 149, 1071)], fill=(225, 225, 225), outline=(225, 225, 225))
    draw.rectangle([(12, 12), (1216 - 149, 1067)], fill=(33, 33, 33), outline=(33, 33, 33))

    x_offset = 0
    y_offset = 16
    sqsize = 130.9
    draw_chess_board(draw, x_offset, 0, sqsize)
    render_chess_pieces(image, curfen, piece_images, x_offset, y_offset, sqsize)

    image.paste(logo, (1216 - 145, 0), logo)
    image = image.resize((400, 360))
    return image


@app.route("/getgif/<gameid>")
@requires_auth
def getgif(gameid):
    """Export a GIF animation of game ``gameid``.

    Requires a login like /getgames, since the animation is the stored game.
    An id that is not a whole number, or no such game, is 404; a database or
    rendering failure raises and is answered as a server error.
    """
    gameid = _whole_number_or_404(gameid)
    session = get_db_session()
    try:
        g = build_chess_game_from_id(session, gameid)
        if not g:
            return "", 404

        imlist = []
        board = g.board()
        imlist.append(fenToImage(board.fen()))
        for move in g.mainline_moves():
            board.push(move)
            imlist.append(fenToImage(board.fen()))

        membuf = io.BytesIO()
        imlist[0].save(
            membuf,
            save_all=True,
            append_images=imlist[1:],
            optimize=False,
            duration=1000,
            loop=0,
            format="gif",
        )
        membuf.seek(0)
        return send_file(membuf, mimetype="image/gif")
    finally:
        session.close()


# ==============================================================================
# Settings API
# ==============================================================================


def get_all_settings():
    """Read all settings from centaur.ini as a nested dictionary."""
    import configparser

    from universalchess.board.settings import Settings

    config = configparser.ConfigParser()
    config.read(Settings.configfile)

    result = {}
    for section in config.sections():
        result[section] = dict(config.items(section))

    # Also read from defaults for any missing sections
    defconfig = configparser.ConfigParser()
    defconfig.read(Settings.defconfigfile)
    for section in defconfig.sections():
        if section not in result:
            result[section] = dict(defconfig.items(section))
        else:
            # Merge defaults for missing keys
            for key, value in defconfig.items(section):
                if key not in result[section]:
                    result[section][key] = value

    # Surface the device UI locale from the language service (which normalises an
    # empty/unsupported ini value to a real, renderable locale) so the web app
    # initialises react-i18next to the same language the board renders, rather
    # than trusting the raw ini value. This is an ini read. Live clock, NTP, and
    # USB-gadget probes are not: each forks a process or walks zoneinfo, and only
    # the System tab (GET /api/system/time, GET /api/system/timezone,
    # GET /api/system/timezones) and the Connectivity USB card
    # (GET /api/system/usb-gadget) need them. Putting them here made every
    # Settings open, and every other page that reads /api/settings, wait on work
    # it does not show.
    from universalchess.services.language_service import get_language

    result.setdefault("system", {})["ui_language"] = get_language()

    # Coach settings: expose the non-secret selection (coach_id/coach_provider) and
    # the per-agent model/base_url (namespaced keys pass through from the ini), but
    # never the stored API keys. Each coach API key is redacted to a boolean
    # ``<key>_set`` companion so the settings page (which is not behind auth) cannot
    # leak a secret. The Agents tab reads per-agent config from /api/agents.
    if "game" in result:
        game = result["game"]
        game.setdefault("coach_id", "auto")
        game.setdefault("coach_provider", "none")
        for key in list(game.keys()):
            if _is_coach_api_key(key):
                _redact_secret_key(game, key)

    _redact_legacy_lichess_token(result)
    _redact_account_sections(result)

    return result


def _redact_secret_key(values, key):
    """Blank ``values[key]`` and record its presence in a ``<key>_set`` companion.

    The single convention every secret in this payload follows: the value never
    leaves the server, but the UI still needs to know whether one is stored so it
    can show "token set" instead of an empty field that looks unconfigured.
    Mutates ``values`` in place.
    """
    values[f"{key}_set"] = bool(values.get(key))
    values[key] = ""


def _redact_legacy_lichess_token(result):
    """Blank the legacy ``[lichess] api_token`` in a settings dict.

    /api/settings is an unauthenticated read, so every section it copies out of
    centaur.ini must be checked for secrets. The legacy single-token section
    predates ``account:<type>:<id>`` and is still live: the board reads it, the web
    save path writes it, and ``account_store.migrate_legacy_lichess`` deliberately
    does nothing when the Lichess identity cannot be resolved (offline board with
    no cached username), so the token can persist here indefinitely. Without this,
    any LAN client could read the owner's Lichess token and take over the account.

    Only the token is touched; ``range`` and the cached ``username`` are not
    secrets and the UI needs them.
    """
    if "lichess" not in result:
        return
    if "api_token" not in result["lichess"]:
        return
    _redact_secret_key(result["lichess"], "api_token")


def _redact_account_sections(result):
    """Blank secret fields in ``account:<type>:<id>`` sections of a settings dict.

    /api/settings is a broad, unauthenticated read; account sections carry the
    stored credential (e.g. a Lichess ``api_token``). Each field marked ``secret``
    in the catalog's account-type definition is replaced by an empty value plus a
    boolean ``<key>_set`` companion, mirroring how coach API keys are redacted, so
    the secret never leaves the server while the UI can still show "token set".
    Non-account sections and unknown account types are left untouched.
    """
    from universalchess.menus.catalog import get_catalog
    from universalchess.services import account_store

    catalog = get_catalog()
    for section in list(result.keys()):
        parsed = account_store.parse_section(section)
        if parsed is None:
            continue
        type_id, _ = parsed
        if not catalog.has_account_type(type_id):
            continue
        secret_keys = {f["key"] for f in catalog.account_type(type_id)["fields"] if f.get("secret")}
        for key in list(result[section].keys()):
            if key in secret_keys:
                _redact_secret_key(result[section], key)


def _is_coach_api_key(key: str) -> bool:
    """True for the effective or any per-agent coach API-key storage key.

    Matches ``coach_api_key`` and ``coach_api_key_<agent>`` (but not the ``_set``
    boolean companions, which are not themselves secrets). Used to redact secrets
    from GET responses and to treat a blank key on save as "leave unchanged".
    """
    if key.endswith("_set"):
        return False
    return key == "coach_api_key" or key.startswith("coach_api_key_")


def _drop_redacted_lichess_token(values):
    """Drop a blank ``api_token`` and the UI-only ``api_token_set`` companion.

    GET /api/settings redacts the stored token to an empty string, and the Settings
    page posts every field of the section back on save. Writing that blank through
    would erase the user's token on any unrelated save (changing the rating range,
    toggling sound), so a blank token means "leave unchanged" -- the same rule the
    coach API keys use. An explicit non-empty token still overwrites, so a user can
    set and rotate the token normally.

    ``api_token_set`` is a presence flag invented by the GET; persisting it would
    add a bogus settings key that later merges into reads as if it were real config.

    Must run before :func:`_drop_stale_lichess_username`, which compares the
    incoming token against the stored one: a blank left in place would look like a
    token change and wrongly clear the cached username.

    Returns a new mapping; the input is not mutated.
    """
    result = {key: value for key, value in values.items() if key != "api_token_set"}
    if "api_token" in result and not (result["api_token"] or "").strip():
        del result["api_token"]
    return result


def _drop_stale_lichess_username(config, values):
    """Clear the cached Lichess username when the stored token is changing.

    The username (surfaced as the default human player-name placeholder) belongs
    to the account the previous token authenticated as; a changed token may be a
    different account, so a stale name must not linger. A save that does not
    include ``api_token`` leaves the username untouched.

    Returns a new mapping; the input is not mutated.
    """
    result = dict(values)
    new_token = result.get("api_token")
    if new_token is None:
        return result
    current_token = config.get("lichess", "api_token", fallback="")
    if new_token != current_token:
        result["username"] = ""
    return result


def _translate_game_coach_writes(config, values):
    """Route effective coach key/model/base_url writes to the active provider's slot.

    The settings UI sends a single ``coach_api_key``/``coach_model``/
    ``coach_base_url`` (the active provider's value). Storage is per provider, so
    these are rewritten to the namespaced key for the provider named in this save
    (falling back to the persisted provider), and the flat keys are dropped so they
    never shadow the namespaced layout. Other keys pass through unchanged.

    Returns a new mapping; the input is not mutated.
    """
    from universalchess.managers.game import coach_settings

    result = dict(values)
    provider = result.get("coach_provider")
    if provider is None:
        provider = config.get("game", "coach_provider", fallback="none")

    for base in ("coach_api_key", "coach_model", "coach_base_url"):
        if base not in result:
            continue
        value = result.pop(base)
        for namespaced, namespaced_value in coach_settings.writes_for_effective(
            provider, base, value
        ).items():
            result[namespaced] = namespaced_value
    return result


def save_all_settings(settings_dict, *, broadcast: bool = True) -> None:
    """Save all settings to centaur.ini from a nested dictionary.

    Args:
        settings_dict: Nested dict of settings to save.
        broadcast: If True, broadcast settings_changed event to SSE clients
                   and notify the main process to reload settings.

    Raises:
        SettingsWriteError: centaur.ini could not be written. Nothing is
            broadcast: the listeners would reload the values still on disk and
            the change would look applied.

    """
    import configparser

    from universalchess.board.settings import Settings

    config = configparser.ConfigParser()
    config.read(Settings.configfile)

    for section, submitted_values in settings_dict.items():
        if not config.has_section(section):
            config.add_section(section)
        values = submitted_values
        if section == "lichess":
            values = _drop_redacted_lichess_token(values)
            values = _drop_stale_lichess_username(config, values)
        if section == "game":
            # The UI edits a single effective coach key/model/base_url; route those
            # to the active provider's namespaced slot so switching providers keeps
            # every provider's saved credentials (matching GameSettings.set).
            values = _translate_game_coach_writes(config, values)
            # A blank coach API key means "leave unchanged": the GET never returns
            # the stored secret, so a blank field on save must not wipe it. Drop the
            # UI-only ``_set`` boolean companions as well (they are not stored).
            values = {
                key: value
                for key, value in values.items()
                if not (key.startswith("coach_api_key") and key.endswith("_set"))
                and not (_is_coach_api_key(key) and (value is None or value == ""))
            }
        for key, value in values.items():
            # A JSON boolean is stored as "True"/"False", which str() produces.
            config.set(section, key, str(value))

    Settings.write_config(config)

    if broadcast:
        _broadcast_settings_changed()


@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    """Get all settings from centaur.ini as JSON."""
    settings = get_all_settings()
    return jsonify(settings)


@app.route("/api/settings", methods=["POST"])
@requires_auth
def api_save_settings():
    """Save settings to centaur.ini from JSON body. Requires authentication."""
    settings = request.get_json()
    if not settings:
        return jsonify({"success": False, "error": "No settings provided"}), 400

    save_all_settings(settings)
    return jsonify({"success": True})


@app.route("/api/settings/apply", methods=["POST"])
@requires_auth
def api_apply_settings():
    """Apply saved settings to the running chess board. Requires authentication.

    Sends a hot-reload signal to the main process (the same notification that a
    save emits) rather than restarting the service. A restart would interrupt an
    in-progress game and bounce the board; a hot reload re-reads centaur.ini and
    rebuilds the live display in place.

    Note: a small number of startup-only settings (notably DATABASE.database_uri,
    which binds the DB engine at process start) are NOT picked up by a hot reload
    and still require a manual service restart.
    """
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    notified = notify_main_process_settings_changed()
    if notified:
        return jsonify({"success": True, "message": "Settings reloaded"})
    # The main process may not be running (e.g. board service stopped); the
    # settings are still persisted and will load on next start.
    return jsonify(
        {
            "success": True,
            "message": "Settings saved; board not running to reload",
        }
    )


def _read_coach_config():
    """Build a CoachConfig from centaur.ini (server-side, key never sent to client).

    Shared by the coach endpoints so they all resolve the same provider/key/model
    from settings; the API key stays on the server and is only used to call the
    provider.
    """
    from universalchess.board.settings import Settings
    from universalchess.coaches import registry as coaches
    from universalchess.managers.game import coach_settings
    from universalchess.services.coach import CoachConfig

    # Coach credentials are stored per provider (namespaced keys); resolve the
    # active provider's effective key/model/base_url the same way the board does so
    # web and board agree on which provider is configured.
    storage = {"coach_provider": Settings.read("game", "coach_provider", "none")}
    for key in coach_settings.per_provider_keys():
        storage[key] = Settings.read("game", key, "")
    effective = coach_settings.resolve_effective(storage)

    # The Coach selector is the master switch: "Disabled" (coach id ``off``) turns
    # coaching off no matter how well the agent is configured, so is_configured()
    # returns False and the coach endpoints refuse to call the provider.
    enabled = Settings.read("game", "coach_id", coaches.AUTO) != coaches.OFF

    return CoachConfig(
        provider=effective["coach_provider"],
        api_key=effective["coach_api_key"],
        model=effective["coach_model"],
        base_url=effective["coach_base_url"],
        enabled=enabled,
    )


def _read_agent_config(agent_id):
    """Build a CoachConfig for a specific agent from its namespaced ini slots.

    Used by the Agents tab endpoints (models listing) so a user can test/list
    models for any agent, not only the one currently powering coaching. The API key
    is read server-side and never returned to the client.
    """
    from universalchess.board.settings import Settings
    from universalchess.managers.game import coach_settings
    from universalchess.services.coach import CoachConfig

    def _slot(base):
        return Settings.read("game", coach_settings.namespaced_key(base, agent_id), "")

    return CoachConfig(
        provider=agent_id,
        api_key=_slot(coach_settings.API_KEY_BASE),
        model=_slot(coach_settings.MODEL_BASE),
        base_url=_slot(coach_settings.BASE_URL_BASE),
    )


def _read_notation():
    """Return the user's move notation from centaur.ini, normalized.

    Shared by the coach endpoints so the coach refers to a move in the same
    notation the board/web move list uses. Unknown/empty values fall back to the
    product default.
    """
    from universalchess.board.settings import Settings
    from universalchess.utils.chess_notation import DEFAULT_NOTATION, normalize_notation

    return normalize_notation(Settings.read("game", "notation", DEFAULT_NOTATION))


def _read_player_dicts():
    """Read both players' type/color/engine/elo from centaur.ini for coach selection.

    Returns two mappings shaped like the board's player settings dicts so the
    shared coach helpers (:func:`resolve_human_color`, :func:`resolve_opponent_elo`)
    resolve identically on web and board. ``engine`` is part of that shape because
    ``elo`` names a profile in *that engine's* config, and the opponent's rating
    is read out of the profile rather than out of its identity.
    """
    from universalchess.board.settings import Settings
    from universalchess.players.settings import PLAYER1_SECTION, PLAYER2_SECTION

    def slot(section, default_type, default_color):
        return {
            "type": Settings.read(section, "type", default_type),
            "color": Settings.read(section, "color", default_color),
            "engine": Settings.read(section, "engine", "stockfish"),
            "elo": Settings.read(section, "elo", "Default"),
        }

    return (
        slot(PLAYER1_SECTION, "human", "white"),
        slot(PLAYER2_SECTION, "engine", "black"),
    )


def _read_coach_persona(side_to_move: str, *, is_potential_move: bool):
    """Resolve the coaching persona for a move, mirroring the board's selection.

    Selects the coach (explicit ``coach_id`` or Elo-matched Auto) and returns its
    persona for the move context. Returns None when no coach is available so the
    service falls back to its default voice.
    """
    from universalchess.board.settings import Settings
    from universalchess.coaches import registry as coaches

    player1, player2 = _read_player_dicts()
    coach_id = Settings.read("game", "coach_id", coaches.AUTO)
    return coaches.resolve_persona(
        coach_id,
        coaches.resolve_opponent_elo(player1, player2),
        human_color=coaches.resolve_human_color(player1, player2),
        is_potential_move=is_potential_move,
        side_to_move=side_to_move,
    )


def _read_move_is_opponent(side_to_move: str) -> bool:
    """Whether a played move on ``side_to_move`` is the opponent's, not the player's.

    Uses the same move-context rule as persona selection so the prompt framing and
    the persona always agree: an opponent's move must be explained as the opponent's
    (not addressed as the player's own move). With no single human (engine-vs-engine
    or two humans) a played move is treated as the opponent's, matching
    :func:`select_move_context`.
    """
    from universalchess.coaches import registry as coaches
    from universalchess.coaches.base import MoveContext

    player1, player2 = _read_player_dicts()
    human_color = coaches.resolve_human_color(player1, player2)
    context = coaches.select_move_context(False, side_to_move, human_color)
    return context is MoveContext.OPPONENT_MOVE


def _resolved_coach_id():
    """Return the resolved coach's id (for tip cache keys), or "" when none."""
    from universalchess.board.settings import Settings
    from universalchess.coaches import registry as coaches

    player1, player2 = _read_player_dicts()
    coach_id = Settings.read("game", "coach_id", coaches.AUTO)
    coach = coaches.resolve_coach(coach_id, coaches.resolve_opponent_elo(player1, player2))
    return coach.id if coach is not None else ""


@app.route("/api/agents", methods=["GET"])
def api_agents():
    """List every registered AI agent with its (non-secret) configuration.

    Powers the Agents tab: one entry per built-in and user agent, each carrying its
    display metadata (name/description), its configurable field schema, the stored
    model and (for agents that require one) base URL, ``api_key_set`` -- a boolean
    flag rather than the key itself, so the secret never leaves the server -- and
    ``configured``, true when the agent has its key plus every required setting (so
    the Game > Agent selector can offer configured agents only).
    ``selected`` echoes the agent currently powering coaching (game.coach_provider).

    Response: ``{"agents": [agent], "selected": str}``.
    """
    from universalchess.agents import registry as agents_reg
    from universalchess.board.settings import Settings
    from universalchess.managers.game import coach_settings

    def _slot(agent_id, base):
        return Settings.read("game", coach_settings.namespaced_key(base, agent_id), "")

    agents_out = []
    for info in agents_reg.list_agents():
        agent_id = info["id"]
        api_key_set = bool(_slot(agent_id, coach_settings.API_KEY_BASE))
        base_url = (
            _slot(agent_id, coach_settings.BASE_URL_BASE) if info.get("requires_base_url") else ""
        )
        # An agent is offerable in the Game > Agent selector only once it can power
        # the coach: an API key plus a base URL for agents that require one. The
        # frontend uses this to list configured agents only.
        configured = api_key_set and (not info.get("requires_base_url") or bool(base_url))
        agents_out.append(
            {
                **info,
                "api_key_set": api_key_set,
                "configured": configured,
                "model": _slot(agent_id, coach_settings.MODEL_BASE),
                "base_url": base_url,
            }
        )
    return jsonify(
        {
            "agents": agents_out,
            "selected": Settings.read("game", "coach_provider", "none"),
        }
    )


# Uses POST, not DELETE: the app's WebDAV before_request (handle_preflight)
# intercepts every DELETE app-wide and demands WebDAV auth, so REST routes cannot
# use that verb (see the engine/profile endpoints for the same reason).
@app.route("/api/agents/<agent_id>/clear-key", methods=["POST"])
@requires_auth
def api_clear_agent_key(agent_id):
    """Clear the stored API key for one agent.

    The GET never returns the stored secret and a blank key on save means "leave
    unchanged", so the normal save path cannot remove a key. This explicit endpoint
    clears the agent's namespaced API-key slot (leaving its model and base URL
    intact) so a mistyped or rotated key can be deleted. ``agent_id`` is validated
    against the registry so the route cannot be used to write an arbitrary settings
    key. Broadcasts the same settings-changed notifications as a save so the board
    and other clients reload and drop the now-unconfigured agent.

    Response: ``{"ok": true}``, or ``{"error": "unknown_agent"}`` (404).
    """
    from universalchess.agents import registry as agents_reg
    from universalchess.board.settings import Settings
    from universalchess.managers.game import coach_settings

    if agents_reg.get_agent(agent_id) is None:
        return jsonify({"error": "unknown_agent"}), 404

    key = coach_settings.namespaced_key(coach_settings.API_KEY_BASE, agent_id)
    Settings.write("game", key, "")

    _broadcast_settings_changed()
    return jsonify({"ok": True})


def _account_resolver(type_id):
    """Return the identity resolver for an account type, or None.

    A ``resolved`` identity type (Lichess) needs to authenticate the submitted
    credential to learn its canonical identity (the username the account is keyed
    on). This maps a type id to that network-bound callable; ``entered`` identity
    types need no resolver and return None. Isolated as one function so tests can
    inject a fake resolver instead of contacting Lichess.
    """
    if type_id == "lichess":
        from universalchess.players.lichess.lobby import resolve_lichess_identity

        return lambda fields: resolve_lichess_identity(
            fields.get("api_token", ""),
            log=None,
            host_id=fields.get("host") or "",
        )
    return None


def _redact_account(account, account_type):
    """Shape a stored :class:`account_store.Account` for the API, hiding secrets.

    Secret fields (per the catalog definition) are reported only as booleans in
    ``secretsSet``; every other stored field is returned in ``values``. ``identity``
    echoes the account's identity-field value (e.g. the Lichess username) for
    display. The raw secret is never included.
    """
    secret_keys = {f["key"] for f in account_type.get("fields", []) if f.get("secret")}
    values = {}
    secrets_set = {}
    for key, value in account.values.items():
        if key in secret_keys:
            secrets_set[key] = bool(value)
        else:
            values[key] = value
    payload = {
        "type": account.type,
        "id": account.id,
        "identity": account.get(account_type["identityField"], account.id),
        "values": values,
        "secretsSet": secrets_set,
    }
    if account.type == "lichess":
        from universalchess.players.lichess.accounts import host_id_of, label_of

        payload["host"] = host_id_of(account)
        payload["label"] = label_of(account)
    return payload


# HTTP status for each add-account failure code. Absent codes map to 400.
_ADD_ACCOUNT_STATUS = {"duplicate": 409, "unknown_type": 400}


@app.route("/api/accounts", methods=["GET"])
@requires_auth
def api_list_accounts():
    """List saved online accounts, with secrets redacted. Requires auth.

    Powers the Accounts page's list. Each entry carries its type, normalized id,
    display identity, non-secret values, and a ``secretsSet`` map; tokens are
    never returned. Response: ``{"accounts": [account]}``.
    """
    from universalchess.menus.catalog import get_catalog
    from universalchess.services import account_store

    # Promote a legacy single [lichess] credential into an account on first read
    # (idempotent). resolver=None keeps this off the network: it migrates only
    # when the username is already cached, which is the common case after any
    # prior successful Lichess authentication.
    account_store.ensure_lichess_migrated(resolver=None)

    catalog = get_catalog()
    accounts = []
    for account in account_store.list_accounts():
        if not catalog.has_account_type(account.type):
            continue
        accounts.append(_redact_account(account, catalog.account_type(account.type)))
    return jsonify({"accounts": accounts})


@app.route("/api/accounts", methods=["POST"])
@requires_auth
def api_add_account():
    """Add an online account from submitted fields. Requires auth.

    Body: ``{"type": "<account type id>", "fields": {<key>: <value>}}``. The type
    must be declared in the catalog. For a resolved-identity type the credential
    is authenticated to derive the account's unique identity; duplicates (same
    player name) are rejected. Returns the redacted account (201) or an error code
    with an appropriate status (400 validation/auth, 409 duplicate). Broadcasts a
    settings change so the board and other clients reload.
    """
    from universalchess.menus.catalog import get_catalog
    from universalchess.services import account_store

    body = request.get_json(silent=True) or {}
    type_id = body.get("type")
    fields = body.get("fields") or {}
    if not isinstance(fields, dict):
        return jsonify({"error": "invalid_fields"}), 400

    catalog = get_catalog()
    if not type_id or not catalog.has_account_type(type_id):
        return jsonify({"error": "unknown_type"}), 400
    account_type = catalog.account_type(type_id)

    if type_id == "lichess":
        from universalchess.players.lichess.accounts import add_lichess_credential

        result = add_lichess_credential(fields, resolver=_account_resolver(type_id))
    else:
        result = account_store.add_account(
            account_type, fields, resolver=_account_resolver(type_id)
        )
    if result.error:
        status = _ADD_ACCOUNT_STATUS.get(result.error, 400)
        return jsonify({"error": result.error, "message": result.message}), status

    _broadcast_settings_changed()
    return jsonify({"account": _redact_account(result.account, account_type)}), 201


# POST (not DELETE): the app-wide WebDAV before_request intercepts DELETE, so REST
# delete routes use POST (see api_clear_agent_key for the same constraint).
@app.route("/api/accounts/<type_id>/<account_id>/delete", methods=["POST"])
@requires_auth
def api_delete_account(type_id, account_id):
    """Delete a saved account. Requires auth.

    Returns ``{"ok": true}`` when removed, or 404 when no such account exists.
    Broadcasts a settings change so any player bound to it can be reconciled.
    """
    from urllib.parse import unquote

    from universalchess.services import account_store

    # Credential ids are ``org:alice``; the web client percent-encodes the colon.
    # Werkzeug usually decodes the path already; unquote is idempotent for a
    # decoded id and recovers the colon if the segment arrives still encoded.
    account_id = unquote(account_id)

    if account_store.delete_account(type_id, account_id):
        _broadcast_settings_changed()
        return jsonify({"ok": True})
    return jsonify({"error": "not_found"}), 404


def _lichess_lobby_account_id() -> str:
    """The lobby's Lichess account from centaur.ini; empty means the default.

    Reads the game store only. ``AllSettings.load`` would also run the board's
    legacy-account and slot-type migrations, which write centaur.ini, and these
    list requests arrive on every web lobby visit.
    """
    from universalchess.players.settings import GAME_SECTION, GameSettings

    return GameSettings.load(GAME_SECTION).lichess_account


def _lichess_client_http_status(error):
    """HTTP status for a failed ``lichess_connection_for_account`` error code."""
    if error in ("no_token", "invalid_token"):
        return 409
    if error == "no_berserk":
        return 503
    return 502


@app.route("/api/lichess/ongoing", methods=["GET"])
@requires_auth
def api_lichess_ongoing():
    """List this account's unfinished Lichess games. Requires auth.

    Same rows as the board lobby Ongoing Games list. Response:
    ``{"games": [{"id", "opponent", "rating", "color", "fen", "lastMove",
    "isMyTurn"}]}``. 409 when no
    credential is configured; 502 when Lichess cannot be reached.
    """
    from universalchess.players.lichess.lobby import (
        lichess_connection_for_account,
        ongoing_game_summaries,
    )

    log = current_app.logger
    connection, _username, error = lichess_connection_for_account(_lichess_lobby_account_id(), log)
    if connection is None:
        return jsonify({"error": error or "unavailable", "games": []}), _lichess_client_http_status(
            error
        )
    from berserk.exceptions import BerserkError

    # The connection serves this request only: a poll every few seconds would
    # otherwise leave one idle Lichess socket per request until it is collected.
    try:
        raw = connection.client.games.get_ongoing(count=10)
    except (BerserkError, ValueError) as e:
        # berserk wraps every network failure and error status in BerserkError; a
        # body that is not JSON fails to decode with ValueError.
        log.warning("[Lichess] Error fetching ongoing games: %s", e)
        return jsonify({"error": "fetch_failed", "games": []}), 502
    finally:
        connection.close()
    return jsonify({"games": ongoing_game_summaries(raw)})


@app.route("/api/lichess/challenges", methods=["GET"])
@requires_auth
def api_lichess_challenges():
    """List incoming and outgoing Lichess challenges. Requires auth.

    Same rows as the board lobby Challenges list. Response:
    ``{"challenges": [{"id", "direction", "name", "rating"}]}``.
    """
    from universalchess.players.lichess.lobby import (
        challenge_summaries,
        lichess_connection_for_account,
    )

    log = current_app.logger
    connection, _username, error = lichess_connection_for_account(_lichess_lobby_account_id(), log)
    if connection is None:
        return jsonify(
            {"error": error or "unavailable", "challenges": []}
        ), _lichess_client_http_status(error)
    from berserk.exceptions import BerserkError

    # As with ongoing: this connection answers one request and is then done.
    try:
        payload = None
        try:
            payload = connection.client.challenges.get_mine()
        except AttributeError:
            payload = connection.client.challenges.list()
    except (BerserkError, ValueError) as e:
        # Same failure set as api_lichess_ongoing.
        log.warning("[Lichess] Error fetching challenges: %s", e)
        return jsonify({"error": "fetch_failed", "challenges": []}), 502
    finally:
        connection.close()
    return jsonify({"challenges": challenge_summaries(payload)})


@app.route("/api/lichess/start", methods=["POST"])
@requires_auth
def api_lichess_start():
    """Start a Lichess join on the board (New Game, Ongoing, or Challenge).

    Body: ``{"mode": "new"|"ongoing"|"challenge", "game_id"?, "challenge_id"?,
    "challenge_direction"?}``. Forwards ``lichess_start`` to the main process,
    the same stash the board lobby uses. 400 when the body cannot form a join;
    503 when the board is not running.
    """
    from universalchess.players.lichess.lobby import lichess_join_from_web_params
    from universalchess.services.game_broadcast import send_board_command

    body = request.get_json(silent=True) or {}
    join = lichess_join_from_web_params(body)
    if join is None:
        return jsonify({"success": False, "error": "invalid_join"}), 400
    from universalchess.players.lichess.player import LichessGameMode

    mode_name = {
        LichessGameMode.NEW: "new",
        LichessGameMode.ONGOING: "ongoing",
        LichessGameMode.CHALLENGE: "challenge",
    }[join["mode"]]
    params = {
        "mode": mode_name,
        "game_id": join["game_id"],
        "challenge_id": join["challenge_id"],
        "challenge_direction": join["challenge_direction"],
    }
    sent = send_board_command("lichess_start", params)
    if sent:
        return jsonify({"success": True, "message": "Lichess game requested"})
    return jsonify({"success": False, "error": "Board not running"}), 503


def _broadcast_settings_changed():
    """Notify web clients and the board that persisted settings changed.

    Tells other browser tabs to refresh and the board to reload (hot reload).
    A board that is not running is not an error: the publisher returns False,
    and the persisted settings load when the board next starts.
    """
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    broadcast_sse_event("settings_changed")
    notify_main_process_settings_changed()


@app.route("/api/coaches", methods=["GET"])
def api_coaches():
    """List selectable coaches and the coach resolved for the current game.

    Powers the coach card's selector: ``coaches`` is the full roster (built-in +
    user, weakest-first) for the dropdown, ``selected`` is the persisted
    ``coach_id`` (``"auto"`` by default), and ``resolved`` is the coach that
    ``coach_id`` currently maps to given the opponent's Elo -- so the UI can show
    which coach Auto picked.

    Response: ``{"coaches": [info], "selected": str, "resolved": info | null}``.
    """
    from universalchess.board.settings import Settings
    from universalchess.coaches import registry as coaches

    player1, player2 = _read_player_dicts()
    selected = Settings.read("game", "coach_id", coaches.AUTO)
    resolved = coaches.resolve_coach_info(selected, coaches.resolve_opponent_elo(player1, player2))
    return jsonify(
        {
            "coaches": coaches.list_coaches(),
            "selected": selected,
            "resolved": resolved,
        }
    )


@app.route("/api/coach/models", methods=["GET"])
@requires_auth
def api_coach_models():
    """List available AI models for an agent (query ``agent``) or the active one.

    With ``?agent=<id>`` the models are listed for that specific agent (the Agents
    tab uses this to populate each agent's Model dropdown from its own key); without
    it, the agent currently powering coaching is used. Reads the key/base URL from
    centaur.ini server-side (the API key is never returned to the client) and
    queries the agent's list-models endpoint so the dropdown reflects the account's
    real, currently available models. On any failure (not configured, network, bad
    key) returns the curated fallback plus an ``error`` note so the dropdown still
    renders rather than breaking the settings page.

    Response: ``{"provider": str, "models": [str], "error": str | null}``.
    """
    from universalchess.services.coach import (
        CoachError,
        fallback_models,
        list_models,
    )

    agent_id = request.args.get("agent")
    config = _read_agent_config(agent_id) if agent_id else _read_coach_config()
    provider = config.provider

    if not config.is_configured():
        return jsonify(
            {
                "provider": provider,
                "models": fallback_models(provider),
                "error": "not_configured",
            }
        )

    try:
        models = list_models(config)
        return jsonify({"provider": provider, "models": models, "error": None})
    except CoachError as exc:
        # Log the detail server-side; return a fixed token so the response never
        # leaks internal error text (paths, URLs, library internals) to the client.
        app.logger.info(f"Coach model list failed for {provider}: {exc}")
        return jsonify(
            {
                "provider": provider,
                "models": fallback_models(provider),
                "error": "unavailable",
            }
        )


@app.route("/api/coach/statement/<int:gameid>/<int:ply>", methods=["GET"])
def api_coach_statement(gameid, ply):
    """Return the coach statement the board already stored for a played ply.

    Read-only by design. This endpoint is unauthenticated (the live-board and
    analysis views read it before any login), so it must not be able to spend the
    owner's AI provider quota: it never generates and never writes. Statements are
    produced by the board as it plays and persisted onto the ply; the web simply
    displays them.

    Response: ``{"statement": str | null, "cached": bool, "error": str | null}``.
    ``error`` is ``"not_configured"`` when no provider/key is set at all (the UI
    hides the panel entirely), or ``"not_generated"`` when the board has not
    coached this ply yet -- which also covers an unplayed/unknown ply, since a
    pure reader cannot distinguish the two and the UI renders both as "pending".

    A stored statement is returned even when no provider is currently configured:
    it is a historical record, so clearing or rotating an API key must not blank
    the commentary on past games.
    """
    from universalchess.managers.game.coach_persistence import get_coach_statement

    stored = get_coach_statement(gameid, ply)
    if stored:
        return jsonify({"statement": stored, "cached": True, "error": None})

    if not _read_coach_config().is_configured():
        return jsonify({"statement": None, "cached": False, "error": "not_configured"})

    return jsonify({"statement": None, "cached": False, "error": "not_generated"})


# Upscale factor for the sprite-sheet preview. The native sheet is 16px-per-cell
# pixel art; nearest-neighbour scaling keeps it crisp at a web-visible size.
SPRITE_PREVIEW_SCALE = 5
# Bump when the preview compositor changes without the sheet file changing.
# The preview URL includes this, so a stale year-long copy is not served.
SPRITE_PREVIEW_REVISION = 1


def sprite_preview_version(loader, sheet: str) -> str:
    """Content hash for the preview URL of ``sheet``, or '' when it has no file.

    The hash covers the sheet bytes, the preview scale, and
    ``SPRITE_PREVIEW_REVISION``. A replaced file or a compositor change is a
    new query string, which is the cache key for the immutable response.
    """
    path = loader.chess_sprite_sheet_path(sheet)
    if not path:
        return ""
    digest = hashlib.sha256()
    digest.update(f"{SPRITE_PREVIEW_SCALE}:{SPRITE_PREVIEW_REVISION}:".encode())
    with open(path, "rb") as handle:
        digest.update(handle.read())
    return digest.hexdigest()[:12]


def sprite_catalog(loader) -> list[dict[str, str]]:
    """Sheet ids with the preview hash the display page puts on each image URL.

    An empty discovery falls back to the default id with an empty version, so
    the selector still renders and that one image revalidates.
    """
    from universalchess.resources import ResourceLoader

    sheets = loader.list_chess_sprite_sheets()
    if not sheets:
        sheets = [ResourceLoader.DEFAULT_SPRITE_SHEET]
    return [{"id": sheet, "version": sprite_preview_version(loader, sheet)} for sheet in sheets]


@app.route("/api/sprites", methods=["GET"])
def api_get_sprites():
    """List chess sprite sheets and the preview hash for each.

    The board's ResourceLoader singleton is owned by the main process, not this
    web process, so a fresh loader is constructed over the same resource
    directories to reuse its discovery logic (scans for chesssprites_<id>.bmp,
    user overrides merged over system sheets, 'default' first). Each entry is
    ``{"id", "version"}``. ``version`` is a hash of the sheet file; the display
    page appends it to the preview URL so the browser can keep that picture
    until the file changes.
    """
    try:
        from universalchess.paths import RESOURCES_DIR, USER_RESOURCES_DIR
        from universalchess.resources import ResourceLoader

        loader = ResourceLoader(RESOURCES_DIR, USER_RESOURCES_DIR)
        return jsonify(sprite_catalog(loader))
    except OSError as e:
        # A sheet file that cannot be read for its version hash.
        app.logger.warning(f"Failed to list sprite sheets: {e}")
        return jsonify([{"id": "default", "version": ""}])


@app.route("/api/menu-schema", methods=["GET"])
def api_get_menu_schema():
    """Serve the shared menu catalog for the web UI to render settings from.

    The catalog (menu.json) is the single source of truth shared with the board.
    Served read-only and unauthenticated like /api/sprites; it contains only menu
    structure, labels, help tips, icons, and option sets - no secrets or values.

    The Time Control preset list is not authored in menu.json: the board fills it
    from the Python preset registry at runtime (a provider), so the web dropdown
    must too. The generated ``time_control_presets`` option set is injected here
    -- into a shallow copy so the shared cached catalog is not mutated -- keeping
    the registry the single source of truth for both platforms without a second
    fetch.

    The full IANA timezone list is not injected. Building it walks the zoneinfo
    tree, and only the System tab's selector needs it (GET /api/system/timezones).
    The board menu keeps its curated ``timezones_common`` set in the catalog.
    """
    from universalchess.menus.catalog import get_localized_catalog
    from universalchess.menus.time_control_presets import preset_options
    from universalchess.services.language_service import get_language

    # Serve the catalog localized to the device UI language so the web
    # Settings fields (labels, help, option labels) match the board. Read the
    # locale fresh here rather than via the board's cached active locale so a
    # language change is reflected on the next Settings load in this process.
    menu = dict(get_localized_catalog(get_language()).raw_menu())
    option_sets = dict(menu.get("optionSets", {}))
    # Fill {mdns_url} (and any future runtime tokens) so Client-mode USB
    # gadget help names this board -- e.g. http://dgt-cm5-64.local/ -- not a
    # generic http://dgt.local/ example.
    from universalchess.menus.catalog.loader import fill_option_runtime_placeholders

    option_sets = {
        name: fill_option_runtime_placeholders(list(options))
        for name, options in option_sets.items()
    }
    # The identical list the board renders: a leading Basic entry (empty key
    # -> no preset -> the base-minutes control) and a trailing Custom entry
    # bracket the registered presets.
    option_sets["time_control_presets"] = preset_options()
    menu["optionSets"] = option_sets
    return jsonify(menu)


def _position_category_payload(category, entries):
    """One positions category as the web page consumes it."""
    return {
        "name": category,
        "count": len(entries),
        "positions": [
            {"name": name, "fen": fen, "hint": hint} for name, (fen, hint) in entries.items()
        ],
    }


@app.route("/api/positions", methods=["GET"])
def api_get_positions():
    """List predefined board positions for the web Positions page.

    Reads the same positions.ini the board uses (via load_positions_config), so
    web and board share one position catalog. Served read-only and
    unauthenticated like /api/sprites; positions contain no secrets.

    The page asks for two smaller views rather than every FEN up front:

    * ``?summary=1`` -- ``{"categories": [{"name", "count"}]}``. The sidebar.
    * ``?category=<name>`` -- ``{"category": {"name", "count", "positions"}}``
      for the open category. Unknown names are 404.

    With neither argument the full catalog is returned, each category carrying
    its positions, for callers that still want one payload:
        {"categories": [{"name", "count", "positions": [{"name", "fen", "hint"}]}]}
    """
    from universalchess.utils.positions import load_positions_config

    raw = load_positions_config(app.logger)
    category = (request.args.get("category") or "").strip()
    if category:
        entries = raw.get(category)
        if entries is None:
            return jsonify({"category": None}), 404
        return jsonify({"category": _position_category_payload(category, entries)})
    if request.args.get("summary") == "1":
        return jsonify(
            {
                "categories": [
                    {"name": name, "count": len(entries)} for name, entries in raw.items()
                ],
            }
        )
    return jsonify(
        {
            "categories": [
                _position_category_payload(name, entries) for name, entries in raw.items()
            ],
        }
    )


@app.route("/api/positions", methods=["POST"])
@requires_auth
def api_add_position():
    """Persist a user-entered position to the [custom] category. Requires auth.

    Writes to the custom overlay file (positions.custom.ini), which
    load_positions_config merges over the packaged defaults, so the saved
    position appears in the same catalog the board reads and can be set up like
    any other. Validation failures (bad FEN, empty name, illegal hint) return
    400 with a user-safe message; nothing is written on failure.

    Body: {"name": str, "fen": str, "hint"?: str}
    """
    from universalchess.utils.positions import (
        CUSTOM_POSITION_ERRORS,
        add_custom_position,
        validate_custom_position,
    )

    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    fen = (body.get("fen") or "").strip()
    hint = (body.get("hint") or "").strip() or None

    # Validate up front and answer from a constant message keyed by the
    # returned code, so no exception text flows into the response (CWE-209).
    error_code = validate_custom_position(name, fen, hint)
    if error_code is not None:
        return jsonify({"success": False, "error": CUSTOM_POSITION_ERRORS[error_code]}), 400

    key = add_custom_position(name, fen, hint, log=app.logger)
    return jsonify({"success": True, "name": key})


@app.route("/api/board/setup-position", methods=["POST"])
@requires_auth
def api_board_setup_position():
    """Set up a predefined position on the board. Requires authentication.

    Validates the FEN, then asks the main process to abort any running game and
    set up the position. The web UI is responsible for confirming with the user
    when a game is in progress before calling this (the board records the
    interrupted game as abandoned, result = "*"). A Lichess slot cannot play a
    custom FEN (seek/challenge/ongoing always start from the opening); that
    returns 409 with "Unavailable with lichess as a player" and does not send
    a board command.

    ``record`` opts the resulting game into the normal database history (used by
    "Play Game from here" on the review page, where the user plays a real game
    from a reviewed position). It defaults to False so predefined-position setups
    stay practice games that are not recorded.

    ``moves`` carries the reviewed game's history (UCI, from ``start_fen`` up to
    the viewed ply) so a recorded "Play Game from here" continues with the full
    PGN instead of starting cold from ``fen``. When present with ``record``, the
    board persists a fresh in-progress game seeded with that history and resumes
    it; each move's legality is re-checked board-side. ``start_fen`` (defaulting
    to ``fen``) and ``chess960`` describe the board the history replays on;
    ``white``/``black`` name the transferred players. At the opening ply
    (``moves`` empty) this stays the plain ``fen`` setup.

    Body: {"fen": str, "name"?: str, "hint"?: str, "record"?: bool,
           "moves"?: [str], "start_fen"?: str, "chess960"?: bool,
           "white"?: str, "black"?: str}
    """
    import chess

    body = request.get_json(silent=True) or {}
    fen = (body.get("fen") or "").strip()
    if not fen:
        return jsonify({"success": False, "error": "No FEN provided"}), 400
    try:
        chess.Board(fen)
    except ValueError:
        return jsonify({"success": False, "error": "Invalid FEN"}), 400

    from universalchess.menus.positions_menu import (
        position_unavailable_message,
        position_unavailable_with_lichess,
    )

    player1, player2 = _read_player_dicts()
    if position_unavailable_with_lichess(player1["type"], player2["type"]):
        return jsonify({"success": False, "error": position_unavailable_message()}), 409

    name = (body.get("name") or "Position").strip()
    hint = body.get("hint")
    params = {"fen": fen, "name": name, "record": bool(body.get("record"))}
    if hint:
        params["hint"] = hint

    # Transferred history for "Play Game from here". Accept only a list of
    # UCI-shaped strings; the board re-validates each move's legality before
    # persisting, so this is a shape guard, not full validation.
    moves = body.get("moves")
    if moves is not None:
        if not isinstance(moves, list) or not all(
            isinstance(m, str) and 4 <= len(m) <= 5 for m in moves
        ):
            return jsonify({"success": False, "error": "Invalid moves"}), 400
        if moves:
            start_fen = (body.get("start_fen") or fen).strip()
            try:
                chess.Board(start_fen, chess960=bool(body.get("chess960")))
            except ValueError:
                return jsonify({"success": False, "error": "Invalid start_fen"}), 400
            params["moves"] = moves
            params["start_fen"] = start_fen
            params["chess960"] = bool(body.get("chess960"))
            white = body.get("white")
            black = body.get("black")
            if isinstance(white, str):
                params["white"] = white
            if isinstance(black, str):
                params["black"] = black

    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("setup_position", params)
    if sent:
        return jsonify({"success": True, "message": f"Setting up {name}"})
    return jsonify(
        {
            "success": False,
            "error": "Board not running",
        }
    ), 503


@app.route("/api/board/abort-game", methods=["POST"])
@requires_auth
def api_board_abort_game():
    """Abort the running game on the board. Requires authentication.

    Asks the main process to record the in-progress game as abandoned
    (result = "*") and return to the menu. The web UI confirms with the user
    before calling this.
    """
    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("abort_game")
    if sent:
        return jsonify({"success": True, "message": "Game aborted"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/board/new-game", methods=["POST"])
@requires_auth
def api_board_new_game():
    """Start a fresh game on the board. Requires authentication.

    Asks the main process to record any in-progress game as abandoned
    (result = "*") and start a new game with the current player settings -- the
    same outcome as "New Game" in the on-board players menu. The web UI confirms
    with the user before calling this when a game is in progress.
    """
    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("new_game")
    if sent:
        return jsonify({"success": True, "message": "New game started"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/games/<int:game_id>/resume", methods=["POST"])
@requires_auth
def api_game_resume(game_id):
    """Resume a stored game on the board by its id. Requires authentication.

    Asks the main process to load the given game (an abandoned "*" game or an
    in-progress NULL-result game) back onto the live board so play can continue.
    Any game currently running is first recorded as abandoned (result = "*") --
    it stays resumable itself, so nothing is lost. Finished games are rejected by
    the main process (they are review-only). The web UI confirms with the user
    before calling this when a game may be in progress.
    """
    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("resume_game", {"game_id": game_id})
    if sent:
        return jsonify({"success": True, "message": "Game resume requested"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/games/<int:game_id>/analyze", methods=["POST"])
@requires_auth
def api_game_analyze(game_id):
    """Ask the board to evaluate a stored game's unanalysed plies.

    Backs the review page's gap-fill action. A game played with ``analysis_mode``
    off -- or recorded before evaluations were persisted -- has no eval chart and
    no best-move arrows; this fills them in.

    The work is done by the main process, never here: it owns the engine and the
    analysis queue, and the pooled UCI process cannot be driven from two
    processes at once on a board with 415 MiB of RAM. Results are written to the
    move rows and pushed to this page as ``position_analysed`` SSE events, so the
    chart fills in progressively; nothing is returned here but the hand-off
    status.

    404 when the game does not exist, so a stray id costs the board nothing.
    """
    session = get_db_session()
    try:
        exists = session.query(models.Game.id).filter(models.Game.id == game_id).first()
    finally:
        session.close()
    if exists is None:
        return jsonify({"success": False, "error": "not_found"}), 404

    from universalchess.services import game_broadcast

    sent = game_broadcast.send_board_command("analyze_game", {"game_id": game_id})
    if sent:
        return jsonify({"success": True, "message": "Analysis requested"})
    return jsonify({"success": False, "error": "Board not running"}), 503


# ============================================================================
# System actions (reset / power / Original Centaur)
# ============================================================================
# These mirror the board's System and Power menus. Each privileged action is
# routed to the main process over the board-command channel so it runs the exact
# same board-side code path as the on-board menu (e.g. shutdown shows the board's
# splash and cleans up hardware via cleanup_and_exit). While the board is running
# the web process never powers the Pi off itself, which avoids the historical
# divergence where /shutdownboard powered off without the board's cleanup; the
# power actions fall back to doing it here only when the board did not accept the
# command (see _system_board_action). Shutdown, reboot and Original Centaur make
# the web UI unavailable; the UI confirms first.


def _system_board_action(
    command: str, success_message: str, local_fallback: Callable[[], object] | None = None
):
    """Forward a system action to the board and shape the JSON response.

    Returns success when the board accepted the command and 500 on unexpected
    errors. When the board did not accept it -- the main process is not listening
    -- the outcome depends on whether the action can be completed without it:

    - Without a ``local_fallback`` (reset, Original Centaur), 503, so the UI says
      the board is offline instead of reporting a false success. Only the main
      process owns the live settings and the board hardware those actions need.
    - With one (shutdown, reboot), the fallback runs here. These act on the Pi,
      not on the board controller, and the web service runs independently of the
      board service and as the same user, so a board that is stopped or
      crash-looping must not leave the Pi with no way to be powered off short of
      pulling the plug. The controller is still put to sleep on the way down by
      universal-chess-stop-controller.service, which exists for exactly this
      case; that is why the fallback must never run while the board is up, where
      it would race the board's own cleanup and sleep command.

    Args:
        command: Board command name (e.g. ``shutdown``).
        success_message: Human-readable outcome, echoed to the caller and logged.
        local_fallback: Performs the action in this process when the board did
            not accept the command. Injected so the route keeps the policy and
            this helper stays free of any power-specific knowledge.

    """
    from universalchess.services.event_log import log_event
    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command(command)
    if sent:
        # Record operator-initiated lifecycle actions (reboot/shutdown/reset/
        # run-centaur) in the persistent event log. Only when accepted, so a
        # board-offline 503 is not logged as if it happened.
        log_event("system", success_message, level="info")
        return jsonify({"success": True, "message": success_message})

    if local_fallback is None:
        return jsonify({"success": False, "error": "Board not running"}), 503

    # Log before acting: the fallback powers the Pi down, so anything after
    # it may never run. Warning level because the board service being absent
    # is itself worth seeing in the log next to this action.
    log_event(
        "system",
        f"{success_message} (board offline, run from the web service)",
        level="warning",
    )
    local_fallback()
    return jsonify({"success": True, "message": success_message})


@app.route("/api/system/info", methods=["GET"])
def api_system_info():
    """Return read-only system capabilities for the web UI.

    ``centaur_available`` mirrors the board's own check (the on-board menu hides
    the Original Centaur entry when the install is incomplete), so the web UI can
    do the same without importing board/hardware modules. "Available" means a
    complete install (executable + engines/ + fonts/), not just the executable --
    a partial import is not launchable.

    ``centaur_needs_epaper_recapture`` is true when that install is complete,
    its DGT build reads ``settings/epaper.info``, and the file is missing --
    some launches then fail with Invalid epaper definition file (others,
    notably Translate Mode, may still run). The Original Centaur tab shows a
    non-fatal recapture notice.

    ``has_wifi`` / ``has_bluetooth`` report which radios the board physically has,
    read from the same module that gates the on-board Connectivity rows, so a
    board with no wireless die (a plain Pi Zero) hides the same features on both
    surfaces instead of offering inert Wi-Fi and Bluetooth controls.
    """
    from universalchess.board import wireless_capability
    from universalchess.services.centaur_import import (
        centaur_app_installed,
        needs_epaper_settings_recapture,
    )

    system_user = pwd.getpwuid(os.getuid()).pw_name
    capability = wireless_capability.get_wireless_capability()
    return jsonify(
        {
            "centaur_available": centaur_app_installed(),
            "centaur_needs_epaper_recapture": needs_epaper_settings_recapture(),
            "username": system_user,
            "has_wifi": capability.has_wifi,
            "has_bluetooth": capability.has_bluetooth,
        }
    )


def _read_debug_serial_enabled() -> bool:
    """Return whether [system] debug_serial is enabled (tolerant of spellings)."""
    from universalchess.board.settings import Settings

    value = Settings.read("system", "debug_serial", "False")
    return str(value).strip().lower() in ("1", "true", "on", "yes")


@app.route("/api/system/debug-serial", methods=["GET"])
def api_get_debug_serial():
    """Report whether serial debug logging is enabled.

    Read-only and unauthenticated like the other GET probes; it exposes only a
    single boolean flag, no secrets. The Debug card uses it to show the current
    switch state on load.
    """
    return jsonify({"enabled": _read_debug_serial_enabled()})


@app.route("/api/system/debug-serial", methods=["POST"])
@requires_auth
def api_set_debug_serial():
    """Enable/disable raw serial debug logging. Requires authentication.

    Persists [system] debug_serial via save_all_settings so SSE clients and the
    main process are notified like any other settings change. The board reads
    this flag only at startup (the discovery handshake it captures happens once
    at boot), so the user enables it, reboots to capture the handshake, then
    downloads the debug log. Body: {"enabled": bool}.
    """
    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("enabled"))
    save_all_settings({"system": {"debug_serial": enabled}})
    return jsonify({"success": True, "enabled": enabled})


def _active_waveform_controller():
    """Return the live panel's waveform family, or None if unknown.

    Reads the cross-process display-status file the board writes at startup. The
    family selects which profiles the UI offers (a UC8151D table is meaningless
    on the SSD1680 driver and vice versa). A replacement panel's family is its
    own dropdown family; Automatic maps the Centaur controller the probe found.
    None when the board has not reported, the display is disabled, or the live
    panel has no profile family.
    """
    from universalchess.board import hardware_info

    status = hardware_info.read_display_status()
    if not status or not status.get("initialized"):
        return None
    return panel_models.waveform_family(status.get("panel"), status.get("active_controller"))


def _read_selected_profile_key(controller=None) -> str:
    """Return the waveform key the selected panel runs, or "" when it has none.

    Resolved with ``panel_models.waveform_for``, the rule the board applies at
    boot and live, so the card shows the waveform that is driving the glass.
    ``controller`` is the Centaur family used under Automatic. A blank or stale
    stored key -- or one belonging to the other controller or to a replacement
    panel -- resolves to that family's verified default.
    """
    panel = panel_models.get_model(display_settings.read_panel_key())
    profile = panel_models.waveform_for(
        panel,
        display_settings.read_waveform_profile_key(),
        controller,
    )
    return profile.key if profile is not None else ""


def _three_color_for(panel) -> bool:
    """Whether ``panel`` runs three-color mode with the stored switch.

    The switch is one setting shared by every panel, so it can be left on from
    a panel with red ink. The board ignores it on black/white glass, and the
    card reports that rather than the stored value.
    """
    return panel.three_color_supported and display_settings.read_flag("three_color")


def _display_tuning_available() -> bool:
    """Whether to offer the display-tuning card.

    Always True. The card is the recovery path when the panel failed to
    initialize or has not reported yet: hiding it then leaves no way to pick a
    waveform for the next boot. Live apply is best-effort; persistence still
    works with no panel. The dropdown still filters to the live controller when
    one is known (see ``_active_waveform_controller``).
    """
    return True


@app.route("/api/system/display-tuning", methods=["GET"])
def api_get_display_tuning():
    """Report the active panel's waveform profiles, selection and availability.

    Read-only and unauthenticated like the other GET probes; exposes only
    profile metadata (key/label/source/url/controller) for the *active*
    controller and the current selection -- no secrets, no raw waveform bytes.
    The list is filtered to the live controller so the UI never offers a table
    the active driver cannot drive. When no controller is known (init failed, or
    the board has not reported), every profile is listed so a waveform can still
    be persisted for the next boot. ``available`` is always True: the card is
    the recovery path when the panel is down, so it must not be hidden.
    """
    controller = _active_waveform_controller()
    panel = panel_models.get_model(display_settings.read_panel_key())
    # An explicit panel lists its own family and recipes even before the
    # board has reported it. Automatic lists only Centaur recipes.
    if not panel.explicit:
        profiles = wp.profiles_metadata(controller)
    elif panel.waveform_applicable:
        profiles = wp.profiles_metadata(panel.waveform_controller, panel=panel.key)
    else:
        profiles = []
    return jsonify(
        {
            "available": _display_tuning_available(),
            "active_controller": controller,
            "profiles": profiles,
            "selected": _read_selected_profile_key(controller),
            "panels": panel_models.panels_metadata(),
            "selected_panel": panel.key,
            "panel_mode": panel.panel_mode,
            "waveform_applicable": panel.waveform_applicable or not panel.explicit,
            # Three-color (red) mode, offered only for glass with red ink
            # (GDEY029Z95 and the four-color panels). The value is what the
            # selected panel runs: a switch left on from another panel is off.
            "three_color": _three_color_for(panel),
            "three_color_supported": panel.three_color_supported,
            # Update batching (default on): coalesce a rapid burst of refreshes to
            # one refresh of the final frame so the panel does not lag behind when
            # updates arrive faster than it can draw. Applies to every panel, so
            # it is reported whenever the card is available.
            "batch_updates": display_settings.read_flag("batch_updates", default=True),
            "partial_only": display_settings.read_flag("partial_only"),
            "partial_only_supported": panel.partial_only_supported,
        }
    )


def _display_tuning_updates(body: dict, controller: str | None) -> tuple[dict, str | None]:
    """Turn a display-tuning request body into the [display] fields to save.

    Returns the updates and None, or no updates and the reason the body is
    rejected: an unknown panel or profile, a profile for a panel with no
    waveform choice or for another controller, red ink on a panel without it,
    or no known field at all.
    """
    updates = {}
    target_panel = panel_models.get_model(display_settings.read_panel_key())
    if "panel" in body:
        panel_key = str(body["panel"]).strip()
        if not panel_models.is_known_panel(panel_key):
            return {}, "unknown panel"
        updates["panel"] = panel_key
        target_panel = panel_models.get_model(panel_key)
        # Pin the manufacturer waveform when the glass is chosen. A later
        # waveform edit is a separate request and is not overwritten.
        if target_panel.pinned_profile:
            updates["waveform_profile"] = target_panel.pinned_profile
    if "profile" in body:
        key = str(body["profile"]).strip()
        # Validate against the panel the key will run on: a replacement
        # panel's own family and recipes, or under Automatic the Centaur
        # controller's family (any Centaur recipe when none has reported).
        # A panel without a dropdown runs its manufacturer recipe only.
        if target_panel.explicit and not target_panel.waveform_applicable:
            return {}, f"panel {target_panel.key} has no waveform choice"
        if target_panel.explicit:
            known = wp.is_known_profile(
                key,
                target_panel.waveform_controller,
                panel=target_panel.key,
            )
        else:
            known = wp.is_known_profile(key, controller)
        if not known:
            return {}, f"unknown profile: {key}"
        updates["waveform_profile"] = key
    if "three_color" in body:
        three_color = bool(body["three_color"])
        if three_color and not target_panel.three_color_supported:
            return {}, f"panel {target_panel.key} has no red ink"
        updates["three_color"] = three_color
    if "batch_updates" in body:
        updates["batch_updates"] = bool(body["batch_updates"])
    if "partial_only" in body:
        updates["partial_only"] = bool(body["partial_only"])
    if not updates:
        return {}, "no profile, panel, three_color, batch_updates or partial_only given"
    return updates, None


@app.route("/api/system/display-tuning", methods=["POST"])
@requires_auth
def api_set_display_tuning():
    """Select a waveform profile for the active panel and apply it live. Requires auth.

    Persists the given [display] fields, then sends the board process a
    ``display_profile`` command so it re-inits the panel and forces a full
    refresh -- the new waveform takes effect without a reboot. An unknown
    profile key, or one that does not target the active controller, is
    rejected (400) so a client bug fails loudly rather than writing an invalid
    selection. Body fields: profile, panel, three_color, batch_updates,
    partial_only. ``high_contrast`` is not a field: the voltage override was
    removed, and a page cached from before still posts it. It is ignored, so a
    body with no other field is rejected like any body with no known field.
    """
    controller = _active_waveform_controller()
    updates, rejection = _display_tuning_updates(request.get_json(silent=True) or {}, controller)
    if rejection is not None:
        return jsonify({"success": False, "error": rejection}), 400

    save_all_settings({"display": updates})

    # Apply live (no reboot): the board process re-inits the panel and forces
    # a full refresh. Best-effort -- if the board is not running, the change
    # still takes effect on the next boot from the persisted settings.
    from universalchess.services.game_broadcast import send_board_command

    applied_live = send_board_command(
        "display_profile",
        {
            "profile": _read_selected_profile_key(controller),
        },
    )

    selected_panel = panel_models.get_model(display_settings.read_panel_key())
    return jsonify(
        {
            "success": True,
            "applied_live": bool(applied_live),
            "selected": _read_selected_profile_key(controller),
            "selected_panel": selected_panel.key,
            "panel_mode": selected_panel.panel_mode,
            "waveform_applicable": (
                selected_panel.waveform_applicable or not selected_panel.explicit
            ),
            "three_color": _three_color_for(selected_panel),
            "three_color_supported": selected_panel.three_color_supported,
            "batch_updates": display_settings.read_flag("batch_updates", default=True),
            "partial_only": display_settings.read_flag("partial_only"),
            "partial_only_supported": selected_panel.partial_only_supported,
        }
    )


@app.route("/api/system/debug-log", methods=["GET"])
@requires_auth
def api_download_debug_log():
    """Download the board debug log for support. Requires authentication.

    Serves ~/debug.log (appended and size-rotated by board.logging, so it
    spans restarts). Auth-gated because a full debug log can contain
    diagnostic detail about the system.
    Returns 404 when no log exists yet (board has not run since install).
    """
    log_path = pathlib.Path.home() / "debug.log"
    if not log_path.is_file():
        return jsonify({"success": False, "error": "No debug log found"}), 404
    return send_file(
        str(log_path),
        mimetype="text/plain",
        as_attachment=True,
        download_name="debug.log",
    )


@app.route("/api/system/event-log", methods=["GET"])
@requires_auth
def api_system_event_log():
    """Return recent application events for the Settings event-log viewer.

    Auth-gated like the debug-log download: event messages can name engines,
    versions and failure details. Reads the persistent JSON-lines log
    (services.event_log), newest first, bounded by ``limit`` (1..1000, default
    200). Returns ``{"events": [...]}`` -- an empty list when nothing has been
    logged yet (fresh device), never a 404, so the viewer renders an empty state.
    """
    from universalchess.services.event_log import read_events

    # Clamp the caller-supplied limit to a sane window; a bad value falls
    # back to the default rather than erroring.
    try:
        limit = int(request.args.get("limit", 200))
    except (TypeError, ValueError):
        limit = 200
    limit = max(1, min(1000, limit))
    return jsonify({"events": read_events(limit=limit)})


@app.route("/api/system/centaur-log", methods=["GET"])
@requires_auth
def api_system_centaur_log():
    """Return the Original Centaur launch log for the Settings viewer.

    Auth-gated like the Event Log and debug-log download: the capture is
    Centaur's stdout/stderr and can name engines, paths, and board state.
    Serves the tail of ``centaur.log`` beside the structured event log (the same
    file the handoff writes). Returns JSON ``{"text": "...", "truncated": bool}``.
    404 when no handoff has created the file yet so the UI can show an empty
    state rather than a blank dump.
    """
    from universalchess.services.event_log import read_centaur_log_tail

    try:
        text, truncated = read_centaur_log_tail()
    except FileNotFoundError:
        return jsonify({"success": False, "error": "No Centaur log found"}), 404
    return jsonify({"text": text, "truncated": truncated})


@app.route("/api/system/stats", methods=["GET"])
def api_system_stats():
    """Return live system telemetry (CPU temp/usage, memory, disk, uptime, load).

    Read-only and unauthenticated like the other GET probes. Values are sampled
    on each request via the shared ``universalchess.board.system_info`` reader,
    so the web "System" card and the e-paper About screen report identical
    numbers. The reader takes a short CPU sampling window (see system_info), so
    this endpoint blocks briefly; the UI polls it on an interval rather than per
    keystroke.
    """
    from universalchess.board.system_info import get_system_info

    return jsonify(get_system_info().to_dict())


@app.route("/api/system/hardware", methods=["GET"])
def api_system_hardware():
    """Return boot-stable hardware identity (wireless chip, versions, display).

    Read-only and unauthenticated like the other GET probes. Unlike
    ``/api/system/stats`` (per-second telemetry, polled), these facts are fixed
    for the life of the boot, so ``get_hardware_info`` caches them and the UI
    fetches this once. Includes the Broadcom wireless chip stepping and a
    Wi-Fi-hotspot health verdict (see ``board.hardware_info``).
    """
    from universalchess.board.hardware_info import get_hardware_info

    return jsonify(get_hardware_info().to_dict())


@app.route("/api/system/battery", methods=["GET"])
def api_system_battery():
    """Return the latest battery level/charger state for the navbar indicator.

    Read-only and unauthenticated like the other GET probes. Battery is read from
    the board controller, which exists only in the main process; that process
    broadcasts every change over the game socket and the web subscriber caches the
    latest snapshot. Live updates reach the browser over SSE -- this endpoint just
    seeds the indicator on load. When nothing is cached yet (fresh web start,
    before the board re-broadcasts), ask the board to re-broadcast so the next SSE
    push fills it, and return the unknown contract (nulls) for now.

    Contract: {battery_level: 0-20|null, battery_percent: 0-100|null,
    charger_connected: bool}.
    """
    from universalchess.services.game_broadcast import (
        get_subscriber,
        request_battery_status_broadcast,
    )

    cached = get_subscriber().get_last_battery_status()
    if cached is None:
        request_battery_status_broadcast()
        return jsonify(
            {
                "battery_level": None,
                "battery_percent": None,
                "charger_connected": False,
            }
        )
    return jsonify(
        {
            "battery_level": cached.get("battery_level"),
            "battery_percent": cached.get("battery_percent"),
            "charger_connected": bool(cached.get("charger_connected", False)),
        }
    )


@app.route("/api/game/clock", methods=["GET"])
def api_game_clock():
    """Return the latest live clock snapshot for the LiveBoard countdown.

    Read-only and unauthenticated like the other GET probes. The clock counts
    down in the main process, which broadcasts every tick/state change over the
    game socket; the web subscriber caches the latest snapshot. Live updates
    reach the browser over SSE -- this endpoint just seeds the clock on load, and
    the browser interpolates the active side between events. When nothing is
    cached yet (fresh web start, before the board re-broadcasts), ask the board
    to re-broadcast so the next SSE push fills it, and return the untimed/unknown
    contract for now.

    Contract: {white_time: int|null, black_time: int|null,
    active_color: 'white'|'black'|null, is_running: bool, is_paused: bool,
    timed_mode: bool, kept_by_app: bool, synced_at: float|null}.
    """
    from universalchess.services.game_broadcast import (
        get_subscriber,
        request_clock_status_broadcast,
    )

    cached = get_subscriber().get_last_clock_status()
    if cached is None:
        request_clock_status_broadcast()
        return jsonify(
            {
                "white_time": None,
                "black_time": None,
                "active_color": None,
                "is_running": False,
                "is_paused": False,
                "timed_mode": False,
                "kept_by_app": False,
                "synced_at": None,
            }
        )
    return jsonify(
        {
            "white_time": cached.get("white_time"),
            "black_time": cached.get("black_time"),
            "active_color": cached.get("active_color"),
            "is_running": bool(cached.get("is_running", False)),
            "is_paused": bool(cached.get("is_paused", False)),
            "timed_mode": bool(cached.get("timed_mode", False)),
            "kept_by_app": bool(cached.get("kept_by_app", False)),
            "synced_at": cached.get("synced_at"),
        }
    )


@app.route("/api/system/reset", methods=["POST"])
@requires_auth
def api_system_reset():
    """Reset all game/player settings to defaults. Requires authentication.

    Runs the same reset as the board's Reset Settings menu (clear sections +
    reload defaults). The web UI confirms before calling this.
    """
    return _system_board_action("reset_settings", "Settings reset to defaults")


def _after_stopping_any_install(power_action):
    """Wrap a local power action so a running engine install is stopped first.

    A source build runs in this process and can have an hour of work in it.
    Powering the Pi off around it leaves a part-written tree that returns only as
    an interrupted install, where stopping first records a resume point.

    Only the board-offline fallback is wrapped. When the board accepts the
    shutdown it stops the install from its own power-off path, and doing it here
    too would terminate the build from two directions, before the board had shown
    anything on screen.
    """

    def stop_install_then_act():
        from universalchess.services.install_quiesce import stop_install_for_power_off

        stop_install_for_power_off(
            read_status=lambda: _engine_install_store.status_dict(),
            request_stop=_stop_action,
        )
        return power_action()

    return stop_install_then_act


@app.route("/api/system/shutdown", methods=["POST"])
@requires_auth
def api_system_shutdown():
    """Power off the board. Requires authentication.

    Routes to the board's shutdown path (splash + hardware cleanup); the web UI
    becomes unavailable. The UI confirms before calling this.

    Falls back to powering the Pi off from this process when the board is not
    listening, so a stopped or crash-looping board service does not leave the
    only remaining interface unable to switch the board off.
    """
    from universalchess.platform.system_power import request_poweroff

    return _system_board_action(
        "shutdown", "Shutting down", local_fallback=_after_stopping_any_install(request_poweroff)
    )


@app.route("/api/system/reboot", methods=["POST"])
@requires_auth
def api_system_reboot():
    """Reboot the board. Requires authentication.

    Routes to the board's reboot path (LED sweep + shutdown). The web UI becomes
    unavailable until the board comes back. The UI confirms before calling this.

    Falls back to rebooting from this process when the board is not listening,
    for the same reason as shutdown -- and with less at stake, since the reboot
    path never sleeps the controller (the board is coming straight back up).
    """
    from universalchess.platform.system_power import request_reboot

    return _system_board_action(
        "reboot", "Rebooting", local_fallback=_after_stopping_any_install(request_reboot)
    )


@app.route("/api/system/run-centaur", methods=["POST"])
@requires_auth
def api_system_run_centaur():
    """Hand control to the original DGT Centaur software. Requires authentication.

    Runs the same handoff as the main menu's Original Centaur action, which stops
    Universal Chess (and this web server). The board chooses translate vs direct
    mode from [centaur] direct_mode (set via the endpoints below). The UI warns
    before calling this.
    """
    return _system_board_action("run_centaur", "Launching original Centaur software")


@app.route("/api/system/centaur-display-diagnostics", methods=["GET"])
def api_get_centaur_display_diagnostics():
    """Report the imported original Centaur app's own e-paper wiring.

    Read-only and unauthenticated like the other GET probes. The Original
    Centaur tab uses this to show the SPI device, GPIO pin names/numbers, and
    panel class extracted from whatever build was uploaded -- not from
    Universal Chess's epdconfig. Pin numbers used at runtime come from the
    last Translate Mode launch (the shim records which lines that process
    opened). A missing install returns ``installed`` false with empty driver
    fields rather than inventing a pin map.
    """
    from universalchess.services.centaur_display.inspect_app import (
        inspect_centaur_app_display,
    )
    from universalchess.services.centaur_display.observed_io import read_observed_io

    payload = inspect_centaur_app_display()
    observed = read_observed_io()
    payload["observed_gpio_pins"] = observed["gpio_pins"]
    payload["observed_spi_devices"] = observed["spi_devices"]
    return jsonify(payload)


@app.route("/api/system/centaur-mode", methods=["GET"])
def api_get_centaur_mode():
    """Report whether Original Centaur launches in direct mode.

    Read-only and unauthenticated like the other GET probes; it exposes only a
    single boolean. The Original Centaur card uses it to show the Direct Mode
    toggle's current state on load. direct_mode=false means translate mode (the
    default), where centaur's display is routed through UC's gateway.
    """
    from universalchess.board.settings import Settings
    from universalchess.services.power import centaur_direct_mode_enabled

    return jsonify({"direct_mode": centaur_direct_mode_enabled(Settings.read)})


@app.route("/api/system/centaur-mode", methods=["POST"])
@requires_auth
def api_set_centaur_mode():
    """Set Original Centaur's launch mode. Requires authentication.

    Persists [centaur] direct_mode via save_all_settings so the board process is
    notified like any other settings change and reads the new value at the next
    launch. Body: {"direct_mode": bool}. False (translate mode) is the default:
    centaur runs under the display shim and UC re-renders its frames onto the
    fitted panel; True (direct mode) lets centaur drive the panel natively.
    """
    body = request.get_json(silent=True) or {}
    direct_mode = bool(body.get("direct_mode"))
    save_all_settings({"centaur": {"direct_mode": direct_mode}})
    return jsonify({"success": True, "direct_mode": direct_mode})


def _resolve_centaur_engine_options(engine_name, level):
    """Resolve a strength ``level`` to the UCI options the proxy should inject.

    The level is a section name in the engine's ``.uci`` (e.g. ``"1500 ELO"``,
    ``"Default"``) -- the same value a player's ``elo`` stores. Its section-local
    values are the setoptions that select that strength. Resolving server-side
    (rather than trusting a client-sent options map) keeps the injected options
    constrained to the engine's own profiles.

    Returns ``{}`` -- meaning "run at the engine's own default strength" -- when
    the level is empty or the engine cannot be probed/seeded, so a not-yet-probed
    engine still saves cleanly instead of failing.
    """
    if not level:
        return {}
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return {}
    try:
        uci_schema.seed_config(engine_name, config_path=config_path)
    except uci_schema.EngineProbeError:  # noqa: S110 - not-yet-probeable engine falls back to defaults, not fatal
        # Not installed/probeable yet: fall back to the engine default (no
        # options) rather than failing the save.
        pass
    profiles = engine_profiles.read_profiles(config_path)
    return next((p["values"] for p in profiles if p["name"] == level), {})


@app.route("/api/system/centaur-engine", methods=["GET"])
def api_get_centaur_engine():
    """Report the engine and strength level the Centaur proxy will use.

    Read-only and unauthenticated like the other GET probes. The Original Centaur
    tab uses this to populate the engine selector and pre-select the strength
    level. direct_mode aside, this only affects translate-mode play, where
    Centaur's engine path is the UC proxy. ``options`` is the resolved UCI map
    (parsed from the stored JSON) the proxy injects, returned for reference.
    """
    from universalchess.board.settings import Settings
    from universalchess.services.centaur_engine_proxy.config import (
        CONFIG_SECTION,
        DEFAULT_LEVEL,
        LEVEL_KEY,
        load_proxy_config,
    )

    config = load_proxy_config(Settings.read)
    level = str(Settings.read(CONFIG_SECTION, LEVEL_KEY, DEFAULT_LEVEL)) or DEFAULT_LEVEL
    return jsonify({"engine": config.engine_name, "level": level, "options": config.options})


@app.route("/api/system/centaur-engine", methods=["POST"])
@requires_auth
def api_set_centaur_engine():
    """Set the engine and strength level the Centaur proxy uses. Requires auth.

    Body: {"engine": str, "level": str}. The level is resolved server-side to the
    engine's profile options (see :func:`_resolve_centaur_engine_options`) and
    persisted -- the level for re-selection and the resolved options as a JSON
    string the proxy reads at its next launch. The proxy still clamps Hash to the
    memory floor for every engine except Original DGT Stockfish, which is given
    what Centaur asks for (see ``memory_limits_for``); every engine gets the
    MultiPV Centaur sends for its level.
    """
    from universalchess.services.centaur_engine_proxy.config import (
        CONFIG_SECTION,
        DEFAULT_ENGINE,
        DEFAULT_LEVEL,
        ENGINE_KEY,
        LEVEL_KEY,
        OPTIONS_KEY,
    )

    body = request.get_json(silent=True) or {}
    engine = str(body.get("engine") or DEFAULT_ENGINE).strip() or DEFAULT_ENGINE
    level = body.get("level", DEFAULT_LEVEL)
    if not isinstance(level, str):
        return jsonify({"success": False, "error": "level must be a string"}), 400
    level = level.strip() or DEFAULT_LEVEL
    options = _resolve_centaur_engine_options(engine, level)
    save_all_settings(
        {
            CONFIG_SECTION: {
                ENGINE_KEY: engine,
                LEVEL_KEY: level,
                OPTIONS_KEY: json.dumps(options),
            },
        }
    )
    return jsonify({"success": True, "engine": engine, "level": level, "options": options})


def _centaur_is_running() -> bool:
    """Whether the original Centaur software is currently running.

    Detection matches the centaur main process by exact name. This is robust
    across both launch modes -- translate runs ``./centaur`` as the pi user and
    direct runs the pinned helper which execs the binary as root -- but the
    process name is ``centaur`` in both, while its engine subprocess has a
    different name and is not matched.
    Process names under ``/proc`` are world-readable, so the (non-root) web
    process can see a root-owned direct-mode centaur too. psutil reads them
    in-process; the board does not depend on procps, which provides pgrep. A
    name psutil cannot read comes back as None and does not match.
    """
    return any(proc.info["name"] == "centaur" for proc in psutil.process_iter(["name"]))


@app.route("/api/system/centaur-status", methods=["GET"])
def api_get_centaur_status():
    """Report whether the original Centaur software is currently running.

    Read-only and unauthenticated like the other GET probes. The Original Centaur
    card polls this so its single action button stays state-aware: it offers
    "Switch to Original Centaur" when stopped and "Return to Universal Chess"
    when running.
    """
    return jsonify({"running": _centaur_is_running()})


@app.route("/api/system/return-to-universal", methods=["POST"])
@requires_auth
def api_system_return_to_universal():
    """End the original Centaur software so Universal Chess can reclaim the board.

    Requires authentication. Counterpart to run-centaur, used when centaur is
    running. While centaur runs, the Universal Chess main process is blocked
    inside its handoff, but its settings subscriber still receives board
    commands, so:

    1. In translate mode, send ``return_from_centaur`` to the board process. Its
       serial tap presses Play/Pause for Centaur, so the DGT software saves its
       settings, games and clocks and exits by itself -- the same return as a
       held BACK, including its fallback stop when no save can be confirmed.
    2. In direct mode there is no tap, and an undelivered command reaches
       nobody, so stop centaur through the pinned ``uc-centaur-launch stop``
       helper. Direct mode runs centaur as root, so a plain ``pkill`` from this
       service user is refused with EPERM. This stop skips the DGT save.

    Either way the blocked board service finishes its own teardown: it
    restores any intercepted UART node and schedules its own restart after
    Centaur exits. A restart forced directly from the web process could
    interrupt the UART restore, leaving /dev/ttyS0 pointed at an obsolete
    pseudo-terminal, so this endpoint never restarts anything; Guillaume
    (@Yogilours) found that race on a physical board
    (https://github.com/adrian-dybwad/Universal-Chess/issues/9). The stop is a
    fixed argv with no user input, behind ``@requires_auth``.
    """
    import subprocess  # nosec B404 - fixed, trusted commands below, no user input

    from universalchess.board.settings import Settings
    from universalchess.services.game_broadcast import send_board_command
    from universalchess.services.power import CENTAUR_STOP_CMD, centaur_direct_mode_enabled

    if not centaur_direct_mode_enabled(Settings.read) and send_board_command("return_from_centaur"):
        return jsonify({"success": True})
    subprocess.run(CENTAUR_STOP_CMD, check=False, timeout=5)  # noqa: S603  # nosec B603 - pinned helper argv, no shell, no user input
    return jsonify({"success": True})


def _resolve_centaur_import_script(filename):
    """Locate a Centaur SD image-generator script to offer for download.

    Prefers the packaged copy under /opt/universalchess/tools (installed by the
    build) and falls back to the repo tools/ dir for development. ``filename`` is
    one of the allow-listed script names (never user-controlled path input), so
    this cannot be used to read arbitrary files. Returns the path, or None if
    neither location has it.
    """
    from universalchess.paths import BASE_DIR

    bases = [
        os.path.join(BASE_DIR, "tools", "centaur-import"),
        str(pathlib.Path(__file__).resolve().parents[3] / "tools" / "centaur-import"),
    ]
    for base in bases:
        # safe_under_base resolves filename under base and enforces containment,
        # returning None on any escape. filename comes from a fixed allow-list, so
        # this is defense in depth (and keeps the path provably contained).
        candidate = safe_under_base(base, filename)
        if candidate is not None and os.path.isfile(candidate):
            return candidate
    return None


@app.route("/api/system/centaur-import-script", methods=["GET"])
def api_system_centaur_import_script():
    """Serve a make-centaur-image helper as a download.

    The user runs this on the computer holding the original SD card to produce
    the uploadable image. ``?platform=unix`` (default, the shell script) or
    ``?platform=windows`` (the PowerShell script) selects which. The OS reads the
    raw ext4 partition differently (dd on macOS/Linux, raw PhysicalDrive on
    Windows) but both emit the same centaur-sd.img.gz. Read-only and
    unauthenticated like the other GET helpers: these are fixed, secret-free
    scripts. Served as an attachment so the browser saves rather than renders.

    The platform is resolved to a script name with explicit branches assigning
    constant literals (not a dict lookup keyed by the request value), so no
    request-derived data flows into the served path.
    """
    platform = request.args.get("platform", "unix")
    if platform == "windows":
        filename = "make-centaur-image.ps1"
        mimetype = "text/plain"
    elif platform == "unix":
        filename = "make-centaur-image.sh"
        mimetype = "text/x-shellscript"
    else:
        return jsonify({"success": False, "error": "Unknown platform."}), 400
    script_path = _resolve_centaur_import_script(filename)
    if script_path is None:
        return jsonify({"success": False, "error": "Import script not found."}), 404
    return send_file(
        script_path,
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
    )


def _run_centaur_import(image_path):
    """Background worker: install the Centaur app from the saved image.

    Runs on a daemon thread so the upload POST can return immediately and the UI
    can poll ``/api/system/centaur-import/status`` for live progress -- the whole
    reason this is async is that the post-upload work (decompress/mount/copy plus,
    on a 64-bit host, an armhf ``apt`` install) can take minutes, during which the
    old synchronous flow left the bar frozen at 100%. Each stage is forwarded into
    the shared import store via the callback; the terminal result is recorded with
    ``finish``. The uploaded ~200 MB image is always deleted afterwards.

    The CentaurImportError message is author-written and path-free, so it is safe
    to store for the client; an unexpected error is logged server-side and
    reported generically (no exception text leaks to the UI).

    Both terminal failures are also recorded to the Event Log. The unexpected
    branch used to write the real exception only to ~/debug.log, which is
    truncated on every boot, so by the time a user reported the failure and
    rebooted, the only surviving evidence was the words "Import failed".
    """
    from universalchess.services.centaur_import import (
        CentaurImportError,
        install_from_image,
    )

    try:
        install_from_image(
            image_path,
            stage_callback=lambda stage, message: _centaur_import_store.update(stage, message),
        )
        _centaur_import_store.finish(success=True)
    except CentaurImportError as e:
        # The step that raised has already logged its own detail; this records
        # the terminal outcome so the log ends with the reason the user saw.
        log_import_event(f"Import failed: {e}", level="error")
        _centaur_import_store.finish(success=False, error=str(e))
    except Exception as e:
        app.logger.exception("Centaur import failed")
        log_import_event(f"Import failed unexpectedly: {type(e).__name__}: {e}", level="error")
        _centaur_import_store.finish(success=False, error="Import failed")
    finally:
        try:
            if os.path.exists(str(image_path)):
                os.remove(str(image_path))
        except OSError as e:
            # A tmp dir accumulating ~200 MB images is itself a cause of the next
            # upload failing, so the leak is recorded rather than swallowed.
            log_import_event(
                f"Could not delete the uploaded image after the import: {type(e).__name__}: {e}",
                level="warning",
            )


def _start_centaur_import(image_path):
    """Initialize the persisted import state and spawn the install thread.

    Caller is responsible for validating the upload and that no import is already
    active (mirrors _start_engine_install).
    """
    _centaur_import_store.start()
    thread = threading.Thread(target=_run_centaur_import, args=(image_path,), daemon=True)
    thread.start()


@app.route("/api/system/import-centaur", methods=["POST"])
@requires_auth
def api_system_import_centaur():
    """Start installing the original Centaur software from an uploaded SD image.

    Accepts a multipart upload (field ``image``) of the gzip ext4 image produced
    by tools/centaur-import/make-centaur-image.sh. The file is streamed to the
    service tmp dir (the dir the mount helper allow-lists), then the import runs on
    a background thread (decompress -> loop-mount read-only -> extract to the
    managed CENTAUR_HOME with debug cruft stripped -> validate -> provision armhf
    support on 64-bit -> hook the engine proxy). The endpoint returns 202
    immediately; the client polls ``/api/system/centaur-import/status`` for stage,
    percent, and the terminal result. On success the Original Centaur
    Switch/Return controls become available.

    Returns 400 when the upload is missing/misnamed, 409 when an import is already
    running, and 202 once the background install has started. Failures inside the
    install (e.g. a missing-files image) surface through the status endpoint's
    result, not this response.

    Every outcome is recorded to the Event Log, including the rejections. A
    rejection is invisible the moment the page closes, and the reported trouble
    is "I uploaded it and nothing happened" -- whether the board received a file
    at all, and whether it received the whole ~200 MB or a fragment cut short by
    a proxy, is the first question and nothing answered it.
    """
    from universalchess.paths import TMP_DIR

    upload = request.files.get("image")
    if upload is None or not upload.filename:
        log_import_event("Upload rejected: no image file in the request", level="warning")
        return jsonify({"success": False, "error": "No image file was uploaded."}), 400

    # Logged rather than the raw filename: secure_filename strips path separators
    # and control characters, and json.dumps escapes the rest, so a crafted name
    # cannot forge a log line.
    safe = secure_filename(upload.filename)
    # Only the gzip image artifact is accepted; a wrong file is user error (400),
    # not a server fault.
    if not safe.endswith(".gz"):
        log_import_event(f"Upload rejected: '{safe}' is not a .gz image", level="warning")
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Upload must be the .img.gz image produced by make-centaur-image.sh.",
                }
            ),
            400,
        )

    if _centaur_import_store.status_dict()["active"]:
        # Ties the rejected retries to the earlier import: repeated 409s are the
        # symptom of one import that never finished, not of the file being sent.
        log_import_event("Upload rejected: an import is already in progress", level="warning")
        return jsonify({"success": False, "error": "A Centaur import is already in progress."}), 409

    os.makedirs(TMP_DIR, exist_ok=True)
    # Contain the save path inside TMP_DIR; this is also the dir the mount helper
    # restricts images to, so a path that escapes it would be refused downstream.
    target = safe_under_base(TMP_DIR, safe)
    if target is None:
        log_import_event(f"Upload rejected: '{safe}' is not a valid filename", level="warning")
        return jsonify({"success": False, "error": "Invalid image filename."}), 400

    try:
        # FileStorage.save streams the body to disk in chunks rather than holding
        # the ~200 MB image in memory. The background worker owns cleanup of the
        # saved file (it must outlive this request).
        upload.save(str(target))
        saved_bytes = os.path.getsize(str(target))
    except OSError as e:
        # The response stays generic (CWE-209); this is the only place the reason
        # for a failed 200 MB write -- typically a full or read-only tmp dir --
        # is preserved where the import screen shows it.
        log_import_event(
            f"Saving the uploaded image failed: {type(e).__name__}: {e}", level="error"
        )
        raise

    log_import_event(f"Upload received: {safe} ({format_bytes(saved_bytes)})")
    _start_centaur_import(target)
    return jsonify({"success": True, "status": "started"}), 202


@app.route("/api/system/centaur-import/status", methods=["GET"])
def api_system_centaur_import_status():
    """Get current Centaur SD-import progress.

    Returns the structured state (stage, message, derived percent, active,
    interrupted, result). Percent is computed at read time so the long armhf-apt
    stage creeps between polls without the backend ticking. Unauthenticated like
    the engine status poll -- it exposes only progress, no control.
    """
    return jsonify(_centaur_import_store.status_dict())


# ============================================================================
# Connectivity - WiFi
# ============================================================================
# The WiFi system calls (iwlist/nmcli/rfkill) run in this web process via the
# shared, UI-agnostic universalchess.connectivity.wifi core (same code the board
# menu uses). Status is read-only and unauthenticated like other GET endpoints;
# scan/connect/forget/enable are privileged (sudo) and change network state, so
# they require authentication. Changing or forgetting the active network can drop
# the very connection the browser is using; the UI warns before doing so.


@app.route("/api/connectivity/wifi/status", methods=["GET"])
def api_wifi_status():
    """Return current WiFi adapter status (enabled, connected SSID, IP, signal)."""
    from universalchess.epaper.wifi_info import get_wifi_status

    return jsonify(get_wifi_status())


@app.route("/api/connectivity/wifi/scan", methods=["POST"])
@requires_auth
def api_wifi_scan():
    """Scan for nearby WiFi networks. Requires authentication (privileged scan)."""
    from universalchess.connectivity import wifi as wifi_core

    return jsonify({"networks": wifi_core.scan_networks(app.logger)})


@app.route("/api/connectivity/wifi/saved", methods=["GET"])
@requires_auth
def api_wifi_saved():
    """List saved WiFi networks, flagging the active one. Requires authentication."""
    from universalchess.connectivity import wifi as wifi_core

    return jsonify({"networks": wifi_core.list_saved_networks(app.logger)})


@app.route("/api/connectivity/wifi/connect", methods=["POST"])
@requires_auth
def api_wifi_connect():
    """Connect to a WiFi network. Requires authentication.

    Body: {"ssid": str, "password"?: str}. Returns the core's success flag and a
    short human-readable message (e.g. "Wrong password") on failure.
    """
    from universalchess.connectivity import wifi as wifi_core

    body = request.get_json(silent=True) or {}
    ssid = (body.get("ssid") or "").strip()
    if not ssid:
        return jsonify({"success": False, "error": "No SSID provided"}), 400
    password = body.get("password") or None
    success, message = wifi_core.connect_network(ssid, password, app.logger)
    status_code = 200 if success else 400
    return jsonify({"success": success, "message": message}), status_code


@app.route("/api/connectivity/wifi/forget", methods=["POST"])
@requires_auth
def api_wifi_forget():
    """Forget a saved WiFi network. Requires authentication.

    Body: {"ssid": str}. Returns success=False with 404 if no matching saved
    profile existed, so the UI does not claim it forgot a network it never had.
    """
    from universalchess.connectivity import wifi as wifi_core

    body = request.get_json(silent=True) or {}
    ssid = (body.get("ssid") or "").strip()
    if not ssid:
        return jsonify({"success": False, "error": "No SSID provided"}), 400
    removed = wifi_core.forget_network(ssid, app.logger)
    if removed:
        return jsonify({"success": True, "message": f"Forgot {ssid}"})
    return jsonify({"success": False, "error": "No saved network found"}), 404


@app.route("/api/connectivity/wifi/enable", methods=["POST"])
@requires_auth
def api_wifi_enable():
    """Enable or disable the WiFi radio via rfkill. Requires authentication.

    Body: {"enabled": bool}.
    """
    from universalchess.epaper.wifi_info import disable_wifi, enable_wifi

    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("enabled"))
    ok = enable_wifi() if enabled else disable_wifi()
    return jsonify({"success": ok, "enabled": enabled})


# ============================================================================
# Connectivity - Bluetooth
# ============================================================================
# Read/manage operations run in this web process over the system D-Bus via the
# shared connectivity.bluetooth helpers (BlueZ allows multiple client
# connections and these never touch the board's pairing agent). Pairing a new
# keyboard and confirming an incoming pairing require the board's KeyboardDisplay
# agent in the main process, so those are routed over IPC (board_command +
# SSE events), not handled here. All actions require authentication.


@app.route("/api/connectivity/bluetooth/status", methods=["GET"])
def api_bt_status():
    """Return Bluetooth radio state and the list of paired devices."""
    from universalchess.connectivity import bluetooth as bt

    return jsonify(bt.get_status(log=app.logger))


@app.route("/api/connectivity/bluetooth/enable", methods=["POST"])
@requires_auth
def api_bt_enable():
    """Enable or disable the Bluetooth radio. Body: {"enabled": bool}."""
    from universalchess.connectivity import bluetooth as bt

    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("enabled"))
    ok = bt.set_enabled(enabled, log=app.logger)
    return jsonify({"success": ok, "enabled": enabled})


@app.route("/api/connectivity/bluetooth/scan", methods=["POST"])
@requires_auth
def api_bt_scan():
    """Scan for nearby Bluetooth keyboards (bounded window). Requires auth."""
    from universalchess.connectivity import bluetooth as bt

    return jsonify({"devices": bt.scan_keyboards(log=app.logger)})


def _bt_device_action(action):
    """Run ``action(bt, address)`` for the address in the request body.

    Shared by the disconnect and forget endpoints: validates the address (the
    manager raises ValueError on a malformed MAC -> 400) and maps the boolean
    result to a JSON response.
    """
    from universalchess.connectivity import bluetooth as bt

    body = request.get_json(silent=True) or {}
    address = (body.get("address") or "").strip()
    if not address:
        return jsonify({"success": False, "error": "No address provided"}), 400
    try:
        ok = action(bt, address)
    except ValueError:
        return jsonify({"success": False, "error": "Invalid address"}), 400
    return jsonify({"success": ok})


@app.route("/api/connectivity/bluetooth/connect", methods=["POST"])
@requires_auth
def api_bt_connect():
    """Connect an already-paired Bluetooth device. Body: {"address": str}."""
    from universalchess.connectivity import bluetooth as bt

    body = request.get_json(silent=True) or {}
    address = (body.get("address") or "").strip()
    if not address:
        return jsonify({"success": False, "error": "No address provided"}), 400
    try:
        status = bt.connect_device_status(address)
    except ValueError:
        return jsonify({"success": False, "error": "Invalid address"}), 400
    if status == "ok":
        return jsonify({"success": True})
    if status == "auth_failed":
        return jsonify(
            {
                "success": False,
                "stalePairing": True,
                "error": "Saved pairing was rejected. Remove it and pair again?",
            }
        )
    return jsonify(
        {
            "success": False,
            "error": "Could not connect. Make sure the device is on and nearby.",
        }
    )


@app.route("/api/connectivity/bluetooth/disconnect", methods=["POST"])
@requires_auth
def api_bt_disconnect():
    """Disconnect a connected Bluetooth device. Body: {"address": str}."""
    return _bt_device_action(lambda bt, addr: bt.disconnect_device(addr))


@app.route("/api/connectivity/bluetooth/forget", methods=["POST"])
@requires_auth
def api_bt_forget():
    """Forget (unpair) a Bluetooth device. Body: {"address": str}."""
    return _bt_device_action(lambda bt, addr: bt.forget_device(addr))


@app.route("/api/connectivity/bluetooth/pair", methods=["POST"])
@requires_auth
def api_bt_pair():
    """Pair a new Bluetooth keyboard via the board. Body: {"address": str}.

    Pairing needs the board's KeyboardDisplay agent (main process), so this is a
    fire-and-forget command to the board. Progress is reported back over SSE as
    'bt_passkey' (code to show) and 'bt_pair_result' (started/success) events,
    which the Connectivity page listens for.
    """
    from universalchess.services.game_broadcast import send_board_command

    body = request.get_json(silent=True) or {}
    address = (body.get("address") or "").strip()
    if not address:
        return jsonify({"success": False, "error": "No address provided"}), 400
    sent = send_board_command("bt_pair", {"address": address})
    if sent:
        return jsonify({"success": True, "message": "Pairing started"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/connectivity/bluetooth/pair-confirm", methods=["POST"])
@requires_auth
def api_bt_pair_confirm():
    """Accept or reject an incoming Bluetooth pairing shown on the board.

    Body: {"accept": bool}. Resolves the board's active pairing prompt (the same
    one shown on the e-paper) from the web, mirrored with the board so whichever
    surface acts first decides.
    """
    from universalchess.services.game_broadcast import send_board_command

    body = request.get_json(silent=True) or {}
    accept = bool(body.get("accept"))
    sent = send_board_command("bt_pair_confirm", {"accept": accept})
    if sent:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Board not running"}), 503


# ============================================================================
# Connectivity - Chromecast
# ============================================================================
# Discovery is a stateless mDNS scan run in this web process. The active stream
# is owned by the ChromecastService singleton in the board (main) process (it
# also writes the e-paper snapshots the stream serves), so start/stop are board
# commands and the current status is mirrored to the web over SSE
# ('chromecast_state' events). All actions require authentication.


@app.route("/api/connectivity/chromecast/discover", methods=["POST"])
@requires_auth
def api_cast_discover():
    """Discover Chromecast devices on the network (bounded scan). Requires auth."""
    from universalchess.connectivity import chromecast as cast

    return jsonify({"devices": cast.discover(log=app.logger)})


@app.route("/api/connectivity/chromecast/start", methods=["POST"])
@requires_auth
def api_cast_start():
    """Start streaming the board to a Chromecast device. Body: {"device": str}."""
    from universalchess.services.game_broadcast import send_board_command

    body = request.get_json(silent=True) or {}
    device = (body.get("device") or "").strip()
    if not device:
        return jsonify({"success": False, "error": "No device provided"}), 400
    source = read_cast_source()
    sent = send_board_command(
        "chromecast_start",
        {"device": device, "source": source},
    )
    if sent:
        return jsonify({"success": True, "message": f"Streaming to {device}"})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/connectivity/chromecast/source", methods=["GET"])
def api_cast_source_get():
    """Return the selected Chromecast display source."""
    return jsonify({"useLiveBoard": read_use_live_board()})


@app.route("/api/connectivity/chromecast/source", methods=["POST"])
@requires_auth
def api_cast_source_set():
    """Persist the selected Chromecast display source. Body: {"useLiveBoard": bool}."""
    body = request.get_json(silent=True) or {}
    raw_value = body.get("useLiveBoard", True)
    use_live_board = (
        raw_value if isinstance(raw_value, bool) else parse_config_bool(raw_value, default=True)
    )
    write_use_live_board(use_live_board)
    broadcast_sse_event("settings_changed")
    return jsonify({"success": True, "useLiveBoard": use_live_board})


@app.route("/api/connectivity/chromecast/stop", methods=["POST"])
@requires_auth
def api_cast_stop():
    """Stop streaming. Body: optional {"device": str} to stop one device.

    With no device (or empty), stops every active stream ("Stop all").
    """
    from universalchess.services.game_broadcast import send_board_command

    body = request.get_json(silent=True) or {}
    device = (body.get("device") or "").strip()
    payload = {"device": device} if device else {}
    sent = send_board_command("chromecast_stop", payload)
    if sent:
        msg = f"Stopped {device}" if device else "Streaming stopped"
        return jsonify({"success": True, "message": msg})
    return jsonify({"success": False, "error": "Board not running"}), 503


@app.route("/api/connectivity/chromecast/status", methods=["POST"])
@requires_auth
def api_cast_status():
    """Ask the board to (re)broadcast its current Chromecast status over SSE.

    The status lives in the board process; this triggers a 'chromecast_state'
    event the Connectivity page consumes, so the page can fill on load without a
    request/response IPC channel.
    """
    from universalchess.services.game_broadcast import send_board_command

    sent = send_board_command("chromecast_status")
    return jsonify({"success": bool(sent)})


@app.route("/api/sprites/<sheet>/image", methods=["GET"])
def api_get_sprite_image(sheet):
    """Serve the full sprite sheet as a scaled PNG for the Sprites preview.

    Renders every piece in the sheet (both the light-square and dark-square
    rows) so the web Sprites selector can show exactly what the board draws.
    For code-drawn sheets (SPLIT and COLORWAY), which store pieces separately
    from the board, a small board/piece preview is composed in code so the
    selector shows the composited result rather than the raw ink/mask/alpha
    data. The sheet name is validated against the discovered set, so it cannot
    be used for path traversal.
    """
    try:
        from universalchess.epaper.chess_board import (
            compose_preview_strip,
            detect_sheet_layout,
            image_has_alpha,
        )
        from universalchess.paths import RESOURCES_DIR, USER_RESOURCES_DIR
        from universalchess.resources import ResourceLoader

        loader = ResourceLoader(RESOURCES_DIR, USER_RESOURCES_DIR)
        if sheet not in loader.list_chess_sprite_sheets():
            abort(404)

        # get_chess_sprites resolves the .bmp/.png file and returns the renderer-
        # ready image (1-bit for LEGACY/SPLIT, RGBA for COLORWAY).
        img = loader.get_chess_sprites(sheet)
        if img is None:
            abort(404)

        layout = detect_sheet_layout(img.width, img.height, has_alpha=image_has_alpha(img))
        if layout.draws_squares:
            # Code-drawn layouts have no baked squares: compose a 12-col x 2-row
            # preview (each piece on a light row 0 and a dithered dark row 1) so
            # the selector shows what the board actually composites.
            img = compose_preview_strip(img, layout)

        if img.mode not in ("L", "RGB"):
            img = img.convert("L")
        scaled = img.resize(
            (img.width * SPRITE_PREVIEW_SCALE, img.height * SPRITE_PREVIEW_SCALE),
            Image.NEAREST,
        )

        buf = io.BytesIO()
        scaled.save(buf, format="PNG")
        buf.seek(0)
        return send_file(buf, mimetype="image/png")
    except OSError as e:
        # The sheet file is unreadable or not a decodable image (PIL's
        # UnidentifiedImageError is an OSError); it has no preview to show.
        app.logger.warning(f"Failed to render sprite sheet '{sheet}': {e}")
        abort(404)


# Engine option profiles are editable for every installed engine. The schema is
# discovered by probing the binary's UCI options (services.uci_schema); the
# writable config/engines/<name>.uci -- generated on first use, never shipped --
# holds the selectable sections the engine player loads at game start. Editing
# reads/writes that file (the [DEFAULT] section is preserved), so edits take
# effect on the next game.
from universalchess.services import (
    engine_bootstrap,
    engine_failure_record,
    engine_profiles,
    profile_references,
    uci_schema,
)
from universalchess.services.engine_registry import (
    LOAD_FAILURE_BINARY_MISSING,
    sanitize_detail,
    sanitize_reason_code,
)

# Durable per-engine record of the last install/initialize failure. Module-level
# like the install-state store so tests can swap in a temp-backed instance.
_engine_failure_store = engine_failure_record.STORE


def _failure_payload(engine_name):
    """Serialize an engine's last failure for the management card, or None.

    Only fixed tokens and a timestamp cross this boundary. This endpoint is not
    auth-gated, and the exception text the reason was derived from carries the
    engine's absolute path; the fuller message goes to the auth-gated event log.
    The record is re-checked against the published vocabulary on the way out
    rather than trusted for having been checked on the way in, since it is read
    back from a file that outlives the process that wrote it.
    """
    failure = _engine_failure_store.get(engine_name)
    if failure is None:
        return None
    return {
        "phase": failure.phase,
        "reason_code": sanitize_reason_code(failure.reason_code),
        "detail": sanitize_detail(failure.detail),
        "failed_at": failure.failed_at,
        "dismissed": failure.dismissed,
    }


def _custom_engine_binary_present(custom):
    """Whether an operator-added engine's binary is present and executable.

    Resolved under the engines dir through the containment guard so a path built
    from the registry-stored id cannot escape it. Lives here rather than in the
    shared view because that resolution is this process's concern: the view is
    given the answer, not the directory.
    """
    binary = safe_under_base(_ENGINES_DIR, custom.id)
    return binary is not None and os.path.exists(binary) and os.access(binary, os.X_OK)


def _custom_engine_payload(row):
    """Serialize a custom engine row, adding the fields only the web renders.

    Custom engines expose no ref picker: they have no catalog entry and no repo
    to track. They carry no documentation link either -- ``custom.url``, when
    there is one, is where the binary was downloaded from rather than a page
    describing the engine, and it is already in the description.
    """
    return {
        "name": row.name,
        "display_name": row.display_name,
        "summary": row.summary,
        "description": row.description,
        "info_url": "",
        "license_id": "",
        "source_url": "",
        "installed": row.installed,
        # Custom engines declare no companion nets, so they are never a repair
        # candidate; the fields keep the shape identical to catalog rows.
        "needs_repair": row.needs_repair,
        "can_repair": False,
        "missing_net_count": 0,
        "is_system_package": row.is_system_package,
        "tier": row.tier,
        "can_uninstall": row.can_uninstall,
        "estimated_install_minutes": row.estimated_install_minutes,
        "has_prebuilt": False,
        # Custom engines are probed for their schema just like catalog engines,
        # so they are editable whenever their binary is present.
        "has_profiles": row.installed,
        "profiles_ready": row.installed
        and uci_schema.has_seeded_profiles(
            row.name,
            config_path=_config_uci_path(row.name),
        ),
        "last_failure": row.last_failure,
        "supported": row.supported,
        "unsupported_reason": row.unsupported_reason,
        "source_installable": False,
        "recommended_ref": None,
        "installed_ref": None,
        "is_custom": True,
    }


def _config_uci_path(engine_name):
    """Resolve the writable config ``.uci`` path for an engine.

    Guards the engine name against path traversal via ``safe_under_base``;
    returns ``None`` if the name is empty or escapes the engines config dir.
    """
    return safe_under_base(os.path.join(CONFIG_DIR, "engines"), f"{engine_name}.uci")


def _seed_and_probe_schema(engine_name, config_path):
    """Seed the writable config (if absent) and probe the engine's schema.

    Deliberately uses ``seed_config`` (create-if-absent), NOT ``reconcile_config``:
    opening the editor is a read, not a net-change event, and an add-only
    reconcile here would re-add sections the user intentionally deleted (fighting
    the user). Reconciliation with the on-disk net set happens only when the nets
    actually change -- after a repair/top-up (see ``_run_engine_repair``).

    Returns the schema groups. Raises ``uci_schema.EngineProbeError`` when the
    binary is missing or cannot be launched, which callers translate into a
    "not editable"/"not installed" response.
    """
    uci_schema.seed_config(engine_name, config_path=config_path)
    return uci_schema.get_schema(engine_name)


@app.route("/api/engines/<engine_name>/uci-schema", methods=["GET"])
@app.route("/api/engines/<engine_name>/profiles", methods=["GET"])
def api_get_engine_uci_schema(engine_name):
    """Return the probed option schema and current sections for an engine.

    Probes the installed binary for its real UCI options and seeds the writable
    config on first use. Engines that cannot be probed return ``editable: false``
    with an ``unavailable_reason``: a missing binary and one that is present but
    will not launch both land here, and reporting both as "not installed" is what
    let an engine show an Installed badge and a "not installed" editor at once.
    Sections come from the writable config.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    try:
        groups = _seed_and_probe_schema(engine_name, config_path)
    except uci_schema.EngineProbeError as probe_error:
        return jsonify(
            {
                "engine": engine_name,
                "editable": False,
                "schema": [],
                "profiles": [],
                "case_collisions": [],
                "unavailable_reason": sanitize_reason_code(probe_error.reason_code),
            }
        )
    from universalchess.services import engine_defaults

    advertised = [field.key for group in groups for field in group.fields]
    return jsonify(
        {
            "engine": engine_name,
            "editable": True,
            "unavailable_reason": None,
            "schema": engine_profiles.schema_to_json(groups),
            "shared": engine_defaults.engine_shared_state(config_path, advertised),
            # Enrich with the same display labels the Elo picker uses
            # (Default (Unlimited) / Default (1500 ELO)) so the profile editor list
            # never drifts from Players/board strength rows.
            "profiles": _profiles_with_labels(engine_name, config_path),
            "case_collisions": _case_collisions(config_path),
        }
    )


def _profiles_with_labels(engine_name, config_path):
    """Return the engine's profiles as ``{id, name, label, values}`` rows.

    ``id`` is the profile's identity and the value stored as a player's
    strength; ``name`` is the user-authored name, empty when unnamed; ``label``
    is projected from the values by the same builder the strength pickers use, so
    the editor's list cannot drift from them.
    """
    return engine_profiles.profile_rows(
        config_path, uci_schema.projection_for_engine(engine_name, config_path)
    )


def _case_collisions(config_path):
    """Case-only duplicate profile name groups for the reconcile UI."""
    return engine_profiles.case_collision_groups(engine_profiles.read_profile_names(config_path))


def _repointed_payload(references):
    """Serialize repointed profile references for a mutation response.

    Every profile mutation reports what it moved so the consequence is visible at
    the moment of the action. Silence was the original defect: a slot left naming
    a deleted section falls back to the engine-wide ``[DEFAULT]`` at game start
    with no error, so the strength change was only discoverable by playing.
    """
    return [
        {
            "setting": reference.description,
            "from": reference.profile,
            "to": reference.repointed_to,
        }
        for reference in references
    ]


def _repair_profile_references(engine_name, config_path):
    """Repoint settings that name a profile this engine no longer has.

    Used after a delete or a re-seed. Compares the stored references against the
    profiles that exist now, so a reset that re-derives the same ladder moves
    nothing.
    """
    return profile_references.repair_dangling(
        engine_name,
        engine_profiles.read_profile_names(config_path),
        resolve_options=_resolve_centaur_engine_options,
    )


# Profile mutations use POST, not PUT/DELETE: the app's WebDAV before_request
# (handle_preflight) intercepts every PUT/DELETE app-wide and demands WebDAV
# auth, so REST routes cannot use those verbs. All engine endpoints (install,
# uninstall, resume, cancel) already use POST for the same reason.
# ``profiles/reset`` is registered before ``profiles/<profile_id>`` so the
# literal path is not captured as a profile id.
@app.route("/api/engines/<engine_name>/profiles/reset", methods=["POST"])
@requires_auth
def api_reset_engine_profiles(engine_name):
    """Delete the writable ``.uci`` and re-seed strength profiles from a probe.

    Escape hatch for a stuck Default-only config (or discarded custom profiles).
    Returns the same shape as GET profiles so the editor can refresh in one
    round-trip.

    404 only when the binary is genuinely absent; an installed engine that will
    not launch answers 409 with its reason code. The distinction matters because
    the reported symptom was a user clicking Reset repeatedly against a 404
    saying the engine was not installed while its card said it was -- a response
    describing a state they could see was false.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    try:
        engine_bootstrap.reset_profiles(
            engine_name,
            config_path=config_path,
            store=_engine_failure_store,
        )
        groups = uci_schema.get_schema(engine_name)
    except uci_schema.EngineProbeError as probe_error:
        if probe_error.reason_code == LOAD_FAILURE_BINARY_MISSING:
            return jsonify({"success": False, "error": "Engine is not installed"}), 404
        return jsonify(
            {
                "success": False,
                "error": "Engine is installed but did not start",
                "reason_code": sanitize_reason_code(probe_error.reason_code),
                "detail": sanitize_detail(probe_error.detail),
            }
        ), 409
    return jsonify(
        {
            "success": True,
            "engine": engine_name,
            "editable": True,
            "schema": engine_profiles.schema_to_json(groups),
            "profiles": _profiles_with_labels(engine_name, config_path),
            "case_collisions": _case_collisions(config_path),
            # Reset discards custom profiles and re-derives the ladder from a fresh
            # probe, so a stored reference to a discarded profile -- or to a rung this
            # engine version no longer advertises -- would dangle.
            "repointed": _repointed_payload(_repair_profile_references(engine_name, config_path)),
        }
    )


@app.route("/api/engines/<engine_name>/profiles", methods=["POST"])
@requires_auth
def api_create_engine_profile(engine_name):
    """Create a profile under a freshly generated id. Body: ``{"values": {...}}``.

    Creation is its own endpoint because the identity does not exist yet, and the
    server mints it: an id has to be unique within the file, and a client that
    proposed one would be racing every other client. It is what lets a profile be
    created without naming it -- editing the reserved ``Default`` forks a new
    profile here, where it used to demand a name up front and use it as the
    identity.

    A user-authored label travels as ``Name`` inside ``values``, validated as
    metadata like any other key, so it is editable afterwards and no reference
    depends on it.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    try:
        groups = _seed_and_probe_schema(engine_name, config_path)
    except uci_schema.EngineProbeError:
        return jsonify({"success": False, "error": "Engine is not installed"}), 404
    values = (request.get_json(silent=True) or {}).get("values", {})
    value_error = engine_profiles.validation_error(groups, values)
    if value_error is not None:
        return jsonify({"success": False, "error": value_error}), 400
    profile_id = engine_profiles.new_profile_id(engine_profiles.read_profile_names(config_path))
    engine_profiles.write_profile(config_path, profile_id, values, groups)
    return jsonify(
        {
            "success": True,
            "id": profile_id,
            "profiles": _profiles_with_labels(engine_name, config_path),
            "case_collisions": _case_collisions(config_path),
        }
    )


@app.route("/api/engines/<engine_name>/profiles/reconcile-case", methods=["POST"])
@requires_auth
def api_reconcile_engine_profile_case(engine_name):
    """Keep one spelling of a case-colliding profile and delete the twins.

    Body: ``{"keep": "<exact section name>"}``. Used when a ``.uci`` file has
    both e.g. ``[Attacker]`` and ``[attacker]`` -- saving either used to
    overwrite the other via case-insensitive match. 404 when the keep name is
    absent; 400 when there are no case twins or a twin is reserved.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    body = request.get_json(silent=True) or {}
    keep = body.get("keep")
    if not isinstance(keep, str) or not keep:
        return jsonify({"success": False, "error": "keep is required"}), 400
    names = engine_profiles.read_profile_names(config_path)
    if keep not in names:
        return jsonify({"success": False, "error": "Profile not found"}), 404
    group = next(
        (g for g in engine_profiles.case_collision_groups(names) if keep in g),
        None,
    )
    if group is None:
        return jsonify(
            {
                "success": False,
                "error": "No case-variant duplicates for that profile",
            }
        ), 400
    for twin in group:
        if twin == keep:
            continue
        blocked = engine_profiles.delete_blocked_reason(twin)
        if blocked is not None:
            return jsonify({"success": False, "error": blocked}), 400
    removed = engine_profiles.reconcile_case_duplicate(config_path, keep)
    return jsonify(
        {
            "success": True,
            "keep": keep,
            "removed": removed,
            "profiles": _profiles_with_labels(engine_name, config_path),
            "case_collisions": _case_collisions(config_path),
        }
    )


@app.route("/api/engines/<engine_name>/profiles/<profile_id>", methods=["POST"])
@requires_auth
def api_save_engine_profile(engine_name, profile_id):
    """Replace an existing profile's values. Body: ``{"values": {key: value}}``.

    Edits only: a profile that does not exist is a 404, because an identity is
    minted by the server and creation has its own endpoint (``POST /profiles``).
    That is what keeps a client-supplied string from ever becoming a section
    header -- the trap that let a profile be created under a name no route could
    address afterwards.

    Values are validated against the probed engine schema (unknown keys and
    out-of-range values are rejected, not clamped, because engines apply them
    verbatim) before the section is written atomically. The whole section is
    replaced, so the client must submit the complete set of option keys to
    retain; metadata it does not mention (the user-authored ``Name``) is carried
    over by ``write_profile``.

    There is no rename: the id is the identity and never changes, and a
    user-facing rename is an ordinary ``Name`` value in ``values``, which no
    stored reference depends on.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    try:
        groups = _seed_and_probe_schema(engine_name, config_path)
    except uci_schema.EngineProbeError:
        return jsonify({"success": False, "error": "Engine is not installed"}), 404
    body = request.get_json(silent=True) or {}
    values = body.get("values", {})
    # Validate up front and surface the message as a returned value. Catching
    # ProfileValidationError and returning str(e) would route a caught
    # exception's text into the response (CodeQL py/stack-trace-exposure); the
    # value-based checks below carry the same user-facing messages without that.
    if not engine_profiles.is_valid_profile_name(profile_id):
        # Default is reserved (seed-owned); name it so the editor can fork instead.
        # Match case-insensitively so "default" / "DeFaUlT" cannot bypass the guard.
        if (
            isinstance(profile_id, str)
            and profile_id.casefold() == engine_profiles.SEEDED_DEFAULT_PROFILE.casefold()
        ):
            return jsonify(
                {
                    "success": False,
                    "error": "Default is reserved; save your changes as a new profile",
                }
            ), 400
        return jsonify({"success": False, "error": "Invalid profile id"}), 400
    value_error = engine_profiles.validation_error(groups, values)
    if value_error is not None:
        return jsonify({"success": False, "error": value_error}), 400

    names = engine_profiles.read_profile_names(config_path)
    written = profile_id
    if profile_id not in names:
        # Legacy configs hold sections named before identities were generated, so
        # a case-insensitive match is still honoured -- but ambiguous twins are
        # refused rather than overwriting the wrong one.
        matches = engine_profiles.casefold_matches(names, profile_id)
        if len(matches) > 1:
            return jsonify(
                {
                    "success": False,
                    "error": (
                        f"Ambiguous profile name: case variants {matches} exist. "
                        "Keep one spelling first."
                    ),
                    "case_collisions": _case_collisions(config_path),
                }
            ), 409
        if not matches:
            return jsonify({"success": False, "error": "Profile not found"}), 404
        written = matches[0]
    engine_profiles.write_profile(config_path, written, values, groups)
    # The written id is echoed, not the requested one: a legacy reference reaching
    # a section by case-insensitive match must leave the editor holding the
    # spelling that is actually on disk.
    return jsonify(
        {
            "success": True,
            "id": written,
            "profiles": _profiles_with_labels(engine_name, config_path),
            "case_collisions": _case_collisions(config_path),
        }
    )


@app.route("/api/engines/<engine_name>/profiles/<profile_id>/delete", methods=["POST"])
@requires_auth
def api_delete_engine_profile(engine_name, profile_id):
    """Delete a profile section.

    400 if the id is reserved (``Default``, ``DEFAULT``); 404 if the profile does
    not exist. Deletion operates on the writable config directly and does not
    require probing the engine. The settings that referenced the deleted profile
    are repointed to ``Default`` and reported as ``repointed``.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    # Reject the reserved section by value rather than catching the exception
    # delete_profile would raise and echoing it back (CodeQL py/stack-trace-exposure).
    blocked = engine_profiles.delete_blocked_reason(profile_id)
    if blocked is not None:
        return jsonify({"success": False, "error": blocked}), 400
    names = engine_profiles.read_profile_names(config_path)
    if profile_id not in names:
        matches = engine_profiles.casefold_matches(names, profile_id)
        if len(matches) > 1:
            return jsonify(
                {
                    "success": False,
                    "error": (
                        f"Ambiguous profile name: case variants {matches} exist. "
                        "Keep one spelling first."
                    ),
                    "case_collisions": _case_collisions(config_path),
                }
            ), 409
        if not matches:
            return jsonify({"success": False, "error": "Profile not found"}), 404
    removed = engine_profiles.delete_profile(config_path, profile_id)
    if not removed:
        return jsonify({"success": False, "error": "Profile not found"}), 404
    return jsonify(
        {
            "success": True,
            "repointed": _repointed_payload(_repair_profile_references(engine_name, config_path)),
        }
    )


@app.route("/api/engines/<engine_name>/levels", methods=["GET"])
def api_get_engine_levels(engine_name):
    """Return the selectable strength sections for an engine.

    Mirrors the on-device picker: seeds the writable config by probing the
    binary, then returns its profiles as ``{"value", "label"}`` rows (via
    ``strength_level_choices``), always including ``Default``. ``value`` is the
    profile id persisted as the player's ``elo``; ``label`` is projected from the
    profile's own values (an uncapped ``Default`` shows as
    ``"Default (Unlimited)"``). Falls back to a single ``Default`` row when the
    engine cannot be probed or the name is invalid.
    """
    default_only = [{"value": "Default", "label": "Default"}]
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify(default_only)
    try:
        uci_schema.seed_config(engine_name, config_path=config_path)
        levels = engine_profiles.strength_level_choices(
            config_path, uci_schema.projection_for_engine(engine_name, config_path)
        )
    except uci_schema.EngineProbeError:
        levels = default_only
    if not any(level["value"] == "Default" for level in levels):
        levels.insert(0, {"value": "Default", "label": "Default"})
    return jsonify(levels)


@app.route("/api/engines/<engine_name>/failure/dismiss", methods=["POST"])
@requires_auth
def api_dismiss_engine_failure(engine_name):
    """Acknowledge an engine's last failure so its card stops showing the notice.

    Dismissal silences the notice only. ``profiles_ready`` is derived from the
    engine's actual state on disk and is unaffected, because dismissing is not a
    fix -- letting it clear the badge would put the card back to claiming a
    broken engine is healthy. A later failure on the same engine reopens the
    notice.

    The name is validated against the catalog and the custom-engine store: it
    arrives from the URL, and accepting anything would let a caller grow the
    record store without bound and would hide a client sending the wrong name.
    """
    from universalchess.managers.engine_manager import ENGINES

    known = engine_name in ENGINES or any(
        custom.id == engine_name for custom in _custom_engine_store.list()
    )
    if not known:
        return jsonify({"success": False, "error": "Unknown engine"}), 404
    _engine_failure_store.dismiss(engine_name)
    return jsonify({"success": True})


@app.route("/api/engines/all", methods=["GET"])
def api_get_all_engines():
    """Get full details of all engines for management UI."""
    from universalchess.managers.engine_manager import (
        ENGINES,
        EngineManager,
        canonical_ref,
        documentation_url,
        get_current_arch,
        host_has_neon,
    )
    from universalchess.services.engine_catalog_view import build_engine_rows

    engine_manager = EngineManager()
    # Which engines there are, in what order, in which group, whether this
    # device can install them and what is wrong with them are decided by the
    # shared view so the board renders the same list from the same rules.
    # Everything added below is web-only: it costs a disk read or a lookup
    # per engine that an e-paper menu should not pay for.
    rows = build_engine_rows(
        engine_manager=engine_manager,
        # The device architecture is constant for this process and decides
        # what can be installed here. NEON is read separately because one
        # architecture token spans CPUs that have it and CPUs that do not.
        arch=get_current_arch(),
        has_neon=host_has_neon(),
        resume_store=_engine_resume_store,
        custom_store=_custom_engine_store,
        failure_payload=_failure_payload,
        custom_binary_installed=_custom_engine_binary_present,
    )
    engines_list = []

    for row in rows:
        if row.is_custom:
            engines_list.append(_custom_engine_payload(row))
            continue

        name = row.name
        engine_def = ENGINES[name]
        # Source-built engines support the ref picker; system packages and
        # bundled engines (no repo_url) do not. Reported here so the list view
        # can decide whether to fetch/show the picker without a per-engine
        # network round-trip (tags come from the dedicated /refs endpoint).
        source_installable = not engine_def.is_system_package and engine_def.repo_url is not None
        installed = row.installed
        needs_repair = row.needs_repair
        resume_point = row.resume_point
        engines_list.append(
            {
                "name": name,
                "resume_point": None if resume_point is None else asdict(resume_point),
                "display_name": row.display_name,
                "summary": row.summary,
                "description": row.description,
                # Page describing the engine, for the card's "learn more" link;
                # empty when the engine has none (the bundled novelty engines,
                # which exist only inside this project). Resolved here so the
                # frontend keeps no table of engine URLs.
                "info_url": documentation_url(engine_def) or "",
                "license_id": engine_def.license_id,
                # Where the source of the installed prebuilt is published, from the
                # notices the archive carried; empty when the engine was built here
                # or is not installed from an archive.
                "source_url": engine_manager.installed_source_url(name) or "",
                "installed": installed,
                # A net-backed engine missing its nets is installed but broken:
                # `needs_repair` drives the UI's Repair affordance and a "needs
                # repair" badge; `can_repair` is True only when an in-place repair
                # procedure exists. False for every ordinary engine.
                "needs_repair": needs_repair,
                "can_repair": engine_manager.can_repair(name),
                # How many expected companion nets are still missing. 0 for a
                # complete or non-net engine. Drives the quiet "download N missing
                # weights" top-up label for a usable-but-incomplete engine (one
                # that can_repair yet does NOT need_repair).
                "missing_net_count": len(engine_manager.missing_nets(name)),
                "is_system_package": row.is_system_package,
                # Which group the list presents this engine in, derived from its
                # rating server-side. Sent rather than worked out in the client:
                # the client used to group by hardcoded engine-name arrays, and
                # anything missing from them fell through to "specialty" -- which
                # is how the catalog's strongest engine came to be listed among
                # the novelty ones.
                "tier": row.tier,
                "can_uninstall": row.can_uninstall,
                "estimated_install_minutes": row.estimated_install_minutes,
                "has_prebuilt": engine_def.has_prebuilt,
                # Every installed engine is editable now: its option schema is
                # discovered by probing the binary, not gated by a curated list.
                # A net-backed engine that needs repair is excluded: with no nets
                # its schema has nothing to offer (only an empty Default), so the
                # Repair action is surfaced instead of a broken profile editor.
                "has_profiles": installed and not needs_repair,
                # Whether the engine actually produced a strength ladder. Read
                # from the seeded .uci on disk, never by launching anything: this
                # list renders every catalog engine at once. `installed` only
                # says a file exists and stays true forever once written, so an
                # engine that installs and then fails to start would otherwise
                # keep reporting itself healthy -- the contradiction between the
                # card's badge and the profile editor's error.
                "profiles_ready": installed
                and not needs_repair
                and uci_schema.has_seeded_profiles(
                    name,
                    config_path=_config_uci_path(name),
                ),
                # The last install/initialize failure, or None. Fixed tokens only
                # (see _failure_payload).
                "last_failure": row.last_failure,
                # Architecture support for THIS device. `supported` drives the UI's
                # install button state; `unsupported_reason` explains why when False.
                "supported": row.supported,
                "unsupported_reason": row.unsupported_reason,
                # Ref tracking (local-only, no network): whether the engine supports
                # the picker, the canonical/recommended ref, and the ref currently
                # installed (None if unknown/not installed). The selectable tag list
                # is served by GET /api/engines/<name>/refs.
                "source_installable": source_installable,
                "recommended_ref": canonical_ref(engine_def) if source_installable else None,
                "installed_ref": engine_manager.get_installed_ref(name)
                if source_installable
                else None,
                "is_custom": False,
            }
        )

    return jsonify(engines_list)


# Engine installation progress is owned by engine_install_state.STORE: a single,
# disk-persisted, structured state (stage + derived percent) so the UI reflects
# real progress on a fresh page load AND survives a process/board restart. On
# startup, an install that was running when the process stopped is reconciled to
# `interrupted` so the UI can offer a manual resume instead of polling a dead
# install.
from universalchess.services import engine_install_state

_engine_install_store = engine_install_state.STORE

# Paused installs, one record per engine, each stored inside that engine's own
# preserved build tree (see services/install_resume). Separate from the store
# above because that one describes the single install happening now and is
# overwritten whenever another begins -- which is exactly how a paused engine's
# record used to be lost when a different engine was installed.
from universalchess.managers.engine_manager import BUILD_TMP as _ENGINE_BUILD_TMP
from universalchess.services import install_resume

_engine_resume_store = install_resume.ResumePointStore(build_root=_ENGINE_BUILD_TMP)

# The EngineManager running the install in flight, so a stop request reaches the
# instance actually doing the work. A handler that built its own EngineManager
# would set a cancellation flag nothing is watching.
_active_install_manager: Cell[EngineManager | None] = Cell(None)


def _record_resume_point(state, reason: str) -> None:
    """Persist a paused install so it can be resumed or discarded later.

    Called for both ways an install can end while its tree is still worth keeping:
    the user stopped it, or the board restarted under it. The percent is taken from
    the state's frozen snapshot rather than recomputed, so it reflects where the
    install actually stopped instead of an idle clock.
    """
    if state is None:
        return
    _engine_resume_store.write(
        install_resume.ResumePoint(
            engine=state.engine,
            ref=state.ref,
            stage=state.stage.value,
            message=state.message,
            percent=engine_install_state.compute_percent(state, state.updated_at),
            stopped_at=state.updated_at,
            reason=reason,
        )
    )


# An install that was running when the process stopped was killed by a restart.
# Reconciling it to `interrupted` stops the UI polling a dead install, and
# recording a resume point for it means its half-built tree is offered back to the
# user rather than silently reclaimed by the next install attempt.
_record_resume_point(
    _engine_install_store.reconcile_interrupted(), install_resume.REASON_INTERRUPTED
)

# Centaur SD-import progress is owned by centaur_import.import_state.STORE, the
# same pattern as engine installs: the import runs on a background thread after
# the upload, writing structured stage/percent state the UI polls. On startup an
# import left `active` by a killed process is reconciled to `interrupted` so the
# banner/panel stop waiting on a dead install (there is no resume; the operator
# re-imports).
from universalchess.services.centaur_import import import_state as centaur_import_state

_centaur_import_store = centaur_import_state.STORE


def _log_interrupted_centaur_import(state):
    """Record an import a restart killed, so the Event Log explains the gap.

    Reconciliation already flips the UI out of "in progress", but it did so
    silently: the persistent log simply stopped mid-import with nothing to say
    the worker had been killed. That is the user's "it just stopped" with no
    evidence, and it is a real outcome here because the import's own apt run can
    trigger the restart that kills it. The frozen percent is recorded because it
    identifies the stage that was running when the process went away.

    Null-safe: ``reconcile_interrupted`` returns None when there was nothing to
    reconcile, which is every normal start.
    """
    if state is None:
        return
    percent = state.percent_snapshot if state.percent_snapshot is not None else 0
    log_import_event(
        f"A Centaur import was interrupted by a restart at {percent}%", level="warning"
    )


_log_interrupted_centaur_import(_centaur_import_store.reconcile_interrupted())


# Custom (operator-added) engines: a binary uploaded from the browser or fetched
# from an HTTPS URL. These are not in the hardcoded ENGINES catalog; the registry
# records them and the binary lives at ENGINES_DIR/<id> exactly like a catalog
# single-binary engine, so installed-checks and runtime path resolution treat
# them identically. The engine_manager helpers (arch detection / safe tar
# extraction) are reused. The names below are module globals so tests can point
# them at temp locations (mirroring _engine_install_store / CONFIG_DIR).
from universalchess.managers.engine_manager import get_current_arch
from universalchess.services import custom_engines as _custom_engines
from universalchess.services.custom_engine_registry import (
    CUSTOM_ENGINE_STORE as _custom_engine_store,
)
from universalchess.services.custom_engine_registry import (
    CustomEngine,
)

_ENGINES_DIR = ENGINES_DIR
# Cap for an uploaded or downloaded engine payload. Engine binaries (even with a
# bundled NNUE) are well under this; the cap bounds memory/disk for a hostile or
# accidental oversized upload/download.
_MAX_ENGINE_PAYLOAD_BYTES = 256 * 1024 * 1024


def _now_iso() -> str:
    """UTC ISO-8601 timestamp for recording when a custom engine was added."""
    return datetime.datetime.now(datetime.UTC).isoformat()


def _looks_like_gzip(path: str) -> bool:
    """Whether a file begins with the gzip magic bytes (a .tar.gz payload).

    Used to classify a downloaded payload as archive-vs-raw-binary by content
    rather than trusting the URL's extension.
    """
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"\x1f\x8b"
    except OSError:
        return False


def _save_capped(src, dst, cap: int) -> int | None:
    """Copy ``src`` to ``dst`` in chunks, returning the byte count or None if over ``cap``.

    Returning None (rather than raising) lets the caller surface a clean 413 for
    an oversized upload without writing the whole stream first.
    """
    total = 0
    while True:
        chunk = src.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            return None
        dst.write(chunk)
    return total


def _download_capped(url: str, cap: int, on_fraction=None):
    """Stream an HTTPS URL to a temp file under a size cap.

    Returns ``(temp_path, None)`` on success or ``(None, error)`` on failure /
    oversize. The URL is assumed already validated by
    ``custom_engines.validate_download_url`` (HTTPS, non-private target).
    """
    import urllib.error
    import urllib.request

    fd, tmp_path = tempfile.mkstemp(prefix="engine_dl_")
    out = os.fdopen(fd, "wb")
    try:
        # https scheme is enforced upstream by validate_download_url, so file:/
        # custom schemes cannot reach here (the S310/B310 audit concern).
        req = urllib.request.Request(url, headers={"User-Agent": "Universal-Chess"})  # noqa: S310  # nosec B310
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # https enforced by validate_download_url upstream
            try:
                total_expected = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total_expected = 0
            downloaded = 0
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > cap:
                    out.close()
                    os.unlink(tmp_path)
                    return None, "Downloaded file is too large."
                out.write(chunk)
                if on_fraction and total_expected > 0:
                    on_fraction(min(downloaded / total_expected, 1.0))
        out.close()
        return tmp_path, None
    except (urllib.error.URLError, OSError, ValueError) as e:
        out.close()
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        # The exception text can carry the URL / urllib internals; this error is
        # surfaced to the client via the install-status endpoint, so log the
        # detail server-side and return a generic message (CWE-209).
        app.logger.warning("Custom engine download failed for %s: %s", url, e)
        return None, "Download failed."


def _remove_custom_engine_files(engine_id: str) -> bool:
    """Delete a custom engine's binary at ENGINES_DIR/<id>.

    Defends against an id that would resolve outside the engines directory even
    though ids are validated at add time (defense in depth). Returns False if the
    target would escape the engines dir.
    """
    target = safe_under_base(_ENGINES_DIR, engine_id)
    if target is None:
        return False
    if os.path.exists(target):
        os.remove(target)
    return True


def _run_custom_url_install(engine_id: str, display_name: str, url: str):
    """Background worker: download a custom engine from ``url`` and install it.

    Streams the (already-validated) HTTPS URL to a temp file under a size cap,
    classifies it as raw-binary vs gzip archive by content, places exactly one
    validated, arch-matching binary at ENGINES_DIR/<id>, registers it, and
    records the structured result through the shared install-state store so the
    UI progress bar and activity banner reflect it.
    """
    from universalchess.services.engine_install_state import InstallStage

    tmp_path = None
    try:
        _engine_install_store.update(InstallStage.DOWNLOADING, f"Downloading {display_name}...")
        tmp_path, dl_err = _download_capped(
            url,
            _MAX_ENGINE_PAYLOAD_BYTES,
            lambda frac: _engine_install_store.update(
                InstallStage.DOWNLOADING, f"Downloading {display_name}...", frac
            ),
        )
        if dl_err:
            _engine_install_store.finish(success=False, error=dl_err)
            return

        _engine_install_store.update(InstallStage.INSTALLING_FILES, f"Installing {display_name}...")
        # Resolve the destination through the containment guard before it reaches
        # any filesystem operation (the id is validated, but this is the barrier
        # static analysis recognizes against path injection).
        dest_path = safe_under_base(_ENGINES_DIR, engine_id)
        if dest_path is None:
            _engine_install_store.finish(success=False, error="Invalid engine id.")
            return
        err = _custom_engines.install_binary_payload(
            source_path=tmp_path,
            is_archive=_looks_like_gzip(tmp_path),
            dest_path=dest_path,
            expected_arch=get_current_arch(),
        )
        if err:
            _engine_install_store.finish(success=False, error=err)
            return

        _custom_engine_store.add(
            CustomEngine(
                id=engine_id,
                display_name=display_name,
                source="url",
                url=url,
                created_at=_now_iso(),
            )
        )
        _seed_uci_after_install(engine_id)
        _engine_install_store.finish(success=True, error=None)
    except Exception:
        app.logger.exception("Custom URL engine install failed")
        _engine_install_store.finish(success=False, error="Installation failed")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _seed_uci_after_install(engine_name: str, display_name: str | None = None) -> None:
    """Seed ``config/engines/<name>.uci`` after an install outside EngineManager.

    Covers the custom upload / URL paths; catalog installs run the same step from
    ``EngineManager.install_engine``. Never raises: the binary is already
    installed, and first-use seeding still applies. A failure is recorded and
    event-logged by ``engine_bootstrap`` so the card can report it.
    """
    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return
    engine_bootstrap.initialize_profiles(
        engine_name,
        config_path=config_path,
        display_name=display_name,
        store=_engine_failure_store,
    )


def _tell_board_install_status(engine_name: str, status: str, message: str) -> None:
    """Tell the board process an install started or ended, for its status bar.

    The board shows a status-bar indicator while an install runs, which is the
    only sign of a backgrounded build once the user leaves the progress screen.
    Nothing in that process emits install events -- the install is here -- so the
    fact has to be sent.

    Best-effort in both directions: the board may not be running at all on a
    headless setup, and a status icon is never worth failing an install for. Sent
    only at the start and the end, because the board reads the persisted state for
    everything in between.
    """
    from universalchess.services.game_broadcast import send_board_command

    try:
        send_board_command(
            "engine_install_status",
            {
                "engine": engine_name,
                "status": status,
                "message": message,
            },
        )
    except OSError as e:
        # A stale or unwritable socket path. The board simply does not learn about
        # this install; the state file it also reads keeps it eventually right.
        app.logger.debug("Could not tell the board about %s: %s", engine_name, e)


def _run_engine_install(
    engine_name: str, ref: str | None = None, reuse_tree_at_ref: str | None = None
):
    """Background thread to install an engine, persisting structured progress.

    The stage_callback writes each update to the store so a concurrent
    GET /api/engines/status (and any fresh page load) sees the live stage and
    percent. ``ref`` is the optional git ref the user chose in the tag picker
    (None for the canonical ref); ``reuse_tree_at_ref`` is set when resuming, and
    names the ref the preserved build tree holds.

    A stop is not a failure. It ends with the tree preserved and a resume point
    recorded, so the engine's card can offer to continue; reporting it through
    ``finish(success=False)`` would show the user an install error for something
    they asked for.
    """
    from universalchess.managers.engine_manager import EngineManager

    def on_stage(stage, message, fraction, **measurements):
        # Measurements are passed straight through: naming them here meant this
        # signature had to be updated in step with every new reading the installer
        # produces, and missing one raised a TypeError that killed the install.
        _engine_install_store.update(stage, message, fraction, **measurements)

    engine_manager = EngineManager()
    _active_install_manager.set(engine_manager)
    try:
        success = engine_manager.install_engine(
            engine_name,
            stage_callback=on_stage,
            ref=ref,
            reuse_tree_at_ref=reuse_tree_at_ref,
        )
        if not success and engine_manager.was_stopped():
            _record_resume_point(_engine_install_store.stopped(), install_resume.REASON_STOPPED)
            _tell_board_install_status(engine_name, "cancelled", "Installation stopped")
            return
        error = None if success else (engine_manager.get_install_error() or "Installation failed")
        _engine_install_store.finish(success=success, error=error)
        _tell_board_install_status(
            engine_name,
            "completed" if success else "failed",
            "Installation complete" if success else error,
        )
    except Exception:
        app.logger.exception("Engine install failed")
        _engine_install_store.finish(success=False, error="Installation failed")
        _tell_board_install_status(engine_name, "failed", "Installation failed")
    finally:
        _active_install_manager.set(None)


def _start_engine_install(
    engine_name: str, ref: str | None = None, reuse_tree_at_ref: str | None = None
):
    """Initialize the persisted state and spawn the install thread.

    Caller is responsible for validating the engine name, the ref, and that no
    install is already active.

    The ref is resolved here, once, and recorded with the state. A stop or a
    restart turns that state into a resume point, and the preserved tree may only
    be reused for the ref it actually holds -- re-deriving it later would read a
    catalog pin that may have moved during a long install.

    Starting an install also retires that engine's resume point, because an engine
    that is building is not paused. Left in place it made the card show
    "Stopped at N%" beside the running progress bar until the install ended, and
    for a fresh (non-resume) install it outlived the tree it described: that build
    re-clones, so the recorded ref no longer matches what is on disk. Only this
    engine's record is touched -- every other paused install is left alone, which
    is the whole point of keeping them per engine.
    """
    from universalchess.managers.engine_manager import ENGINES, resolve_requested_ref

    engine = ENGINES[engine_name]
    _engine_resume_store.clear(engine_name)
    _engine_install_store.start(
        engine_name,
        engine.display_name,
        estimated_seconds=engine.estimated_install_minutes * 60,
        ref=resolve_requested_ref(engine, ref),
    )
    _tell_board_install_status(engine_name, "installing", f"Installing {engine.display_name}")
    thread = threading.Thread(
        target=_run_engine_install,
        args=(engine_name, ref, reuse_tree_at_ref),
        daemon=True,
    )
    thread.start()


def _run_engine_repair(engine_name: str):
    """Background thread to repair an engine in place, persisting progress.

    Mirrors :func:`_run_engine_install` but calls ``repair_engine`` (fetch the
    missing companion nets without a rebuild). It writes to the SAME install-state
    store, so the existing status poll, progress bar, and activity banner reflect
    a repair with no extra UI wiring.
    """
    from universalchess.managers.engine_manager import EngineManager

    def on_stage(stage, message, fraction, **measurements):
        # Measurements are passed straight through: naming them here meant this
        # signature had to be updated in step with every new reading the installer
        # produces, and missing one raised a TypeError that killed the install.
        _engine_install_store.update(stage, message, fraction, **measurements)

    try:
        engine_manager = EngineManager()
        success = engine_manager.repair_engine(engine_name, stage_callback=on_stage)
        error = None if success else (engine_manager.get_install_error() or "Repair failed")
        if success:
            # The nets on disk just changed. The writable config was seeded before
            # they arrived (net-less: no per-net profiles, possibly an empty
            # Default), and seed_config is one-shot, so without this the fetched
            # nets never become selectable profiles -- the "weights not listed
            # after repair" bug. Reconcile ADDS the missing sections/keys and
            # preserves user edits. A reconcile failure does not undo a successful
            # net fetch, so it is logged, not promoted to a repair failure.
            try:
                config_path = _config_uci_path(engine_name)
                if config_path is not None:
                    uci_schema.reconcile_config(engine_name, config_path=config_path)
            except uci_schema.EngineProbeError as reconcile_error:
                app.logger.warning(
                    "Repair of %s succeeded but profile reconcile failed: %s",
                    engine_name,
                    reconcile_error,
                )
        _engine_install_store.finish(success=success, error=error)
    except Exception:
        app.logger.exception("Engine repair failed")
        _engine_install_store.finish(success=False, error="Repair failed")


def _start_engine_repair(engine_name: str):
    """Initialize the persisted state and spawn the repair thread.

    Caller validates the engine name, that it is repairable, and that no install
    is already active. The estimate paces the progress creep; a weights-only
    repair is a few minutes of downloads, not a full build.
    """
    from universalchess.managers.engine_manager import ENGINES

    engine = ENGINES[engine_name]
    _engine_install_store.start(
        engine_name,
        engine.display_name,
        estimated_seconds=5 * 60,
    )
    thread = threading.Thread(target=_run_engine_repair, args=(engine_name,), daemon=True)
    thread.start()


@app.route("/api/engines/<engine_name>/refs", methods=["GET"])
def api_get_engine_refs(engine_name):
    """List the selectable git refs (tags/branches) for a source-built engine.

    Merges live GitHub tags (best-effort; degrades to locally-known refs offline)
    with the catalog pin, the working-ref history, and the installed ref, flagging
    each. Drives the tag picker; the UI omits the picker when
    ``source_installable`` is False.
    """
    from universalchess.managers.engine_manager import ENGINES, EngineManager

    if engine_name not in ENGINES:
        return jsonify({"error": f"Unknown engine: {engine_name}"}), 404
    engine_manager = EngineManager()
    return jsonify(engine_manager.get_engine_refs(engine_name))


@app.route("/api/engines/install", methods=["POST"])
@requires_auth
def api_install_engine():
    """Start installing an engine, optionally from a chosen git ref.

    Requires authentication: installing runs apt/source builds and modifies the
    system, so it is gated like the other privileged mutations (update install,
    delengine, board/system control).
    """
    data = request.get_json(silent=True) or {}
    return _install_action_response(_install_action(data.get("engine"), data.get("ref")))


@app.route("/api/engines/repair", methods=["POST"])
@requires_auth
def api_repair_engine():
    """Repair an installed-but-incomplete engine in place (e.g. Maia's nets).

    Requires authentication: repair runs a privileged helper (downloads nets into
    the managed install dir), so it is gated like install. Only an engine the
    manager reports as ``can_repair`` (installed, missing its required nets, and
    with a repair procedure) is accepted; anything else is a 400 so the client
    cannot start a meaningless repair. Runs asynchronously through the shared
    install-state store (one operation at a time), so the existing status poll
    shows progress exactly like an install.
    """
    data = request.get_json(silent=True) or {}
    engine_name = data.get("engine")

    if not engine_name:
        return jsonify({"success": False, "error": "No engine specified"}), 400

    from universalchess.managers.engine_manager import ENGINES, EngineManager

    if engine_name not in ENGINES:
        return jsonify({"success": False, "error": f"Unknown engine: {engine_name}"}), 400

    if not EngineManager().can_repair(engine_name):
        return jsonify(
            {
                "success": False,
                "error": f"{engine_name} has nothing to repair.",
            }
        ), 400

    if _engine_install_store.status_dict()["active"]:
        return jsonify(
            {
                "success": False,
                "error": f"Already installing {_engine_install_store.status_dict()['engine']}",
            }
        ), 409

    _start_engine_repair(engine_name)
    return jsonify({"success": True, "message": f"Repairing {engine_name}"})


@app.route("/api/engines/upload", methods=["POST"])
@requires_auth
def api_upload_engine():
    """Upload a custom UCI engine binary or .tar.gz. Requires authentication.

    The uploaded file becomes an executable the board will launch, so this is
    gated like install. The id is validated to a filesystem-safe token that
    cannot collide with the catalog, the upload is staged to a size-capped temp
    file, and the binary's architecture must match this device. A .tar.gz must
    resolve to exactly one matching-arch binary.
    """
    engine_id = (request.form.get("id") or "").strip()
    display_name = (request.form.get("display_name") or "").strip()

    from universalchess.managers.engine_manager import ENGINES

    existing_ids = {e.id for e in _custom_engine_store.list()}
    id_err = _custom_engines.validate_engine_id(
        engine_id, builtin_ids=set(ENGINES), existing_ids=existing_ids
    )
    if id_err:
        return jsonify({"success": False, "error": id_err}), 400
    name_err = _custom_engines.validate_display_name(display_name)
    if name_err:
        return jsonify({"success": False, "error": name_err}), 400

    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"success": False, "error": "No file uploaded"}), 400

    is_archive = uploaded.filename.endswith(".tar.gz") or uploaded.filename.endswith(".tgz")

    tmp_fd, tmp_path = tempfile.mkstemp(prefix="engine_upload_")
    try:
        with os.fdopen(tmp_fd, "wb") as tmp:
            copied = _save_capped(uploaded.stream, tmp, _MAX_ENGINE_PAYLOAD_BYTES)
        if copied is None:
            return jsonify({"success": False, "error": "Uploaded file is too large."}), 413

        # Resolve under the engines dir via the containment guard before the
        # path reaches any filesystem operation (path-injection barrier).
        dest_path = safe_under_base(_ENGINES_DIR, engine_id)
        if dest_path is None:
            return jsonify({"success": False, "error": "Invalid engine id."}), 400
        err = _custom_engines.install_binary_payload(
            source_path=tmp_path,
            is_archive=is_archive,
            dest_path=dest_path,
            expected_arch=get_current_arch(),
        )
        if err:
            return jsonify({"success": False, "error": err}), 400
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    _custom_engine_store.add(
        CustomEngine(
            id=engine_id,
            display_name=display_name,
            source="upload",
            url=None,
            created_at=_now_iso(),
        )
    )
    _seed_uci_after_install(engine_id)
    return jsonify({"success": True, "message": f"Uploaded {display_name}"})


@app.route("/api/engines/install-url", methods=["POST"])
@requires_auth
def api_install_engine_from_url():
    """Install a custom engine by downloading it from an HTTPS URL. Requires auth.

    The URL is restricted to HTTPS and may not resolve to a private/loopback/
    link-local address (SSRF guard). The download, architecture validation, and
    placement run asynchronously through the shared install-state store so the UI
    shows progress; only one install may run at a time.
    """
    data = request.get_json(silent=True) or {}
    engine_id = (data.get("id") or "").strip()
    display_name = (data.get("display_name") or "").strip()
    url = (data.get("url") or "").strip()

    from universalchess.managers.engine_manager import ENGINES

    existing_ids = {e.id for e in _custom_engine_store.list()}
    id_err = _custom_engines.validate_engine_id(
        engine_id, builtin_ids=set(ENGINES), existing_ids=existing_ids
    )
    if id_err:
        return jsonify({"success": False, "error": id_err}), 400
    name_err = _custom_engines.validate_display_name(display_name)
    if name_err:
        return jsonify({"success": False, "error": name_err}), 400
    url_err = _custom_engines.validate_download_url(url)
    if url_err:
        return jsonify({"success": False, "error": url_err}), 400

    if _engine_install_store.status_dict()["active"]:
        return jsonify(
            {
                "success": False,
                "error": f"Already installing {_engine_install_store.status_dict()['engine']}",
            }
        ), 409

    _engine_install_store.start(engine_id, display_name, estimated_seconds=120)
    thread = threading.Thread(
        target=_run_custom_url_install,
        args=(engine_id, display_name, url),
        daemon=True,
    )
    thread.start()
    return jsonify({"success": True, "message": f"Installing {display_name}"})


@app.route("/api/engines/uninstall", methods=["POST"])
@requires_auth
def api_uninstall_engine():
    """Uninstall an engine. Requires authentication (system mutation)."""
    data = request.get_json()
    engine_name = data.get("engine")

    if not engine_name:
        return jsonify({"success": False, "error": "No engine specified"}), 400

    from universalchess.managers.engine_manager import ENGINES, EngineManager

    # Custom (operator-added) engines are not in the catalog: remove the
    # binary and the registry entry directly. Checked before the catalog
    # membership test so a custom id is not rejected as "Unknown engine".
    custom = _custom_engine_store.get(engine_name)
    if custom is not None:
        _remove_custom_engine_files(engine_name)
        _custom_engine_store.remove(engine_name)
        return jsonify({"success": True})

    if engine_name not in ENGINES:
        return jsonify({"success": False, "error": f"Unknown engine: {engine_name}"}), 400

    engine_def = ENGINES[engine_name]
    if not engine_def.can_uninstall:
        return jsonify({"success": False, "error": "This engine cannot be uninstalled"}), 400

    engine_manager = EngineManager()
    success = engine_manager.uninstall_engine(engine_name)

    if success:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Uninstall failed"})


@app.route("/api/syzygy", methods=["GET"])
def api_syzygy_status():
    """Shared 3–5-piece Syzygy tablebase status for the Engines UI.

    Unauthenticated like engine-install status: the page polls it, and the
    payload has no secrets -- only presence, RAM/disk hints, and download
    progress. Mutations are the POST routes below.
    """
    from universalchess.services import syzygy

    return jsonify(syzygy.status())


@app.route("/api/syzygy", methods=["POST"])
@requires_auth
def api_syzygy_update():
    """Enable probing, start/cancel a download, or delete the shared files.

    Body is JSON with an ``action`` of ``enable``, ``disable``, ``download``,
    ``cancel``, or ``delete``. Enable is stored even when files are missing so
    a download that finishes later is used without a second toggle.
    """
    from universalchess.services import syzygy

    body = request.get_json(silent=True) or {}
    action = body.get("action")
    if action == "enable":
        syzygy.set_enabled(True)
    elif action == "disable":
        syzygy.set_enabled(False)
    elif action == "download":
        accepted, message = syzygy.start_download()
        if not accepted:
            payload = dict(syzygy.status())
            payload["success"] = False
            payload["error"] = message
            return jsonify(payload), 409
        payload = dict(syzygy.status())
        payload["success"] = True
        payload["message"] = message
        return jsonify(payload)
    elif action == "cancel":
        syzygy.cancel_download()
    elif action == "delete":
        syzygy.cancel_download()
        syzygy.delete_tables()
    else:
        return jsonify({"success": False, "error": "Unknown action."}), 400
    return jsonify({"success": True, **syzygy.status()})


@app.route("/api/engine-defaults", methods=["GET"])
def api_engine_defaults_status():
    """App-wide Hash/Threads/Syzygy probe knobs for the Engines UI.

    Unauthenticated like engine-install status: the page polls it, and the
    payload has no secrets.
    """
    from universalchess.services import engine_defaults

    return jsonify(engine_defaults.status())


@app.route("/api/engine-defaults", methods=["POST"])
@requires_auth
def api_engine_defaults_update():
    """Persist shared Hash, Threads, Move Overhead, or Syzygy probe knobs."""
    from universalchess.services import engine_defaults

    body = request.get_json(silent=True) or {}
    try:
        engine_defaults.set_values(body)
    except ValueError:
        return jsonify({"success": False, "error": "Every value must be a whole number."}), 400
    return jsonify({"success": True, **engine_defaults.status()})


@app.route("/api/engines/<engine_name>/defaults", methods=["POST"])
@requires_auth
def api_engine_shared_defaults(engine_name):
    """Per-engine Use shared defaults toggle and local overlay values.

    Body: ``{"group": "resources"|"syzygy", "use_defaults": bool, "values"?}``.
    Unchecking snapshots the current shared set into the engine's ``[DEFAULT]``
    so the local editors open on what the engine was already playing.
    """
    from universalchess.services import engine_defaults

    config_path = _config_uci_path(engine_name)
    if config_path is None:
        return jsonify({"success": False, "error": "Invalid engine"}), 400
    body = request.get_json(silent=True) or {}
    group = body.get("group")
    if group not in {
        engine_defaults.GROUP_RESOURCES,
        engine_defaults.GROUP_SYZYGY,
    }:
        return jsonify({"success": False, "error": "Unknown group."}), 400
    use_defaults = body.get("use_defaults")
    if not isinstance(use_defaults, bool):
        return jsonify({"success": False, "error": "use_defaults must be a boolean."}), 400
    engine_defaults.set_use_shared(config_path, group, use_defaults)
    values = body.get("values")
    if not use_defaults and isinstance(values, dict):
        engine_defaults.set_engine_group_values(config_path, group, values)
    advertised = []
    try:
        schema_groups = _seed_and_probe_schema(engine_name, config_path)
        advertised = [field.key for schema_group in schema_groups for field in schema_group.fields]
    except uci_schema.EngineProbeError as probe_error:
        # Toggle still saved; advertised stays empty so the response omits
        # unadvertised names instead of failing the write.
        app.logger.warning(
            "Shared defaults saved for %s but schema probe failed: %s",
            engine_name,
            probe_error,
        )
    return jsonify(
        {
            "success": True,
            "shared": engine_defaults.engine_shared_state(config_path, advertised),
        }
    )


@app.route("/api/engines/status", methods=["GET"])
def api_engine_status():
    """Get current engine installation status.

    Returns the structured state (stage, message, derived percent, active,
    interrupted, result). Percent is computed at read time so the build bar
    advances smoothly between polls without the backend ticking.
    """
    return jsonify(_engine_install_store.status_dict())


@app.route("/api/system/activity", methods=["GET"])
def api_system_activity():
    """Aggregate active background tasks for the top-of-screen web banner.

    Combines the structured engine-install state, the Centaur SD-import state, and
    the BlueZ self-heal progress record into one uniform list (see
    services/background_activity) so the banner can render any background work
    generically. ``read_progress`` and ``status_dict`` never raise, so a missing
    marker/state degrades to "idle" rather than erroring the poll. Returns
    ``{"active": bool, "activities": []}``.
    """
    from universalchess.managers.bluez_patch_status import read_progress
    from universalchess.services.background_activity import activity_snapshot

    return jsonify(
        activity_snapshot(
            _engine_install_store.status_dict(),
            read_progress(),
            _centaur_import_store.status_dict(),
        )
    )


@app.route("/api/engines/stop", methods=["POST"])
@requires_auth
def api_stop_engine_install():
    """Stop the install that is currently running, keeping its build tree.

    A source build can run for an hour on this hardware and previously had no
    exit but a reboot, which also destroyed every minute of compilation. Stopping
    kills the build's process group and leaves the tree in place with a resume
    point, so the work can be continued later.

    Cooperative, not immediate: the request is delivered to the EngineManager
    running the install, whose build loop acts on it at its next poll (well under
    a second). The install thread is what records the resume point and the
    terminal state, so this returns as soon as the request is delivered.
    """
    return _install_action_response(_stop_action())


def _paused_install(engine_name):
    """Return (resume_point, refusal) for an engine named in a request.

    Validates the name against the catalog before it reaches the filesystem and
    requires an existing resume point. That point is the authorization record: it
    exists only because an authenticated user started that install, so refusing
    without one keeps these actions from starting or deleting anything the user
    did not already ask for.
    """
    from universalchess.managers.engine_manager import ENGINES

    if not engine_name or engine_name not in ENGINES:
        return None, InstallAction.refused(f"Unknown engine: {engine_name}")
    point = _engine_resume_store.read(engine_name)
    if point is None:
        return None, InstallAction.refused("No paused install for that engine")
    return point, None


@dataclass(frozen=True)
class InstallAction:
    """Outcome of an install control action, for either of its two callers.

    Install, stop, resume and discard are reachable over HTTP from the web UI and
    over the game socket from the board. The rules they enforce -- one install at
    a time, a catalog name before any filesystem path, a resume point as the
    record that authorizes touching a tree, no discard of a tree still being
    written to -- are not ones to implement twice, so each action is a plain
    function returning this and the two entry points only differ in how they
    report it.
    """

    accepted: bool
    message: str
    status_code: int

    @classmethod
    def taken(cls, message: str) -> InstallAction:
        return cls(True, message, 200)

    @classmethod
    def refused(cls, message: str, status_code: int = 400) -> InstallAction:
        return cls(False, message, status_code)


def _install_action_response(action: InstallAction):
    """Render an action outcome as the JSON contract the web UI expects."""
    if action.accepted:
        return jsonify({"success": True, "message": action.message}), action.status_code
    return jsonify({"success": False, "error": action.message}), action.status_code


def _already_installing() -> InstallAction | None:
    """Refuse when an install is in flight, naming the engine holding the slot."""
    status = _engine_install_store.status_dict()
    if status["active"]:
        return InstallAction.refused(f"Already installing {status['engine']}", 409)
    return None


def _install_action(engine_name: str | None, ref: str | None = None) -> InstallAction:
    """Start installing a catalog engine, optionally at a chosen git ref."""
    from universalchess.managers.engine_manager import ENGINES, is_valid_ref

    if not engine_name:
        return InstallAction.refused("No engine specified")
    if engine_name not in ENGINES:
        return InstallAction.refused(f"Unknown engine: {engine_name}")
    # An empty/omitted ref means "canonical" (the prior behavior). A provided
    # ref must be syntactically valid before it reaches `git clone --branch`.
    if ref is not None and ref != "" and not is_valid_ref(ref):
        return InstallAction.refused(f"Invalid ref: {ref}")

    busy = _already_installing()
    if busy is not None:
        return busy

    _start_engine_install(engine_name, ref=ref or None)
    return InstallAction.taken(f"Installing {engine_name}")


def _stop_action() -> InstallAction:
    """Ask the running install to stop, leaving its build tree in place."""
    status = _engine_install_store.status_dict()
    manager = _active_install_manager.get()
    if not status["active"] or manager is None:
        # No install, or it finished between the status read and here. Either way
        # there is nothing to stop and no error to report.
        return InstallAction.refused("No install is running")
    manager.request_stop()
    return InstallAction.taken(f"Stopping {status['engine']}")


def _resume_action(engine_name: str | None) -> InstallAction:
    """Continue one paused install from the tree and ref it preserved."""
    busy = _already_installing()
    if busy is not None:
        return busy

    point, refusal = _paused_install(engine_name)
    if refusal is not None:
        return refusal

    _start_engine_install(engine_name, ref=point.ref, reuse_tree_at_ref=point.ref)
    return InstallAction.taken(f"Resuming {engine_name}")


def _discard_action(engine_name: str | None) -> InstallAction:
    """Throw away one paused install: its resume point and its build tree."""
    _point, refusal = _paused_install(engine_name)
    if refusal is not None:
        return refusal

    status = _engine_install_store.status_dict()
    if status["active"] and status["engine"] == engine_name:
        return InstallAction.refused(f"Stop the {engine_name} install before discarding it", 409)

    _engine_resume_store.discard(engine_name)
    return InstallAction.taken(f"Discarded {engine_name}")


# Board requests, dispatched through the same functions as the routes above. The
# board runs no installs of its own: it asks this process and reads the result
# from the persisted install state, which is what keeps one record of what is
# installing rather than one per process.
_BOARD_INSTALL_ACTIONS = {
    "install": lambda params: _install_action(params.get("engine"), params.get("ref")),
    "stop": lambda _params: _stop_action(),
    "resume": lambda params: _resume_action(params.get("engine")),
    "discard": lambda params: _discard_action(params.get("engine")),
}


def _on_engine_install_request(parsed: dict) -> None:
    """Handle an ``engine_install_request`` from the board and answer it.

    The board blocks on the reply, so every request gets one -- including a
    request naming an action this version does not know, which is what a version
    skew between the two processes looks like. Silence there would show up as an
    unexplained freeze on the board rather than a message.
    """
    action = parsed.get("action")
    handler = _BOARD_INSTALL_ACTIONS.get(action)
    if handler is None:
        result = InstallAction.refused(f"Unknown install action: {action}")
    else:
        try:
            result = handler(parsed)
        except Exception:
            app.logger.exception("Board install request %r failed", action)
            result = InstallAction.refused("Internal server error", 500)

    from universalchess.services.game_broadcast import send_board_command

    send_board_command(
        "engine_install_reply",
        {
            "request_id": parsed.get("request_id"),
            "accepted": result.accepted,
            "message": result.message,
        },
    )


@app.route("/api/engines/resume", methods=["POST"])
@requires_auth
def api_resume_engine_install():
    """Resume one paused install, named in the body as ``{"engine": name}``.

    Picks up an install that was stopped by the user or killed by a restart. The
    engine is named because several can be paused at once; the ref comes from the
    engine's own resume point, not the request, so the rebuild targets the version
    its preserved tree actually holds and that tree can be reused rather than
    re-cloned.

    True mid-build continuation is not possible -- resume re-runs the install,
    which is idempotent -- but the build system's own object cache means the
    compile picks up roughly where it left off.

    Authenticated like every other engine mutation. This endpoint was once exempt
    on the grounds that the engine came from persisted state and the caller could
    not choose what was built; naming the engine in the request removes that
    argument, so the exemption went with it.
    """
    data = request.get_json(silent=True) or {}
    return _install_action_response(_resume_action(data.get("engine")))


@app.route("/api/engines/discard", methods=["POST"])
@requires_auth
def api_discard_engine_install():
    """Throw away one paused install: its resume point and its build tree.

    The only way to reclaim a preserved tree, which can be hundreds of MB. Refused
    while that same engine is installing, because deleting the tree out from under
    a running compiler produces a confusing build failure instead of a clean stop;
    a different engine's install is no obstacle, so paused work can be tidied up
    without waiting for an unrelated build to finish.
    """
    data = request.get_json(silent=True) or {}
    return _install_action_response(_discard_action(data.get("engine")))


@app.route("/api/engines/cancel", methods=["POST"])
@requires_auth
def api_cancel_engine_install():
    """Dismiss an interrupted or finished install by clearing its persisted state.

    Does not abort an actively running build (out of scope): returns 409 if an
    install is currently running so the running thread is never orphaned.
    """
    if _engine_install_store.status_dict()["active"]:
        return jsonify({"success": False, "error": "Cannot cancel a running install"}), 409
    _engine_install_store.clear()
    return jsonify({"success": True})


# -----------------------------------------------------------------------------
# Update System API
# -----------------------------------------------------------------------------


@app.route("/api/updates/status", methods=["GET"])
def api_update_status():
    """Get current update system status.

    Returns:
        JSON with channel, versions, pending update status, etc.

    """
    from universalchess.services.update_service import get_update_service

    service = get_update_service()
    return jsonify(service.get_status_dict())


@app.route("/api/updates/check", methods=["POST"])
@requires_auth
def api_update_check():
    """Check for available updates.

    Returns:
        JSON with update availability and version info

    """
    try:
        from universalchess.services.update_service import (
            UpdateCheckError,
            get_update_service,
        )

        service = get_update_service()
        release = service.check_for_updates()

        if release:
            return jsonify(
                {
                    "update_available": True,
                    "version": release.version,
                    "tag": release.tag,
                    "name": release.name,
                    "published_at": release.published_at,
                    "is_nightly": release.is_nightly,
                    "download_size": release.download_size,
                    "body": release.body,
                }
            )
        return jsonify(
            {
                "update_available": False,
                "current_version": service.get_current_version(),
            }
        )
    except UpdateCheckError:
        # Fixed message: a GitHub/DNS failure is not "no update", and the
        # exception text must not reach the client (CWE-209).
        return jsonify(
            {
                "success": False,
                "error": "Could not check for updates.",
            }
        ), 503


@app.route("/api/updates/download", methods=["POST"])
@requires_auth
def api_update_download():
    """Download the available update.

    Returns:
        JSON with success status and download path

    """
    from universalchess.services.update_service import get_update_service

    service = get_update_service()

    deb_path = service.download_update()
    if deb_path:
        return jsonify(
            {
                "success": True,
                "path": str(deb_path),
            }
        )
    return jsonify(
        {
            "success": False,
            "error": "Download failed",
        }
    ), 500


@app.route("/api/updates/install", methods=["POST"])
@requires_auth
def api_update_install():
    """Install the pending update.

    Returns:
        JSON with success status

    """
    from universalchess.services.update_service import get_update_service

    service = get_update_service()

    if service.install_pending_update():
        # The install runs asynchronously in a transient systemd unit, so
        # success here means it was *launched*, not completed. The board
        # and web service are restarted by the package postinst when the
        # install finishes; the client should expect a brief disconnect.
        return jsonify(
            {
                "success": True,
                "message": "Update installation started. The board will restart when it completes.",
            }
        )
    return jsonify(
        {
            "success": False,
            "error": "Could not start the update installation",
        }
    ), 500


@app.route("/api/updates/channel", methods=["GET"])
def api_update_channel_get():
    """Get current update channel."""
    from universalchess.services.update_service import get_update_service

    service = get_update_service()
    return jsonify(
        {
            "channel": service.get_channel().value,
        }
    )


@app.route("/api/updates/channel", methods=["POST"])
@requires_auth
def api_update_channel_set():
    """Set update channel.

    Body:
        {"channel": "stable" | "nightly"}
    """
    from universalchess.services.update_service import UpdateChannel, get_update_service

    service = get_update_service()

    data = request.get_json(force=True)
    channel_str = data.get("channel", "stable")

    try:
        channel = UpdateChannel(channel_str)
    except ValueError:
        return jsonify({"error": f"Invalid channel: {channel_str}"}), 400

    service.set_channel(channel)
    return jsonify(
        {
            "success": True,
            "channel": channel.value,
        }
    )


@app.route("/api/system/timezones", methods=["GET"])
def api_timezones_list():
    """Full IANA zone list for the System tab's timezone selector.

    Walks the zoneinfo database (cached for the process after the first call).
    Kept off /api/menu-schema and /api/settings so opening any other settings
    tab does not pay for a list only this selector displays.
    """
    from universalchess.services.timezone_service import list_timezones

    return jsonify(
        {
            "timezones": [{"value": tz, "label": tz} for tz in list_timezones()],
        }
    )


@app.route("/api/system/timezone", methods=["GET"])
def api_timezone_get():
    """Return the device's configured timezone (IANA name, defaults to UTC)."""
    from universalchess.services.timezone_service import get_timezone

    return jsonify({"timezone": get_timezone()})


@app.route("/api/system/timezone", methods=["POST"])
@requires_auth
def api_timezone_set():
    """Set the device's OS timezone.

    Body: {"timezone": "Area/Location"}

    Persists the IANA zone and applies it to the OS clock via the pinned
    uc-set-timezone helper. An unknown zone is a 400. If the OS apply step fails
    (e.g. missing sudo grant), the choice is still saved and the response marks
    ``applied: false`` so the UI can reflect the selection and surface that it is
    not yet active. The main process is notified so its clock display refreshes.
    """
    from universalchess.services.timezone_service import set_timezone

    data = request.get_json(force=True)
    tz = (data or {}).get("timezone", "")
    try:
        applied = set_timezone(tz)
    except ValueError:
        return jsonify({"error": f"Invalid timezone: {tz}"}), 400
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    notify_main_process_settings_changed()
    return jsonify({"success": True, "timezone": tz, "applied": applied})


@app.route("/api/system/time", methods=["GET"])
def api_system_time_get():
    """Return the device clock reading, its timezone, and its network sync state.

    ``ntp_enabled`` (is the sync client switched on) and ``ntp_synchronised``
    (has it actually reached a server) are reported separately: a board with no
    route to the internet answers yes/no, and conflating them would tell its
    owner the clock is fine. Either is null when the state could not be
    determined, which the UI shows as unknown rather than guessing.
    """
    from universalchess.services.system_time_service import get_status
    from universalchess.services.timezone_service import get_timezone

    status = get_status()
    return jsonify(
        {
            "epoch_seconds": status.epoch_seconds,
            "timezone": get_timezone(),
            "ntp_enabled": status.ntp_enabled,
            "ntp_synchronised": status.ntp_synchronised,
        }
    )


@app.route("/api/system/ntp", methods=["POST"])
@requires_auth
def api_system_ntp_set():
    """Turn network time sync on or off.

    Body: {"enabled": true | false}

    Only a JSON boolean is accepted -- "false" and 0 are plausible client bugs
    that truthiness would read as the opposite of what was sent. If the
    privileged apply fails (e.g. missing sudo grant) the response marks
    ``applied: false`` rather than erroring, mirroring the timezone contract.
    The main process is notified so the board's own toggle re-reads.
    """
    from universalchess.services.system_time_service import set_ntp_enabled

    data = request.get_json(force=True, silent=True) or {}
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        return jsonify({"error": "enabled must be true or false"}), 400
    applied = set_ntp_enabled(enabled)
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    notify_main_process_settings_changed()
    return jsonify({"success": True, "ntp_enabled": enabled, "applied": applied})


@app.route("/api/system/usb-gadget", methods=["GET"])
def api_system_usb_gadget_get():
    """Return USB Ethernet gadget desired/live/prepared/expected-state.

    Unauthenticated like the other device status reads. ``desired`` is the
    Connectivity USB Gadget select value; ``live`` is what the OS is doing;
    ``in_expected_state`` is whether they match; ``prepared`` means boot still
    loads the gadget stack (as after enable_usb_gadget.py); ``reboot_required``
    means boot persistence still needs a reboot to finish; ``attachment`` is
    the USB device-controller host-link state (attached / not_attached / none).

    ``live`` only ever names a concrete mode, so ``auto_switching`` -- whether the
    vendor auto-switcher unit is enabled, or null when that cannot be read -- is
    what tells Auto apart from a board pinned to the mode it happens to hold.
    """
    from universalchess.services.usb_gadget_service import get_status

    status = get_status()
    return jsonify(
        {
            "desired": status.desired,
            "live": status.live,
            "prepared": status.prepared,
            "in_expected_state": status.in_expected_state,
            "reboot_required": status.reboot_required,
            "attachment": status.attachment,
            "ipv4": status.ipv4,
            "dhcp_lease_count": status.dhcp_lease_count,
            "auto_switching": status.auto_switching,
        }
    )


# Vendor ``rpi-usb-gadget on`` leaves Shared autoconnecting; after a reboot the
# live mode can disagree with the stored preference until something re-applies
# it. Reconcile once at web import (same pattern as interrupted engine installs)
# so Client stays Client without another UI click. The service handles a missing
# helper or sudo grant itself, so anything it raises is a defect; it is logged
# and the API is still served.
if run_start_up_step(
    reconcile_desired_mode,
    failure_message="USB gadget mode not reconciled",
    logger=app.logger,
):
    app.logger.info("USB gadget: reconciled desired mode to live state")


@app.route("/api/system/usb-gadget", methods=["POST"])
@requires_auth
def api_system_usb_gadget_set():
    """Set USB Ethernet gadget mode to off, auto, client, or shared.

    Body: {"mode": "off" | "auto" | "client" | "shared"}

    Privileged apply goes through uc-usb-gadget-admin. A failed apply returns
    ``applied: false`` rather than 500 (missing sudo grant / missing
    rpi-usb-gadget), matching the NTP contract. Changing mode while connected
    over USB can drop the session.
    """
    from universalchess.services.usb_gadget_service import MODES, set_mode

    data = request.get_json(force=True, silent=True) or {}
    mode = data.get("mode")
    if not isinstance(mode, str) or mode.strip().lower() not in MODES:
        return jsonify({"error": "mode must be off, auto, client, or shared"}), 400
    applied = set_mode(mode.strip().lower())
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    notify_main_process_settings_changed()
    return jsonify({"success": True, "mode": mode.strip().lower(), "applied": applied})


@app.route("/api/system/time", methods=["POST"])
@requires_auth
def api_system_time_set():
    """Step the device clock to a caller-supplied epoch.

    Body: {"epoch_seconds": <number>}

    This exists because the board is an RTC-less Pi: reached only over a USB
    gadget link it has no time source, so the browser's own clock is the only
    one available. ``timedatectl`` refuses to step a clock that NTP is
    synchronising, so that case is a 409 -- distinct from a 400 for a malformed
    or out-of-range epoch -- letting the UI say which of the two happened.
    """
    from universalchess.services.system_time_service import (
        NetworkTimeSyncEnabledError,
        get_status,
        set_clock,
    )

    data = request.get_json(force=True, silent=True) or {}
    epoch_seconds = data.get("epoch_seconds")
    # bool is a subclass of int, so it has to be excluded explicitly or True
    # would be accepted and step the clock to 1970.
    if isinstance(epoch_seconds, bool) or not isinstance(epoch_seconds, (int, float)):
        return jsonify({"error": "epoch_seconds must be a number"}), 400
    try:
        # Deliberately uncached: the service memoises the sync flags for a
        # few seconds to keep the unauthenticated settings read cheap, but
        # this flag decides whether stepping the clock is permissible and
        # sync may have been switched on inside that window.
        applied = set_clock(epoch_seconds, ntp_enabled=get_status(use_cache=False).ntp_enabled)
    except NetworkTimeSyncEnabledError:
        return jsonify({"error": "Network time sync must be turned off first."}), 409
    except ValueError:
        return jsonify({"error": "epoch_seconds is outside the supported range"}), 400
    return jsonify({"success": True, "applied": applied})


@app.route("/api/system/language", methods=["GET"])
def api_language_get():
    """Return the device's current UI language (locale code, defaults to en)."""
    from universalchess.services.language_service import get_language

    return jsonify({"language": get_language()})


@app.route("/api/system/language", methods=["POST"])
@requires_auth
def api_language_set():
    """Set the device UI language.

    Body: {"language": "en" | "es" | "fr" | ...} (any code in language_service.SUPPORTED)

    Persists the locale in [system] ui_language. An unsupported code is a 400.
    Unlike timezone there is no OS apply step -- the locale only selects
    translations -- but the main process is still notified so the e-paper menu
    re-renders in the new language, and the SSE ``settings_changed`` fan-out
    (via the notify path) lets the web app switch its own locale.
    """
    from universalchess.services.language_service import set_language

    data = request.get_json(force=True)
    code = (data or {}).get("language", "")
    try:
        set_language(code)
    except ValueError:
        return jsonify({"error": f"Invalid language: {code}"}), 400
    from universalchess.services.game_broadcast import notify_main_process_settings_changed

    notify_main_process_settings_changed()
    return jsonify({"success": True, "language": code})


@app.route("/api/updates/auto", methods=["GET"])
def api_update_auto_get():
    """Get auto-update setting."""
    from universalchess.services.update_service import get_update_service

    service = get_update_service()
    return jsonify(
        {
            "auto_update": service.is_auto_update_enabled(),
        }
    )


@app.route("/api/updates/auto", methods=["POST"])
@requires_auth
def api_update_auto_set():
    """Set auto-update setting.

    Body:
        {"enabled": true | false}
    """
    from universalchess.services.update_service import get_update_service

    service = get_update_service()

    data = request.get_json(force=True)
    enabled = data.get("enabled", False)

    service.set_auto_update(bool(enabled))
    return jsonify(
        {
            "success": True,
            "auto_update": service.is_auto_update_enabled(),
        }
    )


# -----------------------------------------------------------------------------
# Raspberry Pi OS package upgrades (apt), distinct from Universal Chess OTA
# -----------------------------------------------------------------------------


@app.route("/api/system/os-upgrade", methods=["GET"])
def api_os_upgrade_status():
    """Status of the OS package check/upgrade (unauthenticated, polled)."""
    from universalchess.services.os_upgrade_service import get_status

    return jsonify(get_status())


@app.route("/api/system/os-upgrade/check", methods=["POST"])
@requires_auth
def api_os_upgrade_check():
    """Refresh apt indexes and count upgradable OS packages."""
    try:
        from universalchess.services.os_upgrade_service import (
            OsUpgradeBusyError,
            start_check,
        )

        start_check()
        return jsonify({"success": True})
    except OsUpgradeBusyError:
        return jsonify(
            {
                "success": False,
                "error": "An operating system update is already running.",
            }
        ), 409


@app.route("/api/system/os-upgrade/apply", methods=["POST"])
@requires_auth
def api_os_upgrade_apply():
    """Start ``apt-get upgrade`` in the transient OS-upgrade unit."""
    try:
        from universalchess.services.os_upgrade_service import (
            OsUpgradeBlockedError,
            OsUpgradeBusyError,
            start_apply,
        )

        start_apply()
        return jsonify({"success": True})
    except OsUpgradeBusyError:
        return jsonify(
            {
                "success": False,
                "error": "An operating system update is already running.",
            }
        ), 409
    except OsUpgradeBlockedError:
        return jsonify(
            {
                "success": False,
                "error": "A Universal Chess update is installing. Try again after it finishes.",
            }
        ), 409


# -----------------------------------------------------------------------------
# TLS trust-anchor (leaf) certificate endpoints + legacy CA cleanup
# -----------------------------------------------------------------------------


def _tls_manager():
    from universalchess.tls import CertManager

    return CertManager(pathlib.Path(CONFIG_DIR))


def _legacy_status(manager):
    """Return ``(state, probe_url, ready_url)`` for the name this request used.

    ``probe_url`` is None when no live probe covers the request's Host, and
    ``ready_url`` is None when the leaf does not cover it; a check against an
    uncovered name always fails, which would read as "not trusted".

    ``ready_url`` is reported in every state, not only during the bridge:
    after the switch, a page loaded over 443 does not prove the browser trusts
    the leaf (the user may have clicked through the warning), and the banner
    needs that answer to tell an install or migrate case from a finished one.
    The install page gates its own readiness check on ``bridge_active``.
    """
    from universalchess.tls import DEFAULT_PROBE_PORT, probe_url_for, ready_url_for

    state = manager.state()
    probe_url = None
    if state.removed_legacy_ca is not None and state.legacy_probe_not_after is not None:
        probe_url = probe_url_for(
            request.host,
            manager.legacy_probe_names(),
            port=DEFAULT_PROBE_PORT,
        )
    ready_url = ready_url_for(request.host, manager.leaf_names())
    return state, probe_url, ready_url


def _legacy_page_context():
    """Template context for the legacy-CA warning banner on install/cleanup pages."""
    from universalchess.tls import is_probe_listening

    state, probe_url, ready_url = _legacy_status(_tls_manager())
    removed = state.removed_legacy_ca
    return {
        "legacy_removed": removed is not None,
        "legacy_common_name": removed.common_name if removed else None,
        "legacy_sha256_display": removed.sha256_display if removed else None,
        "legacy_sha1_display": removed.sha1.upper() if removed and removed.sha1 else None,
        "legacy_probe_url": probe_url or "",
        "legacy_status_url": "/api/tls/legacy",
        "legacy_probe_listening": is_probe_listening(),
        "bridge_active": state.bridge_active,
        "ready_url": ready_url or "",
        "trust_anchor_sha256_display": state.trust_anchor_sha256_display,
    }


def _board_language() -> str:
    """The board's UI language, read per request so a change applies at once."""
    from universalchess.services.language_service import get_language

    return get_language()


def _certificate_install_page() -> str:
    """Render the device-certificate installation page in the board's language.

    Served at the board's root over plain HTTP (see :func:`index`) so clients
    can bootstrap trust before HTTPS is available. nginx serves it, the removal
    page, the certificate download, and the legacy status API on the HTTP
    listener, and redirects every other HTTP path to HTTPS.
    """
    from universalchess.web.page_text import page_translator

    language = _board_language()
    return render_template(
        "ca_install.html",
        lang=language,
        t=page_translator(language),
        certificate_names=", ".join(_tls_manager().leaf_names_in_display_order()),
        **_legacy_page_context(),
    )


@app.route("/cert-cleanup")
def cert_cleanup_page():
    """Per-OS instructions to remove the certificate earlier releases installed.

    nginx serves the page on both ports. Over HTTPS the browser already
    trusts the certificate the board serves, so the page leaves out the step
    to install it; over HTTP, or with no forwarded scheme, it keeps the step.
    The page and its steps are in the board's language.
    """
    from functools import partial

    from universalchess.i18n import translate
    from universalchess.tls import build_cleanup_guides
    from universalchess.web.page_text import page_translator

    language = _board_language()
    manager = _tls_manager()
    state = manager.state()
    guides = build_cleanup_guides(state.removed_legacy_ca, partial(translate, language))
    return render_template(
        "cert_cleanup.html",
        lang=language,
        t=page_translator(language),
        guides=guides,
        served_over_https=request.headers.get("X-Forwarded-Proto") == "https",
        leaf_common_name=state.leaf_common_name,
        **_legacy_page_context(),
    )


@app.route("/ca.pem")
def ca_download():
    """Serve the device leaf certificate clients pin (path kept for bookmarks).

    Query parameters:
        format=mobileconfig  Apple .mobileconfig profile (iOS/iPadOS)
        format=der           DER-encoded .crt (Android, Windows)
        qr=1                 SVG QR code pointing to the PEM download URL
        (default)            PEM format

    Served over HTTP (unauthenticated) so clients can install the leaf before
    they have access to the HTTPS app.
    """
    from universalchess.tls import generate_mobileconfig, get_trust_anchor_path

    cert_path = get_trust_anchor_path(pathlib.Path(CONFIG_DIR))

    if not cert_path.exists():
        abort(404, description="TLS certificate not found. TLS may not be configured.")

    fmt = request.args.get("format", "")
    qr = request.args.get("qr", "")

    if qr == "1":
        try:
            import segno

            download_url = f"http://{request.host}/ca.pem"  # nosemgrep: python.flask.security.injection.tainted-url-host.tainted-url-host  # QR encodes this board's own Host so phones fetch /ca.pem from the same device
            qr_code = segno.make(download_url)
            buffer = io.BytesIO()
            qr_code.save(buffer, kind="svg", scale=5, dark="#000000", light="#ffffff")
            buffer.seek(0)
            return Response(buffer.getvalue(), mimetype="image/svg+xml")
        except ImportError:
            abort(500, description="QR code generation requires the segno package.")

    if fmt == "mobileconfig":
        profile_data = generate_mobileconfig(cert_path)
        return Response(
            profile_data,
            mimetype="application/x-apple-aspen-config",
            headers={"Content-Disposition": ("attachment; filename=UniversalChess.mobileconfig")},
        )

    if fmt == "der":
        from cryptography.hazmat.primitives.serialization import Encoding
        from cryptography.x509 import load_pem_x509_certificate

        cert = load_pem_x509_certificate(cert_path.read_bytes())
        cert_der = cert.public_bytes(Encoding.DER)
        return Response(
            cert_der,
            mimetype="application/x-x509-ca-cert",
            headers={"Content-Disposition": "attachment; filename=UniversalChess.crt"},
        )

    return Response(
        cert_path.read_bytes(),
        mimetype="application/x-pem-file",
        headers={"Content-Disposition": "attachment; filename=UniversalChess.pem"},
    )


@app.route("/api/tls/legacy", methods=["GET"])
def api_tls_legacy_state():
    """Legacy CA removal status and probe listener flag for the warning banner.

    Open over HTTP/HTTPS: the install page must read it before trust exists, and
    the probe fetch itself proves whether the old root is still trusted.

    If the probe certificate is on disk but the listener is not up (e.g. TLS
    oneshot finished after this process started), start it here so the banner
    can actually test trust; without a listener the probe proves nothing, and a
    browser that still trusts the old root is never told to remove it.
    """
    from universalchess.tls import is_probe_listening

    manager = _tls_manager()
    if not is_probe_listening() and manager.legacy_probe_paths() is not None:
        try:
            start_legacy_probe_server(manager)
        except OSError as exc:
            # PermissionError (unreadable root-owned probe key) is an OSError.
            app.logger.warning("Legacy CA probe listener failed to start: %s", exc)

    state, probe_url, ready_url = _legacy_status(manager)
    removed = state.removed_legacy_ca
    return jsonify(
        {
            "removed": removed is not None,
            "common_name": removed.common_name if removed else None,
            "sha256": removed.sha256 if removed else None,
            "sha256_display": removed.sha256_display if removed else None,
            "sha1": removed.sha1 if removed else None,
            "probe_url": probe_url,
            "probe_listening": is_probe_listening(),
            "bridge_active": state.bridge_active,
            "bridge_resumable": state.bridge_resumable,
            "ready_url": ready_url,
            "cleanup_path": "/cert-cleanup",
        }
    )


_SERVED_CHECK_HOST = "127.0.0.1"
_SERVED_CHECK_PORT = 443
_SERVED_CHECK_TIMEOUT_SECONDS = 3


def _certificate_der(path):
    """DER bytes of the PEM certificate at ``path``, or None when it is absent."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    if not path.exists():
        return None
    return x509.load_pem_x509_certificate(path.read_bytes()).public_bytes(Encoding.DER)


@app.route("/api/tls/served", methods=["GET"])
def api_tls_served():
    """Which certificate nginx on 443 presents to a new connection right now.

    The page reloads after a switch only once this names the target. The
    record changes about half a second before nginx finishes reloading, so a
    reload on the record could still get the certificate being left. A failed
    connection, or a certificate the board does not hold, is ``unknown``.
    """
    from universalchess.tls import served as tls_served

    manager = _tls_manager()
    probe_paths = manager.legacy_probe_paths()
    try:
        presented = tls_served.fetch_presented_der(
            _SERVED_CHECK_HOST, _SERVED_CHECK_PORT, timeout_seconds=_SERVED_CHECK_TIMEOUT_SECONDS
        )
    except OSError as exc:
        app.logger.info("Served-certificate check could not reach 443: %s", exc)
        presented = None
    serving = tls_served.classify_presented(
        presented,
        leaf_der=_certificate_der(manager.trust_anchor_path()),
        probe_der=_certificate_der(probe_paths[0]) if probe_paths else None,
    )
    return jsonify({"serving": serving.value})


def _queue_tls_change(change):
    """Queue ``change`` for the root TLS oneshot and answer 202.

    The web process cannot write the root-owned TLS state, so the change is
    applied by ``universal-chess-tls.service`` once the path unit sees the
    request; clients poll ``/api/tls/legacy`` for the result.
    """
    if _tls_manager().state().removed_legacy_ca is None:
        return jsonify({"success": False, "error": "No legacy CA was removed on this board."}), 404
    request_tls_change(pathlib.Path(CONFIG_DIR), change)
    return jsonify({"success": True}), 202


@app.route("/api/tls/legacy/switch", methods=["POST"])
@requires_auth
def api_tls_legacy_switch():
    """End the bridge: serve the new leaf on 443 to every visitor.

    Authenticated because it changes the certificate every browser gets; a
    browser that trusts only the old root stops connecting.
    """
    return _queue_tls_change(TlsChange.END_BRIDGE)


@app.route("/api/tls/legacy/switch-back", methods=["POST"])
@requires_auth
def api_tls_legacy_switch_back():
    """Resume the bridge: serve the old-root-signed certificate on 443 again.

    For a switch made before every device was ready. Has no effect once the
    probe has expired or a rename left its names behind.
    """
    return _queue_tls_change(TlsChange.RESUME_BRIDGE)


_RESOLV_CONF_PATH = pathlib.Path("/etc/resolv.conf")
# The oneshot generates a key on a reissue; on a Pi Zero 2 W the whole run,
# Python start-up included, takes a few seconds.
_TLS_CHANGE_TIMEOUT_SECONDS = 30
_TLS_CHANGE_POLL_SECONDS = 0.25


def _read_resolv_conf() -> str:
    """Return the resolver configuration, or an empty string on a board without one."""
    try:
        return _RESOLV_CONF_PATH.read_text()
    except FileNotFoundError:
        return ""


@app.route("/api/tls/certificate", methods=["GET"])
def api_tls_certificate() -> Response:
    """Report the leaf's names, fingerprint, expiry and router DNS suffix for the Settings card.

    Open, like ``/ca.pem``: the names, fingerprint and expiry are in the
    certificate any visitor can download, and the suggestion is the search
    domain the router hands every DHCP client.
    """
    manager = _tls_manager()
    state = manager.state()
    return jsonify(
        {
            "hostname": state.hostname,
            "names": manager.leaf_names_in_display_order(),
            "sha256_display": state.trust_anchor_sha256_display,
            "not_after": state.not_after.isoformat() if state.not_after else None,
            "router_suffix": manager.router_suffix(),
            "suggested_router_suffix": suggested_router_suffix(_read_resolv_conf(), state.hostname),
            "bridge_active": state.bridge_active,
        }
    )


def _refuse_during_bridge() -> tuple[Response, int]:
    """409 for a change that would replace the leaf while the bridge is active."""
    return jsonify(
        {"success": False, "error": "Switch to the new certificate before changing it."}
    ), 409


def _refuse_router_suffix() -> tuple[Response, int]:
    """400 for a suffix the rules refuse; the page shows its own translated message."""
    return jsonify(
        {
            "success": False,
            "error": "Expected a DNS suffix such as lan or fritz.box, outside .local "
            "and not an IP address.",
        }
    ), 400


def _replace_leaf(
    manager: CertManager, queue: Callable[[], None]
) -> Response | tuple[Response, int]:
    """Queue a change that replaces the leaf, and answer once the new leaf is on disk.

    The page sends the browser to the install page as soon as this answers,
    and that page offers the certificate on disk; answering when the request
    is queued would hand out the old one. A certificate that does not parse
    (the oneshot is still writing it) does not count as replaced. 504 when the
    oneshot has not replaced it within ``_TLS_CHANGE_TIMEOUT_SECONDS``.
    """
    before = manager.trust_anchor_der()
    queue()
    deadline = time.monotonic() + _TLS_CHANGE_TIMEOUT_SECONDS
    while True:
        current = manager.trust_anchor_der()
        if current is not None and current != before:
            return jsonify({"success": True, "replaced": True})
        if time.monotonic() >= deadline:
            return jsonify(
                {"success": False, "error": "The board has not issued the new certificate yet."}
            ), 504
        time.sleep(_TLS_CHANGE_POLL_SECONDS)


@app.route("/api/tls/router-suffix", methods=["POST"])
@requires_auth
def api_tls_router_suffix() -> Response | tuple[Response, int]:
    """Set or clear the router DNS suffix the leaf adds (``<hostname>.<suffix>``).

    Authenticated because the new leaf makes every device install the
    certificate again. Saving the suffix already set answers ``replaced``
    false without a request: the leaf would not change, so the wait could
    only time out, and the page must not send the browser to reinstall.
    """
    manager = _tls_manager()
    state = manager.state()
    if state.bridge_active:
        return _refuse_during_bridge()
    body = request.get_json(silent=True)
    raw = body.get("router_suffix") if isinstance(body, dict) else None
    if not isinstance(raw, str):
        return _refuse_router_suffix()
    try:
        suffix = parse_router_suffix(raw, state.hostname)
    except InvalidRouterSuffixError:
        return _refuse_router_suffix()
    if suffix == manager.router_suffix():
        return jsonify({"success": True, "replaced": False})
    return _replace_leaf(manager, lambda: request_router_suffix(pathlib.Path(CONFIG_DIR), suffix))


@app.route("/api/tls/reissue", methods=["POST"])
@requires_auth
def api_tls_reissue() -> Response | tuple[Response, int]:
    """Replace the board's key and leaf, for a key that may have been copied.

    Authenticated because every device must install the new certificate.
    """
    manager = _tls_manager()
    if manager.state().bridge_active:
        return _refuse_during_bridge()
    return _replace_leaf(
        manager, lambda: request_tls_change(pathlib.Path(CONFIG_DIR), TlsChange.REISSUE)
    )


# Start the legacy-CA probe listener when a probe certificate is on disk. Failures
# must not block the app, but an unreadable probe key or a port in use (OSError,
# including ssl.SSLError) is a real misconfiguration -- the "remove the old
# certificate" warning can never show -- so it is a warning; anything else is a
# defect, logged with its traceback.
run_start_up_step(
    lambda: start_legacy_probe_server(_tls_manager()),
    failure_message="Legacy CA probe listener not started",
    logger=app.logger,
    expected=(OSError,),
)


# -----------------------------------------------------------------------------
# Password change endpoint
# -----------------------------------------------------------------------------

# This is the Linux account password: it grants SSH access and, via the
# /etc/sudoers.d/universal-chess-* drop-ins, passwordless sudo to the root helper
# scripts. It is only ever set through the web UI (the board's on-screen keyboard
# is used for WiFi passwords and account tokens, never this), so a longer minimum
# costs no board-side typing convenience.
_MIN_PASSWORD_LENGTH = 6
# Characters that act as record/field separators in chpasswd(8) stdin. Any of
# these in the username or password could inject an additional "user:password"
# record, so they are rejected before the value is passed to chpasswd.
_CHPASSWD_FORBIDDEN_CHARS = ("\n", "\r", "\0")


@app.route("/api/system/change-password", methods=["POST"])
@requires_auth
def api_change_password():
    """Change the authenticated user's system password.

    Requires HTTPS (checked via X-Forwarded-Proto from nginx) to prevent
    credentials from being sent in cleartext. Accepts JSON body:

        {"current_password": "...", "new_password": "..."}

    ``current_password`` must sign in to the session's account. Uses
    chpasswd(8) to update the Linux user password, then ends the account's
    other login sessions.
    """
    forwarded_proto = request.headers.get("X-Forwarded-Proto", "http")
    if forwarded_proto != "https":
        return jsonify({"error": "Password change requires HTTPS"}), 403

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON body"}), 400

    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")

    # A list passes the length and character checks below and would be written
    # to chpasswd as its repr, a password the user never typed.
    if not isinstance(current_password, str) or not isinstance(new_password, str):
        return jsonify({"error": "Passwords must be strings"}), 400
    if not current_password:
        return jsonify({"error": "Current password is required"}), 400
    if not new_password:
        return jsonify({"error": "New password is required"}), 400
    if len(new_password) < _MIN_PASSWORD_LENGTH:
        return jsonify(
            {"error": f"New password must be at least {_MIN_PASSWORD_LENGTH} characters"}
        ), 400
    # chpasswd(8) reads newline-delimited "user:password" records from stdin and
    # offers no escaping. A newline/CR/NUL in the password would append a second
    # record, letting an authenticated caller set another account's password
    # (e.g. root) - privilege escalation. Reject these outright.
    if any(c in new_password for c in _CHPASSWD_FORBIDDEN_CHARS):
        return jsonify({"error": "New password contains invalid characters"}), 400

    # requires_auth has signed this session in, so the account whose password
    # changes is the one that logged in.
    username = signed_in_username()
    # The username is interpolated into the same chpasswd record, so a newline in
    # it is the same record-injection vector as the password above.
    if username is None or any(c in username for c in _CHPASSWD_FORBIDDEN_CHARS):
        return jsonify({"error": "Invalid credentials"}), 401
    # The session holds no password, so the typed one is checked against the
    # account. Without this a signed-in browser alone could set a new password.
    # 400, not 403: the Settings page shows a 403 as "HTTPS required".
    if not _account_accepts(username, current_password):
        return jsonify({"error": "Current password is incorrect"}), 400

    proc = subprocess.run(  # nosec B603 B607 - argv list (no shell); 'sudo'/'chpasswd' are standard system binaries
        ["sudo", "-n", "chpasswd"],  # noqa: S607 - argv list (no shell); 'sudo'/'chpasswd' are standard system binaries
        input=f"{username}:{new_password}",
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    if proc.returncode != 0:
        app.logger.error("chpasswd failed for user %s: %s", username, proc.stderr.strip())
        return jsonify({"error": "Failed to change password"}), 500

    _verified_credentials.forget(username)
    # Whoever held a session opened with the old password loses it; the browser
    # that made the change stays signed in.
    _login_sessions.close_other_sessions(username, keep_token=_session_token())
    return jsonify({"success": True})


# -----------------------------------------------------------------------------
# Server-Sent Events for real-time game state updates
# -----------------------------------------------------------------------------

import queue

# Thread-safe queue for SSE clients - each client gets its own queue
_sse_clients: list[queue.Queue] = []
_sse_clients_lock = threading.Lock()


def broadcast_sse_event(event_type: str, data: dict | None = None) -> None:
    """Broadcast a custom SSE event to all connected clients.

    Args:
        event_type: Type of event (e.g., 'settings_changed').
        data: Optional data payload (JSON-serializable).

    """
    message = json.dumps({"type": event_type, **(data or {})})
    with _sse_clients_lock:
        for client_queue in _sse_clients:
            try:
                client_queue.put_nowait(message)
            except queue.Full:  # noqa: S110 - best-effort; failure here is non-fatal and intentionally ignored
                pass


def _on_game_state_update(state: GameState) -> None:
    """Callback invoked when game state is received from main app.

    Broadcasts the state to all connected SSE clients.
    """
    message = state.to_json()
    with _sse_clients_lock:
        for client_queue in _sse_clients:
            try:
                # Non-blocking put - drop if client is slow
                client_queue.put_nowait(message)
            except queue.Full:  # noqa: S110 - best-effort; failure here is non-fatal and intentionally ignored
                pass  # Client is too slow, skip this update


def _on_raw_message(parsed: dict) -> None:
    """Callback for raw messages from main app (including generic events).

    Forwards non-game-state events to SSE clients.
    Game state events are handled by _on_game_state_update.
    """
    event_type = parsed.get("type")
    if event_type == "engine_install_request":
        # A request for this process to act, not news for the browsers.
        _on_engine_install_request(parsed)
        return
    if event_type and event_type != "game_state":
        # Forward generic events (like settings_changed) to SSE clients
        message = json.dumps(parsed)
        with _sse_clients_lock:
            for client_queue in _sse_clients:
                try:
                    client_queue.put_nowait(message)
                except queue.Full:  # noqa: S110 - best-effort; failure here is non-fatal and intentionally ignored
                    pass


def _init_game_subscriber():
    """Initialize the game state subscriber (called once on app startup).

    Socket setup runs on the subscriber's thread, which logs a failure there and
    stops, so the web app still serves pages without live updates.
    """
    subscriber = get_subscriber()
    subscriber.add_callback(_on_game_state_update)
    subscriber.add_raw_callback(_on_raw_message)
    subscriber.start()


# Start subscriber when module loads (Flask is already running)
_init_game_subscriber()


def _publish_live_status(snapshot: dict) -> None:
    """Put one live_status snapshot on every connected /events client."""
    broadcast_sse_event(
        "live_status", {key: value for key, value in snapshot.items() if key != "type"}
    )


def _configure_live_status() -> None:
    from universalchess.web.live_status import configure_live_status_pump, sample_live_status

    configure_live_status_pump(sample_live_status, _publish_live_status)


_configure_live_status()


@app.route("/events")
def sse_events():
    """Server-Sent Events endpoint for real-time game and status updates.

    Clients connect here for push updates. On connect the handshake seeds the
    cached game state, battery status, and clock status (or asks the board to
    re-broadcast when a cache is empty), so a Safari PWA that reconnects after a
    board reboot does not wait for the next change to fill the navbar indicators.

    Usage (JavaScript):
        const eventSource = new EventSource('/events');
        eventSource.onmessage = (event) => {
            const state = JSON.parse(event.data);
            console.log('New position:', state.fen);
            console.log('PGN:', state.pgn);
        };
    """

    def generate():
        # Create a queue for this client
        client_queue = queue.Queue(maxsize=10)

        with _sse_clients_lock:
            _sse_clients.append(client_queue)

        live_pump = None
        live_attached = False
        try:
            # Send immediate comment to trigger browser onopen event.
            # Without this, onopen only fires after the first real data arrives,
            # causing the connection status to remain "Reconnecting..." for up to 30s.
            yield ": connected\n\n"

            # Send initial state if available
            subscriber = get_subscriber()
            last_state = subscriber.get_last_state()
            if last_state:
                yield f"data: {last_state.to_json()}\n\n"
            else:
                # No cached state (e.g. fresh web-service start): the game->web
                # broadcast is one-way with no replay, so ask the board to
                # re-broadcast now. This client_queue is already registered, so
                # the response arrives on it below within milliseconds.
                from universalchess.services.game_broadcast import request_game_state_broadcast

                request_game_state_broadcast()

            # Battery and clock use the same one-way board->web path as game
            # state. Seed from the web cache on connect, or pull when empty, so a
            # reconnecting PWA does not stay on an empty battery glyph / stalled
            # clock until the next board-side change.
            from universalchess.services.game_broadcast import (
                request_battery_status_broadcast,
                request_clock_status_broadcast,
            )

            last_battery = subscriber.get_last_battery_status()
            if last_battery:
                yield f"data: {json.dumps(last_battery)}\n\n"
            else:
                request_battery_status_broadcast()
            last_clock = subscriber.get_last_clock_status()
            if last_clock:
                yield f"data: {json.dumps(last_clock)}\n\n"
            else:
                request_clock_status_broadcast()

            # Activity, Wi-Fi, Bluetooth, and update status ride this same
            # connection. Replay the last snapshot so a reconnecting client
            # does not wait for the next sample, then keep sampling while this
            # client (and any other) is attached.
            from universalchess.web.live_status import get_live_status_pump

            live_pump = get_live_status_pump()
            if live_pump is not None:
                last_live = live_pump.latest()
                if last_live:
                    yield f"data: {json.dumps(last_live)}\n\n"
                live_pump.attach()
                live_attached = True

            # Stream updates as they arrive
            while True:
                try:
                    # Wait for next update (with timeout to detect disconnects)
                    message = client_queue.get(timeout=30)
                    yield f"data: {message}\n\n"
                except queue.Empty:
                    # Send keepalive comment to detect broken connections
                    yield ": keepalive\n\n"
        finally:
            if live_attached and live_pump is not None:
                live_pump.detach()
            # Clean up when client disconnects
            with _sse_clients_lock:
                if client_queue in _sse_clients:
                    _sse_clients.remove(client_queue)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        },
    )


# React Router catch-all - must be last to avoid interfering with API routes
# This handles client-side routing in the React app (e.g., /live, /games, /settings)
@app.route("/<path:path>")
def react_catch_all(path):
    """Serve React app for client-side routing.

    This catches any path not matched by other routes and serves the React
    index.html, allowing React Router to handle the route.
    """
    react_dir = get_react_app_dir()
    if react_dir:
        # Serve a real build file if the path maps to one; send_from_directory
        # safely contains the user-supplied path within react_dir.
        try:
            return send_from_directory(react_dir, path)
        except NotFound:  # noqa: S110 - best-effort; failure here is non-fatal and intentionally ignored
            pass
        # Otherwise serve index.html for client-side routing
        return send_file(react_dir / "index.html")
    raise NotFound
