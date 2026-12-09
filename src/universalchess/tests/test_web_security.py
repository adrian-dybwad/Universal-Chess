"""Web security regression tests for the Flask board app.

These guard the hardening applied to universalchess.web.app:
  - security response headers + Content-Security-Policy on HTML responses,
  - authentication on destructive / state-changing endpoints,
  - POST (not GET) for destructive / state-changing endpoints,
  - path-containment for engine file upload/delete (no traversal, no
    world-writable bit).

The web app is normally only present on the board (Flask, SQLAlchemy and a
built logo asset). The whole module is skipped when those are unavailable so
the core suite still runs in minimal environments.
"""

import importlib
import sys

import pytest

from universalchess.tests.webapp_fixture import make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

from PIL import Image

# The app module opens a packaged logo asset at import time, which a dev/test
# checkout does not have, so Image.open is stubbed BEFORE importing the app.

_orig_image_open = Image.open
Image.open = lambda *_a, **_k: Image.new("RGBA", (8, 8))
try:
    if "universalchess.web.app" in sys.modules:
        webapp = importlib.reload(sys.modules["universalchess.web.app"])
    else:
        import universalchess.web.app as webapp
finally:
    Image.open = _orig_image_open


@pytest.fixture
def client():
    return make_test_client(webapp)


@pytest.fixture
def authed(monkeypatch):
    """Force verify_webdav_authentication to succeed for authorized-path tests.

    Real auth checks local system users via PAM/crypt, which is not available
    or appropriate in unit tests; the boundary is mocked so the test exercises
    the route's behaviour once a caller is authenticated.
    """
    monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))


# --- Security headers ---------------------------------------------------------


def test_html_response_carries_security_headers(client):
    """Every HTML response must carry the hardening headers.

    Regression: if add_cache_headers stops emitting these, clickjacking
    (X-Frame-Options/frame-ancestors), MIME sniffing (X-Content-Type-Options)
    and referrer leakage protections silently disappear - the assertion on the
    specific header values fails rather than a vague page check.
    """
    resp = client.get("/fen")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    csp = resp.headers.get("Content-Security-Policy")
    assert csp is not None
    # default-src self confines loads; object-src none kills legacy plugin
    # vectors; frame-ancestors self is the modern clickjacking control.
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'self'" in csp


# --- Cache-Control policy -----------------------------------------------------


def _cache_control_for(path, *, status=200, mimetype="application/json", preset=None):
    """Run add_cache_headers for a synthetic response at `path`.

    Exercises the after_request cache policy deterministically (independent of
    DB/board wiring) by driving it with a crafted response inside a matching
    request context, then returns the resulting Cache-Control header.

    ``preset`` is a Cache-Control value already on the response, the way
    ``send_file`` puts ``no-cache`` on every file before this hook runs.
    """
    from flask import Response

    with webapp.app.test_request_context(path):
        resp = Response("x", status=status, mimetype=mimetype)
        if preset is not None:
            resp.headers["Cache-Control"] = preset
        return webapp.add_cache_headers(resp).headers.get("Cache-Control", "")


def test_games_list_endpoint_is_not_cached():
    """The games list (/getgames) must be served no-store.

    Why this exists: /getgames is dynamic data with no /api/ prefix, so it fell
    through to the old blanket `public, max-age=3600` default and the browser
    cached it for an hour. After deleting a game the list re-fetch was served
    stale from cache, leaving the deleted row on screen even though the game was
    gone from the DB (opening it then 404'd). Regression manifests as a
    `public`/`max-age` header here (the stale-list bug) instead of `no-store`.
    """
    cc = _cache_control_for("/getgames/1")
    assert "no-store" in cc
    assert "public" not in cc
    assert "max-age" not in cc


def test_pgn_export_endpoint_is_not_cached():
    """/getpgn is dynamic too and must not be cached.

    Guards the same class of bug as the games list for the sibling legacy
    endpoint: a cached PGN would show a deleted/edited game's old moves.
    Regression: a `public, max-age` header instead of `no-store`.
    """
    cc = _cache_control_for("/getpgn/1", mimetype="application/x-chess-pgn")
    assert "no-store" in cc


def test_build_asset_is_cached_until_its_name_changes():
    """A hashed file under /assets/ is cached for a year and not revalidated.

    The Vite build puts a content hash in every filename under /assets/. The
    URL changes when the bytes change, so a stored copy cannot be the wrong
    version. Regression: the bundle comes back no-store, or with a max-age but
    without immutable, so a reload revalidates and re-downloads it.
    """
    cc = _cache_control_for("/assets/index-abc123.js", mimetype="application/javascript")
    assert cc == webapp.IMMUTABLE_CACHE_CONTROL


def test_send_file_no_cache_does_not_keep_a_hashed_asset_uncached():
    """Flask's file sender marks every file no-cache before the cache policy runs.

    Why this test exists: send_file's default max-age is unset, so the response
    already carries Cache-Control: no-cache when add_cache_headers sees it. The
    policy used to leave any existing header alone, and the hashed bundle was
    revalidated on every page load. How a regression manifests: the header stays
    exactly no-cache, and the browser fetches the script again on the next load.
    """
    cc = _cache_control_for(
        "/assets/index-1TfpW_AV.js",
        mimetype="text/javascript",
        preset="no-cache",
    )
    assert cc == webapp.IMMUTABLE_CACHE_CONTROL


def test_asset_route_serves_a_hashed_file_as_immutable(client, monkeypatch, tmp_path):
    """The real /assets/ route must not keep send_file's no-cache.

    Why this test exists: the synthetic policy test can be satisfied while the
    route still returns whatever send_file set. This drives the route that the
    browser hits. How a regression manifests: status 200 with Cache-Control
    no-cache, and the next page load downloads the bundle again.
    """
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log(1)\n", encoding="utf-8")
    monkeypatch.setattr(webapp, "get_react_app_dir", lambda: tmp_path)

    response = client.get("/assets/index-abc123.js")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == webapp.IMMUTABLE_CACHE_CONTROL


def test_icon_without_a_content_hash_still_revalidates(client, monkeypatch, tmp_path):
    """A packaged image with no ?v= must not be stored immutable.

    Why this test exists: the filename does not change when the picture does.
    Only the content-hash query makes a year-long cache safe. A bare URL has
    to keep revalidating, or a replaced favicon stays on screen for a year.
    How a regression manifests: /icons/favicon.ico with no query is `immutable`
    or carries the year-long max-age.
    """
    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "favicon.ico").write_bytes(b"\x00\x00")
    monkeypatch.setattr(webapp, "get_react_app_dir", lambda: tmp_path)

    response = client.get("/icons/favicon.ico")

    assert response.status_code == 200
    cache_control = response.headers["Cache-Control"]
    assert "immutable" not in cache_control
    assert "31536000" not in cache_control
    assert "no-cache" in cache_control


def test_versioned_icon_is_cached_until_its_url_changes(client, monkeypatch, tmp_path):
    """An icon addressed by its content hash is cached for a year.

    Why this test exists: send_file marks the file no-cache, and the filename
    itself never changes. The page requests ?v=<hash>, and that response has
    to be immutable or the browser downloads the logo on every load.
    How a regression manifests: Cache-Control stays no-cache.
    """
    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "favicon.ico").write_bytes(b"\x00\x00")
    monkeypatch.setattr(webapp, "get_react_app_dir", lambda: tmp_path)

    response = client.get("/icons/favicon.ico?v=abc123")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == webapp.IMMUTABLE_CACHE_CONTROL


def test_versioned_public_image_is_cached_until_its_url_changes(client, monkeypatch, tmp_path):
    """A file under /images/ with a content hash is cached like a build asset.

    Why this test exists: /images/ is not under /assets/, so the hashed-bundle
    rule does not cover it, and the catch-all still sends the file no-cache.
    How a regression manifests: board-and-web.jpg comes back no-cache.
    """
    images = tmp_path / "images"
    images.mkdir()
    (images / "board-and-web.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setattr(webapp, "get_react_app_dir", lambda: tmp_path)

    response = client.get("/images/board-and-web.jpg?v=abc123")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == webapp.IMMUTABLE_CACHE_CONTROL


def test_versioned_logo_is_cached_until_its_url_changes():
    """The knight logo at /logo is cached once the URL carries its hash.

    Why this test exists: /logo is a Flask file response, not a Vite asset,
    so send_file's no-cache would otherwise stick. How a regression manifests:
    the header stays no-cache and the About page downloads the logo every time.
    """
    cc = _cache_control_for(
        "/logo?v=abc123",
        mimetype="image/png",
        preset="no-cache",
    )
    assert cc == webapp.IMMUTABLE_CACHE_CONTROL


def test_html_fallback_at_an_image_path_is_not_immutable():
    """The SPA shell served for a missing image path must not be cached for a year.

    Why this test exists: an unknown /images/ path falls through to index.html
    with status 200. Treating every /images/ response as an immutable image
    would pin that shell. How a regression manifests: text/html at that path
    is `immutable`.
    """
    cc = _cache_control_for(
        "/images/missing.png?v=abc123",
        mimetype="text/html",
        preset="no-cache",
    )
    assert cc == "no-cache"
    assert "immutable" not in cc


def test_live_screen_snapshot_is_not_cached():
    """The e-paper snapshot stays uncached even though it is a JPEG.

    Why this test exists: the board rewrites /screen.jpg in place. A packaged-
    image rule keyed only on the extension would freeze the live picture.
    How a regression manifests: the snapshot is `immutable` or loses `no-store`.
    """
    cc = _cache_control_for(
        "/screen.jpg?v=abc123",
        mimetype="image/jpeg",
        preset="no-cache, no-store, must-revalidate",
    )
    assert "no-store" in cc
    assert "immutable" not in cc


def test_sprite_preview_without_a_hash_is_not_cached():
    """A sprite preview with no ?v= must not be stored immutable.

    Why this test exists: the sheet id does not change when the file does.
    Caching the bare URL for a year would keep a replaced sheet on screen.
    How a regression manifests: /api/sprites/default/image with no query is
    `immutable`.
    """
    cc = _cache_control_for(
        "/api/sprites/default/image",
        mimetype="image/png",
        preset="no-cache",
    )
    assert cc == "no-cache"
    assert "immutable" not in cc


def test_versioned_sprite_preview_is_cached_until_its_url_changes():
    """A sprite preview addressed by its content hash is cached for a year.

    Why this test exists: the display page requests each sheet as
    /api/sprites/<id>/image?v=<hash>, and send_file marks that PNG no-cache.
    How a regression manifests: the header stays no-cache and every visit
    downloads the six previews again.
    """
    cc = _cache_control_for(
        "/api/sprites/default/image?v=abc123",
        mimetype="image/png",
        preset="no-cache",
    )
    assert cc == webapp.IMMUTABLE_CACHE_CONTROL


def test_sprite_catalog_version_changes_when_the_sheet_bytes_change(tmp_path):
    """The preview hash follows the file the loader would actually open.

    Why this test exists: the display page caches each preview for a year
    under that hash. A user override, or a replaced file, has to produce a
    different hash or the browser keeps the old picture. How a regression
    manifests: the two catalogs share a version, or the user file is ignored
    in favour of the system file.
    """
    from universalchess.resources import ResourceLoader

    system = tmp_path / "system"
    user = tmp_path / "user"
    system.mkdir()
    user.mkdir()
    system_sheet = system / "chesssprites_default.png"
    system_sheet.write_bytes(b"system-art")
    user_sheet = user / "chesssprites_default.png"
    user_sheet.write_bytes(b"user-art")

    shipped = webapp.sprite_catalog(ResourceLoader(str(system)))
    system_sheet.write_bytes(b"system-art-replaced")
    replaced = webapp.sprite_catalog(ResourceLoader(str(system)))
    overridden = webapp.sprite_catalog(ResourceLoader(str(system), str(user)))

    assert shipped == [{"id": "default", "version": shipped[0]["version"]}]
    assert shipped[0]["version"]
    assert replaced[0]["version"] != shipped[0]["version"]
    assert overridden[0]["version"] != replaced[0]["version"]


def test_an_explicit_no_cache_outside_the_hashed_assets_is_left_alone():
    """A view that set no-cache itself is not rewritten into a year-long cache.

    Why this test exists: the hashed-asset rule has to overwrite send_file's
    default no-cache, and the same string is what the event stream sets on
    purpose. Applying the asset rule by header value instead of by path would
    mark that stream immutable. How a regression manifests: /events is
    `public` with a year max-age.
    """
    cc = _cache_control_for("/events", mimetype="text/event-stream", preset="no-cache")
    assert cc == "no-cache"


def test_service_worker_is_not_long_cached():
    """The service worker (/sw.js) must not be long-cached despite being a .js.

    Why this exists: caching sw.js for days would pin an old service worker and
    block app updates from ever reaching users. It is a .js file but is NOT
    under a static-asset prefix, so it must fall through to no-store. Regression:
    if the policy cached by extension regardless of path prefix, /sw.js would
    get the immutable year-long header and this assertion fails.
    """
    cc = _cache_control_for("/sw.js", mimetype="application/javascript")
    assert "no-store" in cc


def test_asset_error_response_is_not_cached():
    """A non-200 under an asset prefix must not be cached.

    Why this exists: caching a transient 404/500 for an asset path would pin the
    error for days. The static-asset branch is gated on status 200, so an error
    falls through to no-store. Regression: a cached error response (any
    `public`/`max-age`) instead of `no-store`.
    """
    cc = _cache_control_for("/assets/missing-xyz.js", status=404, mimetype="application/javascript")
    assert "no-store" in cc


# --- Engine file path containment (pure helper) -------------------------------


@pytest.mark.parametrize(
    "filename",
    [
        "../../etc/passwd",  # parent traversal
        "../engine",  # single parent traversal
        "..",  # bare parent
        "/etc/shadow",  # absolute escape
        "",  # empty
        "foo/../../bar",  # embedded traversal
    ],
)
def test_resolve_engine_file_rejects_escape(filename):
    """resolve_engine_file must never return a path outside the engines dir.

    Regression: without secure_filename + containment, a crafted filename in
    /uploadengine or /delengine would write/delete arbitrary files. If the
    containment breaks, this returns a path whose parent is not the engines
    dir, so the assertion below fails.
    """
    import os

    result = webapp.resolve_engine_file(filename)
    if result is not None:
        base = os.path.realpath(webapp.get_engine_path())
        # Must be a direct child of the engines directory.
        assert os.path.dirname(result) == base


def test_resolve_engine_file_accepts_plain_name():
    """A normal engine name resolves to a direct child of the engines dir.

    Guards against an over-aggressive sanitizer that would reject all uploads.
    """
    import os

    base = os.path.realpath(webapp.get_engine_path())
    result = webapp.resolve_engine_file("stockfish")
    assert result == os.path.join(base, "stockfish")


# --- Authentication on destructive / state-changing endpoints -----------------

UNAUTHED_POST_ENDPOINTS = [
    "/uploadengine",
    "/delengine/stockfish",
    "/deletegame/1",
    "/api/games/delete",
    "/api/system/return-to-universal",
    "/api/system/import-centaur",
    "/api/system/centaur-engine",
]


@pytest.mark.parametrize("path", UNAUTHED_POST_ENDPOINTS)
def test_state_changing_endpoint_requires_auth(client, path):
    """State-changing endpoints must reject unauthenticated callers with 401.

    Regression: these were unauthenticated GET endpoints (DB deletion, power
    off, arbitrary file write/delete, settings writes). If auth is dropped,
    the response status is 200/302 instead of 401 and the assertion fails.
    """
    resp = client.post(path)
    assert resp.status_code == 401


# Every read that returns a stored game: who played, when, and the moves.
STORED_GAME_READS = [
    "/getgames/1",
    "/api/games",
    "/getpgn/1",
    "/api/games/1/positions",
    "/getgif/1",
]


@pytest.mark.parametrize("path", STORED_GAME_READS)
def test_stored_game_read_requires_auth(client, path):
    """Reading a stored game must reject unauthenticated callers with 401.

    Why this exists: these reads were open to anyone on the network, and a
    record names both players and dates every game, so the history showed who
    plays on the board and when. How a regression manifests: the route answers
    200, 404 or 500 from its own handler instead of 401, or the 401 carries the
    browser's own ``Basic`` challenge, which pops the native login dialog over
    the app's.
    """
    resp = client.get(path)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == 'xBasic realm="Universal Chess"'


# User-Agents a WebDAV game download may arrive with: a browser, a command-line
# client, none at all, and a real WebDAV client (which was the only one asked).
WEBDAV_DOWNLOAD_USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)",
    "curl/8.7.1",
    "",
    "Microsoft-WebDAV-MiniRedir/10.0.22631",
]


@pytest.mark.parametrize("user_agent", WEBDAV_DOWNLOAD_USER_AGENTS)
def test_webdav_game_download_requires_auth_whatever_the_user_agent(client, user_agent):
    """GET of a game under /PGNs/ must require a login from every client.

    Why this exists: listing /PGNs required a login, but downloading a file from
    it asked only when the User-Agent contained "webdav" or "cyberduck", a header
    the client chooses, so a browser or curl fetched any game anonymously. How a
    regression manifests: the browser, curl and empty-agent cases answer 404 or
    207 from the PGN handler instead of 401.
    """
    resp = client.get("/PGNs/1_local_Casual.pgn", headers={"User-Agent": user_agent})
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == 'Basic realm="WebDAV"'


STATE_CHANGING_ENDPOINTS = [
    "uploadengine",
    "delengine",
    "deletegame",
    "api_games_bulk_delete",
    "api_system_return_to_universal",
    "api_system_import_centaur",
    "api_set_centaur_engine",
]


@pytest.mark.parametrize("endpoint", STATE_CHANGING_ENDPOINTS)
def test_state_changing_endpoint_is_post_only(endpoint):
    """State-changing endpoints must be registered POST-only (no GET/HEAD).

    A GET-triggered side effect is CSRF-able via <img>/<a> and is also cached
    by proxies. The app's catch-all SPA route answers stray GETs with the
    React shell, so a request-level status check can't see the method guard;
    inspecting the URL map verifies it deterministically.

    Regression: if a handler is re-registered with GET (the original code),
    "GET" reappears in the rule's methods and this assertion fails.
    """
    rules = [r for r in webapp.app.url_map.iter_rules() if r.endpoint == endpoint]
    assert rules, f"endpoint {endpoint} not registered"
    for rule in rules:
        assert "GET" not in rule.methods
        assert "HEAD" not in rule.methods
        assert "POST" in rule.methods
