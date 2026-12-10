# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the engine management endpoints used by the web Settings page.

Background / why these tests exist
----------------------------------
The React Settings page installs/uninstalls engines through three endpoints:
``POST /api/engines/install``, ``POST /api/engines/uninstall`` and
``GET /api/engines/status`` (plus ``GET /api/engines/all`` for the list). The
contract is: the engine name travels in the JSON body (``{"engine": name}``),
install runs asynchronously and is tracked via the status singleton, and
uninstall completes synchronously.

These tests pin that HTTP contract. A regression that motivated them: the web
client briefly called ``POST /api/engines/install/<name>`` with the name in the
URL path and no body. That path-style URL matches no route, so it 404'd, the
install never started, and the UI spun forever. ``test_install_*path*`` guards
that the path-style URL is still not a route, and the body-based tests guard the
shape the client must send.

The real install spawns a background thread that git-clones and compiles an
engine; uninstall touches the filesystem. Both are stubbed here so the tests
exercise the endpoint/contract layer deterministically without doing real work.
"""

import importlib
import json
import sys
import threading

import pytest

from universalchess.managers.engine_manager import ENGINES
from universalchess.tests.webapp_fixture import configure_for_testing

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")

from PIL import Image

# The app module opens a packaged logo at import time, which a checkout does not have.

_orig_image_open = Image.open
Image.open = lambda *_a, **_k: Image.new("RGBA", (8, 8))
try:
    if "universalchess.web.app" in sys.modules:
        webapp = importlib.reload(sys.modules["universalchess.web.app"])
    else:
        import universalchess.web.app as webapp
finally:
    Image.open = _orig_image_open


# A non-system engine that can be installed and uninstalled, and the system
# engine that cannot. Picked from the real ENGINES catalog so the tests track
# the actual definitions rather than a fabricated fixture.
INSTALLABLE_ENGINE = "berserk"
SYSTEM_ENGINE = "stockfish"


class _SyncThread:
    """threading.Thread stand-in that runs the target inline on ``start()``.

    The install endpoint dispatches ``_run_engine_install`` on a background
    thread. Running it synchronously makes the dispatch observable and removes
    thread-timing flakiness; the target itself is stubbed so no real install
    runs.
    """

    # ``_start_engine_install`` dispatches the worker with positional
    # (engine_name, ref); accept and forward both so the stubbed target sees them.
    def __init__(self, target=None, args=(), kwargs=None, **_kwargs):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        if self._target is not None:
            self._target(*self._args, **self._kwargs)


@pytest.fixture
def client(monkeypatch):
    configure_for_testing(webapp)
    # install/uninstall are @requires_auth (they mutate the system via apt/source
    # builds); bypass HTTP Basic Auth so the contract tests reach the handlers.
    # Dedicated *_requires_auth tests below pin the 401 path separately.
    monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
    return webapp.app.test_client()


@pytest.fixture(autouse=True)
def install_store(tmp_path):
    """Point the install-state store at an isolated temp file per test.

    The store is a module-global singleton that persists to /opt by default
    (not writable/shared in tests). Swapping in a per-test temp-backed store
    isolates state so a prior test's "active"/"interrupted" flag cannot leak and
    make outcomes order-dependent. Yields the store so tests can seed state.
    """
    from universalchess.services.engine_install_state import InstallStateStore

    original = webapp._engine_install_store
    store = InstallStateStore(tmp_path / "engine_install_state.json")
    webapp._engine_install_store = store
    yield store
    webapp._engine_install_store = original


@pytest.fixture(autouse=True)
def failure_store(tmp_path):
    """Point the durable engine-failure store at an isolated temp file per test.

    Autouse for the same reason as ``install_store``: the store is a module-level
    singleton persisting under CONFIG_DIR (``/opt``), which is neither writable
    nor shared in tests, and any endpoint that fails to initialize an engine
    writes to it -- including tests that never mention failures. Yields the store
    so tests can seed and inspect records.
    """
    from universalchess.services.engine_failure_record import EngineFailureStore

    original = webapp._engine_failure_store
    store = EngineFailureStore(path=tmp_path / "engine_failures.json")
    webapp._engine_failure_store = store
    yield store
    webapp._engine_failure_store = original


# ---------------------------------------------------------------------------
# Install contract
# ---------------------------------------------------------------------------


def test_install_requires_auth(monkeypatch):
    """Installing must require authentication (401 when unauthenticated).

    Why this exists: an install runs apt/source builds and modifies the system,
    so it is as privileged as update-install / delengine, which are auth-gated.
    Manifestation if the @requires_auth decorator is dropped: an unauthenticated
    POST starts a system-mutating install and returns 200 instead of 401.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    unauth = webapp.app.test_client()

    resp = unauth.post(
        "/api/engines/install",
        data=json.dumps({"engine": INSTALLABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 401


def test_uninstall_requires_auth(monkeypatch):
    """Uninstalling must require authentication (401 when unauthenticated).

    Same rationale as install: removing an engine mutates the system and must be
    gated. Manifestation if the decorator is dropped: an unauthenticated POST
    removes the engine and returns 200 instead of 401.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    unauth = webapp.app.test_client()

    resp = unauth.post(
        "/api/engines/uninstall",
        data=json.dumps({"engine": INSTALLABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 401


def test_install_starts_with_engine_in_json_body(client, monkeypatch):
    """POST /api/engines/install with {"engine": name} starts the install.

    This is the supported contract the web client must use. If the route or
    body handling regressed, the install would not start and ``dispatched``
    would stay empty / the status singleton would not flip to installing.
    """
    dispatched = []
    monkeypatch.setattr(
        webapp,
        "_run_engine_install",
        lambda name, _ref=None, _reuse_tree_at_ref=None: dispatched.append(name),
    )
    # Run the dispatched worker inline so the assertion does not race a thread.
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(
        "/api/engines/install",
        data=json.dumps({"engine": INSTALLABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    body = json.loads(resp.data)
    assert body["success"] is True
    # The endpoint wired the correct engine into the background worker.
    assert dispatched == [INSTALLABLE_ENGINE]
    # The persisted store reflects the in-progress install for the same engine
    # (the stubbed worker does not finish it, so this is what /status would show).
    status = webapp._engine_install_store.status_dict()
    assert status["active"] is True
    assert status["engine"] == INSTALLABLE_ENGINE


def test_install_forwards_chosen_ref_to_worker(client, monkeypatch):
    """A ``ref`` in the body is forwarded to the install worker verbatim.

    Why this test exists: the tag picker sends the chosen release as ``ref``; if the
    endpoint dropped it, every install would silently build the canonical ref and
    the picker would be inert.

    How it manifests: a regression that ignored ``ref`` would record None below
    instead of the requested tag.
    """
    captured = {}
    monkeypatch.setattr(
        webapp,
        "_run_engine_install",
        lambda name, ref=None, _reuse_tree_at_ref=None: captured.update(name=name, ref=ref),
    )
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(
        "/api/engines/install",
        data=json.dumps({"engine": INSTALLABLE_ENGINE, "ref": "v25.5"}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert captured == {"name": INSTALLABLE_ENGINE, "ref": "v25.5"}


def test_install_rejects_malformed_ref(client, monkeypatch):
    """A syntactically invalid ref is rejected before any install starts.

    Why this test exists: the ref reaches ``git clone --branch``; a leading dash
    could be read as a git option. The endpoint must reject such input with 400 and
    start nothing.

    How it manifests: dropping the validation would dispatch the worker (captured
    set) and return success for an unsafe ref.
    """
    captured = {}
    monkeypatch.setattr(
        webapp,
        "_run_engine_install",
        lambda name, ref=None, _reuse_tree_at_ref=None: captured.update(name=name, ref=ref),
    )
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(
        "/api/engines/install",
        data=json.dumps({"engine": INSTALLABLE_ENGINE, "ref": "--upload-pack=evil"}),
        content_type="application/json",
    )

    assert resp.status_code == 400
    assert captured == {}
    assert webapp._engine_install_store.status_dict()["active"] is False


def test_refs_endpoint_reports_source_installable_and_recommended(client, monkeypatch):
    """GET /api/engines/<name>/refs returns the picker payload for a source engine.

    Why this test exists: the picker depends on this endpoint to know an engine is
    source-installable and what the recommended/installed refs are. GitHub is
    stubbed empty so the test is deterministic and offline; the locally-known refs
    must still be present.

    How it manifests: a regression in get_engine_refs wiring would drop
    source_installable or the recommended ref, leaving the picker with nothing to
    show.
    """
    # Force offline tag discovery so the response is deterministic.
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager._fetch_github_tags",
        staticmethod(lambda _repo_url, _limit=30: ([], "master")),
    )

    resp = client.get(f"/api/engines/{INSTALLABLE_ENGINE}/refs")
    assert resp.status_code == 200
    body = json.loads(resp.data)
    assert body["source_installable"] is True
    assert body["recommended_ref"]
    # The recommended ref is always offered as a selectable entry.
    assert any(r["ref"] == body["recommended_ref"] for r in body["refs"])


def test_refs_endpoint_unknown_engine_is_404(client):
    """An unknown engine name yields 404 from the refs endpoint.

    Why this test exists: the route takes an arbitrary path segment; an unknown
    engine must be a clean 404, not a 500.

    How it manifests: missing the membership check would raise inside
    get_engine_refs and surface as a 500.
    """
    resp = client.get("/api/engines/not-a-real-engine/refs")
    assert resp.status_code == 404


def test_install_path_style_url_does_not_start_install(client, monkeypatch):
    """The old path-style URL has no POST handler and must not start an install.

    Regression guard: the web client once called
    ``POST /api/engines/install/<name>`` (name in path, no body). There is no
    POST route for that path -- it falls through to the GET SPA catch-all
    (``/<path:path>``), so a POST yields 405 Method Not Allowed. Either way no
    install starts and the UI used to spin forever. Accepting 404/405 keeps the
    test about "no working POST endpoint" rather than coupling to which of the
    two Werkzeug returns. The key guarantee is no dispatch / no state change.
    """
    dispatched = []
    monkeypatch.setattr(
        webapp,
        "_run_engine_install",
        lambda name, _ref=None, _reuse_tree_at_ref=None: dispatched.append(name),
    )
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(f"/api/engines/install/{INSTALLABLE_ENGINE}")

    assert resp.status_code in (404, 405)
    assert dispatched == []
    assert webapp._engine_install_store.status_dict()["active"] is False


def test_install_missing_engine_returns_400(client):
    """A JSON body without "engine" is rejected with 400, not a 200/500.

    Catches a contract drift where the endpoint accepts an empty body and
    starts an undefined install (engine would be None downstream).
    """
    resp = client.post(
        "/api/engines/install",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False


def test_install_unknown_engine_returns_400(client):
    """An unknown engine name is rejected with 400 before any work starts.

    Guards the allow-list check (name must be in ENGINES); without it the
    background worker would be dispatched for a name that cannot be built.
    """
    resp = client.post(
        "/api/engines/install",
        data=json.dumps({"engine": "not_a_real_engine"}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False


def test_install_while_installing_returns_409(client, monkeypatch):
    """A second install while one is running is rejected with 409.

    The board installs one engine at a time. If the guard regressed, two
    concurrent installs could race the shared build directory; ``dispatched``
    staying empty confirms no second worker was started.
    """
    dispatched = []
    monkeypatch.setattr(
        webapp,
        "_run_engine_install",
        lambda name, _ref=None, _reuse_tree_at_ref=None: dispatched.append(name),
    )
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    webapp._engine_install_store.start(SYSTEM_ENGINE, "Stockfish", estimated_seconds=0)

    resp = client.post(
        "/api/engines/install",
        data=json.dumps({"engine": INSTALLABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 409
    assert json.loads(resp.data)["success"] is False
    assert dispatched == []


# ---------------------------------------------------------------------------
# Repair contract
#
# Repair fetches a net-backed engine's missing companion files in place (Maia
# whose weight download failed). It is auth-gated like install, accepts only an
# engine the manager reports can_repair, serializes against installs via the
# shared store, and dispatches through the same background-worker plumbing.
# ---------------------------------------------------------------------------

REPAIRABLE_ENGINE = "maia"


def test_repair_requires_auth(monkeypatch):
    """Repairing must require authentication (401 when unauthenticated).

    Why: repair runs a privileged helper that downloads into the managed install
    dir, so it is as privileged as install. Manifestation if @requires_auth is
    dropped: an unauthenticated POST starts a system-mutating repair.
    """
    configure_for_testing(webapp)
    monkeypatch.setattr(webapp, "signed_in_username", lambda: None)
    unauth = webapp.app.test_client()

    resp = unauth.post(
        "/api/engines/repair",
        data=json.dumps({"engine": REPAIRABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 401


def test_repair_starts_when_engine_is_repairable(client, monkeypatch):
    """POST /api/engines/repair starts the repair when the engine can_repair.

    This is the supported contract: the client posts {"engine": name} and the
    endpoint dispatches the repair worker and flips the shared status to active.
    Manifestation if the route/body handling regressed: no worker dispatched and
    the status singleton never activates.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.can_repair",
        lambda _self, _name: True,
    )
    dispatched = []
    monkeypatch.setattr(webapp, "_run_engine_repair", lambda name: dispatched.append(name))
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(
        "/api/engines/repair",
        data=json.dumps({"engine": REPAIRABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert json.loads(resp.data)["success"] is True
    assert dispatched == [REPAIRABLE_ENGINE]
    status = webapp._engine_install_store.status_dict()
    assert status["active"] is True
    assert status["engine"] == REPAIRABLE_ENGINE


def test_repair_rejected_when_nothing_to_repair(client, monkeypatch):
    """An engine the manager says cannot be repaired is rejected with 400.

    Why: repair is only meaningful for an installed engine missing its nets. A
    healthy or not-installed engine has nothing to repair, so the endpoint must
    refuse rather than start a no-op repair. Manifestation if the guard is
    dropped: a repair worker is dispatched for an engine with nothing to fetch.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.can_repair",
        lambda _self, _name: False,
    )
    dispatched = []
    monkeypatch.setattr(webapp, "_run_engine_repair", lambda name: dispatched.append(name))
    monkeypatch.setattr(threading, "Thread", _SyncThread)

    resp = client.post(
        "/api/engines/repair",
        data=json.dumps({"engine": REPAIRABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False
    assert dispatched == []


def test_repair_unknown_engine_returns_400(client):
    """Repairing an engine absent from the catalog is a clean 400.

    Guards against dispatching a repair for a name the app has no definition for.
    """
    resp = client.post(
        "/api/engines/repair",
        data=json.dumps({"engine": "does-not-exist"}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False


def test_repair_while_installing_returns_409(client, monkeypatch):
    """A repair while an install/repair is already running is rejected with 409.

    The board runs one engine operation at a time; repair shares the install
    store, so it must honor the same serialization. Manifestation if dropped:
    a repair races an in-flight install over the same install dir.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.can_repair",
        lambda _self, _name: True,
    )
    dispatched = []
    monkeypatch.setattr(webapp, "_run_engine_repair", lambda name: dispatched.append(name))
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    webapp._engine_install_store.start(SYSTEM_ENGINE, "Stockfish", estimated_seconds=0)

    resp = client.post(
        "/api/engines/repair",
        data=json.dumps({"engine": REPAIRABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 409
    assert json.loads(resp.data)["success"] is False
    assert dispatched == []


# ---------------------------------------------------------------------------
# Uninstall contract
# ---------------------------------------------------------------------------


def test_uninstall_with_engine_in_json_body(client, monkeypatch):
    """POST /api/engines/uninstall with {"engine": name} removes the engine.

    Uninstall is synchronous, so success is reported in the response. The
    stubbed manager records the call to confirm the endpoint forwards the
    correct engine name from the body.
    """
    removed = []
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.uninstall_engine",
        lambda _self, name: removed.append(name) or True,
    )

    resp = client.post(
        "/api/engines/uninstall",
        data=json.dumps({"engine": INSTALLABLE_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert json.loads(resp.data)["success"] is True
    assert removed == [INSTALLABLE_ENGINE]


def test_uninstall_path_style_url_does_not_remove_anything(client, monkeypatch):
    """The path-style uninstall URL has no POST handler and removes nothing.

    Same regression class as install: the engine name belongs in the body, not
    the path. The path falls through to the GET SPA catch-all, so a POST is
    404/405; the manager stub must not be called.
    """
    removed = []
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.uninstall_engine",
        lambda _self, name: removed.append(name) or True,
    )

    resp = client.post(f"/api/engines/uninstall/{INSTALLABLE_ENGINE}")

    assert resp.status_code in (404, 405)
    assert removed == []


def test_uninstall_system_engine_returns_400(client, monkeypatch):
    """A can_uninstall=False engine (Stockfish) is rejected with 400.

    Stockfish is a system package and must not be removable via the API; the
    stub would record a call if the guard regressed and let it through.
    """
    removed = []
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.uninstall_engine",
        lambda _self, name: removed.append(name) or True,
    )

    resp = client.post(
        "/api/engines/uninstall",
        data=json.dumps({"engine": SYSTEM_ENGINE}),
        content_type="application/json",
    )

    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False
    assert removed == []


def test_uninstall_unknown_engine_returns_400(client):
    """An unknown engine name is rejected with 400."""
    resp = client.post(
        "/api/engines/uninstall",
        data=json.dumps({"engine": "not_a_real_engine"}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert json.loads(resp.data)["success"] is False


# ---------------------------------------------------------------------------
# Status + list contract (the fields the web client polls / renders)
# ---------------------------------------------------------------------------


def test_status_reports_idle_shape(client):
    """GET /api/engines/status returns the structured keys the client renders.

    The web client reads ``installing``/``active``, ``engine``, ``stage``,
    ``message``, ``percent``, ``interrupted`` and ``last_result`` to drive the
    progress bar, stage label, and resume/cancel controls. A missing key would
    break the poll loop or the progress UI.
    """
    resp = client.get("/api/engines/status")
    assert resp.status_code == 200
    data = json.loads(resp.data)
    expected = {
        "installing",
        "active",
        "engine",
        "stage",
        "message",
        "percent",
        "interrupted",
        "result",
        "last_result",
    }
    assert expected.issubset(data.keys())
    assert data["installing"] is False
    assert data["active"] is False
    assert data["engine"] is None
    assert data["percent"] == 0
    assert data["interrupted"] is False


def test_status_reflects_in_progress_install(install_store, client):
    """An in-progress install is visible via /status (drives reload-resume).

    The Settings page reads this on load to restore the progress state after a
    page reload. If the endpoint stopped reporting the installing engine and its
    stage, a reload mid-install would drop the progress indicator.
    """
    from universalchess.services.engine_install_state import InstallStage

    install_store.start(INSTALLABLE_ENGINE, "Berserk", estimated_seconds=900)
    install_store.update(InstallStage.BUILDING, "Building Berserk...")

    resp = client.get("/api/engines/status")
    data = json.loads(resp.data)
    assert data["active"] is True
    assert data["installing"] is True
    assert data["engine"] == INSTALLABLE_ENGINE
    assert data["stage"] == "building"
    assert data["message"] == "Building Berserk..."
    # Build stage just started -> bottom of the build band, an int the bar renders.
    assert isinstance(data["percent"], int)
    assert data["percent"] == 35


# ---------------------------------------------------------------------------
# Resume / cancel contract (interrupted-install recovery)
# ---------------------------------------------------------------------------


def _seed_interrupted(store, engine=INSTALLABLE_ENGINE):
    """Drive the store into the interrupted state the way a restart would.

    start()+update() persist an active install; reconcile_interrupted() (run at
    process startup) then finds an active install with no live thread and flags
    it interrupted.
    """
    from universalchess.services.engine_install_state import InstallStage

    store.start(engine, "Berserk", estimated_seconds=900)
    store.update(InstallStage.BUILDING, "Building Berserk...")
    store.reconcile_interrupted()


# Resume is engine-scoped and driven by per-engine resume points now that several
# installs can be paused at once; its contract lives in
# test_engine_stop_endpoints.py alongside stop and discard.


def test_cancel_clears_interrupted_state(install_store, client):
    """POST /api/engines/cancel dismisses an interrupted install.

    After cancel the status returns to idle (not active, not interrupted) so the
    banner disappears and does not reappear on the next poll. A regression that
    left the file would resurrect the banner.
    """
    _seed_interrupted(install_store)
    assert client.get("/api/engines/status").get_json()["interrupted"] is True

    resp = client.post("/api/engines/cancel")

    assert resp.status_code == 200
    assert json.loads(resp.data)["success"] is True
    status = client.get("/api/engines/status").get_json()
    assert status["active"] is False
    assert status["interrupted"] is False
    assert status["engine"] is None


def test_cancel_while_active_returns_409(install_store, client):
    """Cancel is rejected with 409 while an install is actively running.

    Cancelling a running build is out of scope; the guard prevents orphaning the
    running install thread by clearing the state out from under it.
    """
    install_store.start(INSTALLABLE_ENGINE, "Berserk", estimated_seconds=900)

    resp = client.post("/api/engines/cancel")

    assert resp.status_code == 409
    assert webapp._engine_install_store.status_dict()["active"] is True


def test_all_engines_list_shape(client, monkeypatch):
    """GET /api/engines/all returns every engine with the rendered fields.

    The management UI groups and renders engines from this payload. is_installed
    is forced False so the assertion is filesystem-independent: a non-system
    engine reports not-installed while the system engine (Stockfish) still
    reports installed because is_system_package short-circuits the check.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, _name: False,
    )

    resp = client.get("/api/engines/all")
    assert resp.status_code == 200
    data = json.loads(resp.data)
    assert isinstance(data, list) and data

    # Every catalog engine is present exactly once.
    names = [e["name"] for e in data]
    assert sorted(names) == sorted(ENGINES.keys())

    required_fields = {
        "name",
        "display_name",
        "summary",
        "description",
        "installed",
        "is_system_package",
        "can_uninstall",
        "estimated_install_minutes",
        "has_prebuilt",
        "has_profiles",
        "needs_repair",
        "can_repair",
        "missing_net_count",
        "supported",
        "unsupported_reason",
        "tier",
    }
    for entry in data:
        assert required_fields.issubset(entry.keys())

    by_name = {e["name"]: e for e in data}
    # System package short-circuits is_installed -> reported installed.
    assert by_name[SYSTEM_ENGINE]["is_system_package"] is True
    assert by_name[SYSTEM_ENGINE]["installed"] is True
    # Non-system engine with no binary on disk -> reported not installed.
    assert by_name[INSTALLABLE_ENGINE]["installed"] is False
    # has_profiles now means "editable" == "installed": the schema is discovered
    # by probing the binary (services.uci_schema), not gated by a curated list, so
    # every installed engine is editable and no uninstalled engine is. A
    # regression that reintroduced curation (or inverted the flag) would break the
    # has_profiles == installed invariant that drives whether the UI offers the
    # inline option editor.
    for entry in data:
        assert entry["has_profiles"] == entry["installed"]
    assert by_name[SYSTEM_ENGINE]["has_profiles"] is True  # installed system engine
    assert by_name[INSTALLABLE_ENGINE]["has_profiles"] is False  # not installed


def test_all_engines_carries_the_tier_the_web_groups_by(client):
    """Each entry states its tier, so the web never has to work it out.

    Why this test exists: the web groups the list into Top / Strong / Specialty.
    It used to decide the grouping from hardcoded engine-name arrays, which put
    the catalog's strongest engine under Specialty because its name was missing
    from them. Serving the tier is what removes that second, drifting copy of the
    rule -- but only if every entry actually carries it.

    How a regression manifests: the field is dropped for some engines, and those
    cards fall into whatever group the web treats as its default -- exactly the
    silent misfiling this replaced.
    """
    data = json.loads(client.get("/api/engines/all").data)
    served = {e["name"]: e.get("tier") for e in data}
    assert served == {name: engine.tier for name, engine in ENGINES.items()}


def test_all_engines_lists_the_catalog_strongest_first(client):
    """The catalog rows arrive ordered by rating, so the client need not sort.

    Why this test exists: the order is part of the answer the list gives, and it
    is decided once here for the same reason the tier is -- a client that sorts
    for itself is a second copy of the rule. Custom engines are appended after
    the catalog and render in their own panel, so only the catalog prefix is
    ordered.

    How a regression manifests: rows fall back to the order the definitions sit
    in the source file, which groups by build cost and provenance, putting the
    strongest engine below weaker ones in its own group.
    """
    from universalchess.managers.engine_manager import catalog_engines_by_strength

    data = json.loads(client.get("/api/engines/all").data)
    expected = [name for name, _ in catalog_engines_by_strength()]
    assert [e["name"] for e in data][: len(expected)] == expected
    assert data[0]["name"] == "reckless"


def test_all_engines_carries_the_documentation_link_for_each_engine(client, monkeypatch):
    """GET /api/engines/all resolves each engine's "learn more" link for the UI.

    Why: the Engines tab links every card to a page describing the engine, and that
    link is resolved server-side from the catalog (``documentation_url``), so the
    frontend holds no table of engine URLs. The bundled novelty engines have no
    upstream page and are sent as an empty string, which the UI reads as "no link".

    How a regression manifests: the hand-built payload dict omits ``info_url``, so
    every card loses its link; or it forwards the raw ``.git`` clone URL, which is
    not a page a browser can show.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, _name: False,
    )

    by_name = {e["name"]: e for e in json.loads(client.get("/api/engines/all").data)}

    assert by_name[SYSTEM_ENGINE]["info_url"] == "https://stockfishchess.org"
    assert by_name["berserk"]["info_url"] == "https://github.com/jhonnold/berserk"
    # Bundled novelty engine: no upstream project, so no link.
    assert by_name["worstfish"]["info_url"] == ""
    # No entry may carry a clone URL, and the field is always present (a missing key
    # would break the typed frontend contract rather than degrade to "no link").
    for name, entry in by_name.items():
        assert "info_url" in entry, name
        assert not entry["info_url"].endswith(".git"), name


EXPECTED_LICENSES = {
    "stockfish": "GPL-3.0",
    "berserk": "GPL-3.0",
    "koivisto": "GPL-3.0",
    "ethereal": "GPL-3.0",
    "demolito": "GPL-3.0",
    "weiss": "GPL-3.0",
    "arasan": "MIT",
    "rodentIV": "GPL-3.0",
    "ct800": "GPL-3.0",
    "maia": "GPL-3.0",
    "zahak": "MIT",
    "smallbrain": "GPL-3.0",
    "claudia": "BSD-3-Clause",
    "reckless": "AGPL-3.0",
    "worstfish": "GPL-3.0",
    "drawfish": "GPL-3.0",
    "dgt-stockfish": "GPL-3.0",
}
INSTALLED_SOURCE_URL = (
    "https://example.invalid/releases/download/engines-1/claudia-arm64-source.tar.gz"
)


def test_all_engines_carries_each_engines_license_and_installed_source(client, monkeypatch):
    """Each entry names its engine's license, and the source of an installed prebuilt.

    Why: the card shows what license an engine is under and, for a binary
    installed from a release archive, links to the source it was built from,
    the address the archive's notices carry. The licenses are the upstream
    repositories' own (Claudia's from its source headers; the bundled engines
    are this project's). How a regression manifests: a license is wrong or
    missing for an engine, or the source address of the installed prebuilt
    does not reach the payload, so the card links nowhere; an engine with no
    prebuilt installed carries an empty address.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.installed_source_url",
        lambda _self, name: INSTALLED_SOURCE_URL if name == "claudia" else None,
    )

    by_name = {e["name"]: e for e in json.loads(client.get("/api/engines/all").data)}

    catalog_rows = {name: by_name[name] for name in EXPECTED_LICENSES}
    assert {name: row["license_id"] for name, row in catalog_rows.items()} == EXPECTED_LICENSES
    assert {name: row["source_url"] for name, row in catalog_rows.items()} == {
        name: (INSTALLED_SOURCE_URL if name == "claudia" else "") for name in EXPECTED_LICENSES
    }


def test_every_catalog_engine_declares_a_license():
    """The catalog and the expected table name the same engines.

    Regression: an engine is added to the catalog with no license, and its
    card shows none.
    """
    assert {name: engine.license_id for name, engine in ENGINES.items()} == EXPECTED_LICENSES


def test_all_engines_marks_arch_unsupported(client, monkeypatch):
    """On 32-bit ARM, Berserk is reported unsupported with a reason; others aren't.

    Why: Berserk is 64-bit-only (uses __int128 and AArch64 NEON intrinsics).
    Offering its install button on a 32-bit (armhf) device produces a confusing
    build failure, so the catalog must mark it unsupported there. The device arch
    is forced to 'armhf' so the assertion does not depend on the test host's CPU.

    How a regression manifests: if the arch gate is dropped, Berserk reports
    supported=True with a null reason and this test fails on those assertions.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, _name: False,
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.get_current_arch",
        lambda: "armhf",
    )

    resp = client.get("/api/engines/all")
    assert resp.status_code == 200
    by_name = {e["name"]: e for e in json.loads(resp.data)}

    # Berserk: unsupported on armhf, with a reason naming the supported arch.
    assert by_name["berserk"]["supported"] is False
    reason = by_name["berserk"]["unsupported_reason"]
    assert reason is not None
    assert "armhf" in reason and "arm64" in reason
    # An unrestricted engine stays supported with no reason.
    assert by_name["rodentIV"]["supported"] is True
    assert by_name["rodentIV"]["unsupported_reason"] is None


def test_all_engines_marks_a_neon_engine_unsupported_on_a_neon_less_board(client, monkeypatch):
    """Koivisto's card reports unsupported on an armhf board with no NEON unit.

    Why this test exists: the install gate and the engine card read the same
    helper, but only the card decides whether the Install button is offered at
    all. A user on a Pi Zero W pressed it and got ``#include <immintrin.h> ...
    compilation terminated`` after the clone and dependency install had already
    run. Forcing both the arch token and the CPU capability keeps the assertion
    independent of the test host.

    How a regression manifests: passing only the architecture to the gate reports
    supported=True here, and the button is offered for a build that cannot work.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, _name: False,
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.get_current_arch",
        lambda: "armhf",
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.host_has_neon",
        lambda: False,
    )

    resp = client.get("/api/engines/all")
    assert resp.status_code == 200
    by_name = {e["name"]: e for e in json.loads(resp.data)}

    assert by_name["koivisto"]["supported"] is False
    assert "NEON" in by_name["koivisto"]["unsupported_reason"]
    # Engines that need no SIMD stay installable on this board, which is a
    # supported target -- the check must not empty the list.
    assert by_name["rodentIV"]["supported"] is True
    assert by_name["ct800"]["supported"] is True


def test_all_engines_discovers_custom_from_store_by_binary_presence(client, monkeypatch, tmp_path):
    """Custom engines are discovered from the store + binary, not from .uci files.

    The probe-driven design ships no .uci files, so engine discovery must derive
    entirely from the catalog plus the operator-added store (a present, executable
    binary is what makes a custom engine 'installed'). This test seeds two store
    entries -- one with a binary on disk, one without -- and asserts both appear in
    the list with installed/has_profiles reflecting binary presence, and is_custom
    set. A regression that reintroduced file-based (.uci glob) discovery, or that
    tied custom 'installed' to something other than the binary, would drop these
    entries or mis-report their state.
    """
    from universalchess.services.custom_engine_registry import CustomEngine

    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, _name: False,
    )

    engines_dir = tmp_path / "engines"
    engines_dir.mkdir()
    present = engines_dir / "mycustom"
    present.write_text("#!/bin/sh\n")
    present.chmod(0o755)  # executable -> counts as installed
    # "ghost" has a store entry but no binary on disk -> reported not installed.

    class _FakeStore:
        def list(self):
            return [
                CustomEngine(id="mycustom", display_name="My Custom", source="upload"),
                CustomEngine(
                    id="ghost", display_name="Ghost", source="url", url="https://example/x"
                ),
            ]

    monkeypatch.setattr(webapp, "_ENGINES_DIR", str(engines_dir))
    monkeypatch.setattr(webapp, "_custom_engine_store", _FakeStore())

    resp = client.get("/api/engines/all")
    assert resp.status_code == 200
    by_name = {e["name"]: e for e in json.loads(resp.data)}

    assert by_name["mycustom"]["is_custom"] is True
    assert by_name["mycustom"]["installed"] is True
    assert by_name["mycustom"]["has_profiles"] is True  # editable when binary present
    assert by_name["ghost"]["is_custom"] is True
    assert by_name["ghost"]["installed"] is False
    assert by_name["ghost"]["has_profiles"] is False
    # An operator's own binary has no license or source the project knows of;
    # the keys stay so the rows keep one shape.
    for name in ("mycustom", "ghost"):
        assert (by_name[name]["license_id"], by_name[name]["source_url"]) == ("", "")


# ---------------------------------------------------------------------------
# Engine profile editor (read/create/update/delete)
# ---------------------------------------------------------------------------

PROFILES_ENGINE = "rodentIV"


class _FakeOption:
    """Stand-in for ``chess.engine.Option`` the probe would return.

    The profile endpoints now discover the schema by probing the binary
    (services.uci_schema) instead of reading a shipped .uci. These fake options
    are the mocked probe result, so the endpoint/seed/validate/write path is
    exercised end-to-end without a real engine process.
    """

    def __init__(self, name, type, default=None, min=None, max=None, var=None, managed=False):
        self.name = name
        self.type = type
        self.default = default
        self.min = min
        self.max = max
        self.var = var
        self._managed = managed

    def is_managed(self):
        return self._managed


# A compact probed option set: a UCI_Elo range plus UCI_LimitStrength (so seeding
# derives a small, deterministic "<n> ELO" ladder), engine-wide Hash/Threads, and
# two editable advanced options used by the write tests. The narrow 1400-1800
# range keeps the seeded ladder to three rungs.
_FAKE_OPTIONS = [
    _FakeOption("UCI_LimitStrength", "check", False),
    _FakeOption("UCI_Elo", "spin", 1600, 1400, 1800),
    _FakeOption("OwnAttack", "spin", 100, 0, 500),
    _FakeOption("Description", "string", ""),
    _FakeOption("Hash", "spin", 16, 1, 1024),
    _FakeOption("Threads", "spin", 1, 1, 32),
]

# What seed_config derives from _FAKE_OPTIONS: Default at max strength plus the
# rounded ELO ladder within [1400, 1800]. Identities are generated, so the seeded
# ladder is recognized by its labels -- which is the point of the projection: the
# rung means 1400 because it stores 1400, not because something named it that.
_SEEDED_LABELS = {"Default (Unlimited)", "1400 ELO", "1600 ELO", "1800 ELO"}


def _labels_to_ids(profiles):
    """Map each profile's label to its id, for addressing a seeded rung."""
    return {p["label"]: p["id"] for p in profiles}


def _profile_ids(client, engine=None):
    """Return the engine's ``{label: id}`` map as the profiles endpoint reports it."""
    engine = engine or PROFILES_ENGINE
    data = client.get(f"/api/engines/{engine}/profiles").get_json()
    return _labels_to_ids(data["profiles"])


@pytest.fixture
def profile_paths(tmp_path, monkeypatch):
    """Isolate the writable config dir and mock the engine probe.

    The endpoints resolve the writable file under ``CONFIG_DIR/engines`` and,
    for editable engines, probe the binary for its options. ``CONFIG_DIR`` is
    pointed at a temp dir (no /opt writes), and the probe boundary is mocked so
    the schema/seed are deterministic and offline: ``get_engine_path`` reports a
    binary only for ``PROFILES_ENGINE`` (everything else is "not installed" ->
    not editable), and ``probe_options`` returns the fake option set. Yields the
    writable config path so tests can inspect what was seeded/written.
    """
    config_dir = tmp_path / "config"
    (config_dir / "engines").mkdir(parents=True)

    monkeypatch.setattr(webapp, "CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(
        webapp.uci_schema,
        "get_engine_path",
        lambda name: f"/fake/bin/{name}" if name == PROFILES_ENGINE else None,
    )
    monkeypatch.setattr(webapp.uci_schema, "probe_options", lambda _path: _FAKE_OPTIONS)
    return config_dir / "engines" / f"{PROFILES_ENGINE}.uci"


@pytest.mark.usefixtures("profile_paths")
def test_get_profiles_returns_schema_and_seeded_profiles(client):
    """GET profiles returns the schema and the ladder as id/name/label rows.

    Why this exists: the editor cannot render without the schema, and it now
    addresses a profile by its generated ``id`` while showing the ``label``
    projected from the values. Keeping the three apart is what lets a profile be
    renamed or relabelled without stranding the settings that reference it.

    How a regression manifests: the schema or the ladder is missing (a break in
    the probe->schema or probe->seed wiring), an id carries display text again, or
    a seeded rung arrives with a user ``name`` it was never given.
    """
    resp = client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")
    assert resp.status_code == 200
    data = resp.get_json()

    assert data["editable"] is True
    assert data["schema"] and isinstance(data["schema"], list)
    labels = _labels_to_ids(data["profiles"])
    assert set(labels) == _SEEDED_LABELS
    assert labels["Default (Unlimited)"] == "Default"
    # Seeded rungs carry no user name, and their ids say nothing about strength.
    assert all(p["name"] == "" for p in data["profiles"])
    assert all(p["id"].startswith("Profile-") for p in data["profiles"] if p["id"] != "Default")
    rung = next(p for p in data["profiles"] if p["label"] == "1600 ELO")
    # Section-local values only -- no inherited Threads from [DEFAULT]; the rung
    # both sets the target Elo and enables the limit (else the engine ignores it).
    assert rung["values"] == {"UCI_LimitStrength": "true", "UCI_Elo": "1600"}
    assert "Threads" not in rung["values"]


@pytest.mark.usefixtures("profile_paths")
def test_get_profiles_non_editable_engine_hides_editor(client):
    """A non-probeable engine reports editable=false with empty schema/profiles.

    The Settings UI uses editable to decide whether to show the editor at all;
    if this regressed to true the UI would render an empty, broken editor. The
    fixture's mock reports no binary for SYSTEM_ENGINE, so probing raises and the
    endpoint must degrade to editable=false.
    """
    resp = client.get(f"/api/engines/{SYSTEM_ENGINE}/profiles")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["editable"] is False
    assert data["schema"] == []
    assert data["profiles"] == []


@pytest.mark.usefixtures("profile_paths")
def test_creating_a_profile_mints_its_id_and_keeps_the_ladder(client):
    """POST /profiles creates a profile under a server-generated id.

    Why this exists: a new profile has no identity yet, and letting the client
    choose one would race every other client for uniqueness within the file. The
    server mints it and reports it back, which is also what lets a profile be
    created without being named. The seeded ladder must survive, since the file is
    not replaced by the one new section.

    How a regression manifests: the response carries no id (the editor cannot
    select what it just created), the name is used as the identity again, or the
    ladder is lost.
    """
    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=json.dumps(
            {
                "values": {"Name": "Tactical", "Description": "Sharp", "OwnAttack": 140},
            }
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    created = body["id"]
    assert created.startswith("Profile-")

    data = client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()
    by_id = {p["id"]: p for p in data["profiles"]}
    assert set(_labels_to_ids(data["profiles"])) == _SEEDED_LABELS | {"Tactical"}
    assert by_id[created]["name"] == "Tactical"
    assert by_id[created]["label"] == "Tactical"
    assert by_id[created]["values"] == {
        "Name": "Tactical",
        "Description": "Sharp",
        "OwnAttack": "140",
    }


@pytest.mark.usefixtures("profile_paths")
def test_a_created_profile_gets_an_id_of_its_own(client):
    """Two creations with identical values are two profiles, not one.

    Why this exists: ids are generated per creation, so nothing about a profile's
    content can make it collide with an existing one -- which is what makes
    "editing Default forks a new profile" safe to repeat.

    How a regression manifests: the second creation returns the first id and
    overwrites it, so one of the two profiles the user made silently disappears.
    """
    payload = json.dumps({"values": {"OwnAttack": 140}})
    first = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=payload,
        content_type="application/json",
    ).get_json()
    second = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=payload,
        content_type="application/json",
    ).get_json()

    assert first["id"] != second["id"]
    ids = {p["id"] for p in second["profiles"]}
    assert {first["id"], second["id"]} <= ids


@pytest.mark.usefixtures("profile_paths")
def test_creating_a_profile_rejects_an_out_of_range_value(client):
    """A creation carrying an invalid value writes nothing.

    Why this exists: engines apply out-of-range values verbatim rather than
    clamping, so the server is the only guard. How a regression manifests: the
    profile is created with the bad value and the engine plays wrong with no error.
    """
    before = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }

    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=json.dumps({"values": {"UCI_Elo": 99999}}),
        content_type="application/json",
    )

    assert resp.status_code == 400
    assert "UCI_Elo" in resp.get_json()["error"]
    after = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert after == before


@pytest.mark.usefixtures("profile_paths")
def test_saving_an_out_of_range_value_leaves_the_profile_untouched(client):
    """An out-of-range value is rejected with 400 and nothing is written.

    The engine does not clamp, so the server is the only guard; the error message
    names the offending parameter for the UI. How a regression manifests: the
    edited profile now holds an Elo outside the range the binary advertised, and
    the engine plays wrong with no error at any layer.
    """
    target = _profile_ids(client)["1600 ELO"]

    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/{target}",
        data=json.dumps({"values": {"UCI_Elo": 99999}}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["success"] is False
    assert "UCI_Elo" in body["error"]

    after = {
        p["id"]: p["values"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert after[target] == {"UCI_LimitStrength": "true", "UCI_Elo": "1600"}


@pytest.mark.usefixtures("profile_paths")
def test_saving_to_an_unknown_id_is_not_a_creation(client):
    """A save addressed to an id that does not exist is a 404, not a new profile.

    Why this exists: identities are minted by the server, so the only way a
    section header can appear is through the creation endpoint. Letting a save
    create one is how a client-supplied string became a header -- the route that
    produced profiles no endpoint could address afterwards.

    How a regression manifests: 200 and a new section named after whatever the
    client put in the path.
    """
    before = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }

    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/Profile-ffffff",
        data=json.dumps({"values": {"OwnAttack": 120}}),
        content_type="application/json",
    )

    assert resp.status_code == 404
    assert resp.get_json()["error"] == "Profile not found"
    after = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert after == before


@pytest.mark.usefixtures("profile_paths")
def test_put_rejects_overwrite_of_default_profile(client):
    """POST to the seeded Default profile is rejected; Default values stay intact.

    Why: editing Default (e.g. Maia WeightsFile) and saving over it would leave a
    section that still claims to be Default but is no longer the seeded default --
    and Default is the strength every unconfigured slot falls back to. The editor
    forks a new profile instead; the API enforces the same. How regression shows:
    Default's values change after POST.
    """
    before = {
        p["id"]: p["values"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/Default",
        data=json.dumps({"values": {"UCI_LimitStrength": True, "UCI_Elo": 1500}}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["success"] is False
    assert "Default" in body["error"]

    after = {
        p["id"]: p["values"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert after["Default"] == before["Default"]


@pytest.mark.usefixtures("profile_paths")
def test_put_rejects_case_variant_of_default_profile(client):
    """POST to 'default' is rejected the same as Default (case-insensitive).

    Why: ConfigParser would create a twin section. How regression shows: 200 and
    a second profile named 'default' beside Default.
    """
    client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")
    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/default",
        data=json.dumps({"values": {"UCI_LimitStrength": True, "UCI_Elo": 1500}}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert "Default" in resp.get_json()["error"]
    ids = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert "default" not in ids


@pytest.mark.usefixtures("profile_paths")
def test_delete_rejects_seeded_default_profile(client):
    """DELETE of the seeded Default profile is rejected with 400.

    Why: Default is the strength anchor for the Elo picker. How regression shows:
    Default disappears from /levels after a delete call.
    """
    client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")
    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/Default/delete")
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["success"] is False
    assert "Default" in body["error"]

    ids = {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }
    assert "Default" in ids


def test_reset_profiles_reseeds_ladder_from_probe(client, profile_paths):
    """POST /profiles/reset wipes the writable .uci and seeds a fresh ladder.

    Why: a stuck Default-only file (or deleted Elo sections) never self-heals
    because seed_config is create-if-absent. Reset is the operator escape hatch.
    How regression shows: reset returns success but profiles stay Default-only,
    or custom sections survive.
    """
    config = profile_paths
    # Seed, then corrupt to Default-only (the stuck state).
    client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")
    config.write_text(
        "[DEFAULT]\nThreads = 1\n\n[Default]\nUCI_LimitStrength = false\n",
        encoding="utf-8",
    )
    assert {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    } == {"Default"}

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/reset")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    assert set(_labels_to_ids(body["profiles"])) == _SEEDED_LABELS


@pytest.mark.usefixtures("profile_paths")
def test_reset_profiles_non_editable_engine_returns_404(client):
    """Reset against a non-probeable engine is rejected with 404."""
    resp = client.post(f"/api/engines/{SYSTEM_ENGINE}/profiles/reset")
    assert resp.status_code == 404


def _write_legacy_case_twins(config):
    """Write a config whose sections are legacy names, two differing only by case.

    Case twins can only arise from configs written before identities were
    generated (``[Attacker]`` and ``[attacker]`` were both reachable when the name
    was the identity), so the reconcile path has to be exercised against that
    shape rather than against a freshly seeded file.
    """
    config.write_text(
        "[DEFAULT]\nThreads = 1\n\n"
        "[Default]\nUCI_LimitStrength = false\n\n"
        "[Attacker]\nUCI_LimitStrength = true\nUCI_Elo = 1400\n\n"
        "[attacker]\nUCI_LimitStrength = true\nUCI_Elo = 1600\n",
        encoding="utf-8",
    )


def test_uci_schema_reports_case_collisions(client, profile_paths):
    """GET uci-schema includes case_collisions when twin sections exist.

    Why: the editor needs the list to show the reconcile banner. How regression
    shows: case_collisions missing or empty while both Attacker/attacker exist.
    """
    _write_legacy_case_twins(profile_paths)
    resp = client.get(f"/api/engines/{PROFILES_ENGINE}/uci-schema")
    assert resp.status_code == 200
    body = resp.get_json()
    assert any(set(g) == {"Attacker", "attacker"} for g in body["case_collisions"])


def test_reconcile_case_keeps_chosen_spelling(client, profile_paths):
    """POST reconcile-case keeps one twin and drops the other.

    Why: operator escape hatch for silent overwrite of case duplicates.
    How regression shows: both spellings remain after reconcile.
    """
    _write_legacy_case_twins(profile_paths)
    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/reconcile-case",
        data=json.dumps({"keep": "Attacker"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    assert body["removed"] == ["attacker"]
    ids = {p["id"] for p in body["profiles"]}
    assert "Attacker" in ids
    assert "attacker" not in ids
    assert body["case_collisions"] == []


@pytest.mark.usefixtures("profile_paths")
def test_save_non_editable_engine_returns_404(client):
    """Saving against a non-probeable engine is rejected with 404.

    Only installed/probeable engines accept profile writes, so an uninstalled
    engine cannot have a .uci synthesized through this endpoint. The fixture's
    mock reports no binary for SYSTEM_ENGINE, so the probe raises -> 404.
    """
    resp = client.post(
        f"/api/engines/{SYSTEM_ENGINE}/profiles/Foo",
        data=json.dumps({"values": {}}),
        content_type="application/json",
    )
    assert resp.status_code == 404


@pytest.mark.usefixtures("profile_paths")
def test_delete_removes_profile(client):
    """DELETE removes an existing (seeded) profile; a second delete reports 404.

    Deletion operates on the writable config directly and does not probe, so the
    config must be seeded first (via a GET). Asserts the removal is reflected in a
    subsequent GET, then that deleting it again is a 404 rather than a false
    success.
    """
    # Seed the config so there are real sections to delete.
    target = _profile_ids(client)["1600 ELO"]

    first = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/{target}/delete")
    assert first.status_code == 200
    assert first.get_json()["success"] is True

    assert target not in {
        p["id"]
        for p in client.get(f"/api/engines/{PROFILES_ENGINE}/profiles").get_json()["profiles"]
    }

    again = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/{target}/delete")
    assert again.status_code == 404


@pytest.mark.usefixtures("profile_paths")
def test_a_slash_in_a_profiles_name_never_reaches_the_section_header(client):
    """A name containing a slash is stored as metadata, not as a section header.

    Why this test exists: the name used to be the section header and the REST path
    segment at once, and ``[a/b]`` is a perfectly good INI header -- but no route
    matches ``/profiles/a/b`` (Flask's default string converter excludes ``/``),
    so such a profile was listed in the editor with Save and Delete buttons that
    could never reach it, and the only way out was editing the file by hand. The
    fix is structural: the header is a server-minted id and the name is a value
    inside the section, so a slash is now merely a character in a label.

    How a regression manifests: the created profile's id is the submitted name
    again, and the second half of this test shows what that costs -- the request
    to address it does not even reach the handler.
    """
    created = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=json.dumps({"values": {"Name": "a/b", "OwnAttack": 120}}),
        content_type="application/json",
    ).get_json()

    assert created["id"].startswith("Profile-")
    by_id = {p["id"]: p for p in created["profiles"]}
    assert by_id[created["id"]]["name"] == "a/b"
    # Addressable by its id, which is the whole point of minting one.
    saved = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/{created['id']}",
        data=json.dumps({"values": {"OwnAttack": 130}}),
        content_type="application/json",
    )
    assert saved.status_code == 200

    # And a slash in the path still matches no profile route, which is why it must
    # never become an identity. Both the raw and the percent-encoded spelling are
    # decoded to the same path.
    for segment in ("a/b", "a%2Fb"):
        unreachable = client.post(
            f"/api/engines/{PROFILES_ENGINE}/profiles/{segment}",
            data=json.dumps({"values": {}}),
            content_type="application/json",
        )
        assert unreachable.status_code in (404, 405)


@pytest.fixture
def player_settings(tmp_path, monkeypatch):
    """Isolate ``centaur.ini`` so the profile-reference repair is observable.

    The repair reads and writes the real settings store, which defaults to
    ``/opt``. Pointing it at a temp file (and clearing the parsed-defaults cache
    the class memoises per path) lets a test bind a player slot to a profile and
    then assert what the mutation did to that binding. Returns a
    ``(bind, stored)`` pair over that file.
    """
    from universalchess.board.settings import Settings

    config = tmp_path / "settings" / "centaur.ini"
    config.parent.mkdir(parents=True)
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(Settings, "configfile", str(config))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "settings" / "absent.ini"))
    Settings._defaults_cache.clear()

    def bind(section, engine, profile):
        Settings.write(section, "engine", engine)
        Settings.write(section, "elo", profile)

    def stored(section, key):
        return Settings.read(section, key, "")

    return bind, stored


@pytest.mark.usefixtures("profile_paths")
def test_deleting_a_profile_repoints_the_slots_that_used_it(client, player_settings):
    """Deleting a profile moves the slots referencing it onto Default.

    Why this test exists: a player slot's ``elo`` names a .uci section, and
    nothing enforced that reference. Deleting the section left the slot naming a
    section that no longer existed, and _load_uci_options silently fell back to
    the engine-wide [DEFAULT] at game start -- so the board played at a strength
    nobody chose with no error at any layer.

    How the regression manifests: the slot still stores "1600 ELO" after the
    delete, and ``repointed`` is empty, so the UI cannot tell the user either.
    """
    bind, stored = player_settings
    ids = _profile_ids(client)
    deleted, kept = ids["1600 ELO"], ids["1400 ELO"]
    bind("PlayerTwo", PROFILES_ENGINE, deleted)
    bind("PlayerOne", PROFILES_ENGINE, kept)

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/{deleted}/delete")

    assert resp.status_code == 200
    assert resp.get_json()["repointed"] == [
        {"setting": "PlayerTwo.elo", "from": deleted, "to": "Default"}
    ]
    assert stored("PlayerTwo", "elo") == "Default"
    # The other slot's profile survived the delete, so its reference must not move.
    assert stored("PlayerOne", "elo") == kept


@pytest.mark.usefixtures("profile_paths")
def test_deleting_a_profile_leaves_another_engines_slot_alone(client, player_settings):
    """A slot on a different engine is untouched by this engine's delete.

    Why: profile names are only unique within an engine, so a repair that ignored
    the stored engine would repoint an unrelated slot. How the regression shows:
    the other engine's slot drops to Default even though its own .uci never
    changed.
    """
    bind, stored = player_settings
    deleted = _profile_ids(client)["1600 ELO"]
    # The other engine's slot happens to name the same id, which is possible
    # because ids are unique only within an engine's own config.
    bind("PlayerTwo", SYSTEM_ENGINE, deleted)

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/{deleted}/delete")

    assert resp.status_code == 200
    assert resp.get_json()["repointed"] == []
    assert stored("PlayerTwo", "elo") == deleted


@pytest.mark.usefixtures("profile_paths")
def test_naming_a_profile_moves_no_reference(client, player_settings):
    """Renaming a profile is an ordinary edit: nothing that referenced it moves.

    Why this test exists: the reason a rename used to strand the settings that
    referenced a profile is that the name *was* the reference. Now the name is a
    value in the section and the id is the identity, so there is no rename
    endpoint and nothing to repair -- the slot keeps playing the same profile
    under its new label.

    How a regression manifests: the identity follows the name again, so the stored
    reference either changes or dangles, and the slot's strength moves without the
    user touching it.
    """
    bind, stored = player_settings
    renamed = _profile_ids(client)["1600 ELO"]
    bind("PlayerTwo", PROFILES_ENGINE, renamed)

    resp = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles/{renamed}",
        data=json.dumps(
            {
                "values": {"Name": "Club Player", "UCI_LimitStrength": True, "UCI_Elo": 1800},
            }
        ),
        content_type="application/json",
    )

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["id"] == renamed
    by_id = {p["id"]: p for p in body["profiles"]}
    # The name is what changed; the label follows it and the id does not move.
    assert by_id[renamed]["name"] == "Club Player"
    assert by_id[renamed]["label"] == "Club Player"
    assert stored("PlayerTwo", "elo") == renamed


@pytest.mark.usefixtures("profile_paths")
def test_resetting_profiles_repoints_slots_on_discarded_profiles(client, player_settings):
    """Reset repoints slots whose custom profile it discarded, and only those.

    Why: reset deletes the writable .uci and re-derives the ladder from a fresh
    probe, so every custom profile is gone -- it dangled every reference to one.
    How the regression shows: the slot on the custom profile still names it after
    the reset (silent [DEFAULT] fallback at game start), or the slot on a
    re-derived rung is needlessly reset to Default.
    """
    bind, stored = player_settings
    custom = client.post(
        f"/api/engines/{PROFILES_ENGINE}/profiles",
        data=json.dumps({"values": {"Name": "Tactical", "OwnAttack": 140}}),
        content_type="application/json",
    ).get_json()["id"]
    # A legacy reference by name: reset re-derives the ladder under new ids, so a
    # reference to a rung can only survive if it is one the old config also named.
    bind("PlayerTwo", PROFILES_ENGINE, custom)
    bind("PlayerOne", PROFILES_ENGINE, "Default")

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/reset")

    assert resp.status_code == 200
    body = resp.get_json()
    assert custom not in {p["id"] for p in body["profiles"]}
    assert body["repointed"] == [{"setting": "PlayerTwo.elo", "from": custom, "to": "Default"}]
    assert stored("PlayerTwo", "elo") == "Default"
    # Default is re-derived by the reset, so that reference still resolves.
    assert stored("PlayerOne", "elo") == "Default"


@pytest.mark.usefixtures("profile_paths")
def test_levels_endpoint_seeds_and_returns_labeled_sections(client):
    """GET /levels seeds the config and returns {value,label} rows for the picker.

    The picker (web and on-device) reads this. It must probe/seed on first use and
    return the derived ladder with Default first. ``value`` is the profile id
    written into the player's settings; ``label`` is projected from the profile's
    values, so this engine's uncapped Default reads "Default (Unlimited)" while
    the stored value stays "Default".

    How a regression manifests: only the single Default row comes back (seeding
    stopped), or ``value`` carries the label -- which would store display text as
    the strength and strand it on the next edit.
    """
    resp = client.get(f"/api/engines/{PROFILES_ENGINE}/levels")
    assert resp.status_code == 200
    levels = resp.get_json()
    assert levels[0] == {"value": "Default", "label": "Default (Unlimited)"}
    assert {level["label"] for level in levels} == _SEEDED_LABELS
    assert all(
        level["value"] == "Default" or level["value"].startswith("Profile-") for level in levels
    )


@pytest.mark.usefixtures("profile_paths")
def test_levels_endpoint_falls_back_to_default_when_not_probeable(client):
    """A non-probeable engine yields a single Default row rather than an error.

    The picker must always offer at least Default; if probing fails (engine not
    installed) the endpoint degrades gracefully instead of 500-ing. With no
    config there is no cap signal, so Default keeps its name (not "Unlimited").
    """
    resp = client.get(f"/api/engines/{SYSTEM_ENGINE}/levels")
    assert resp.status_code == 200
    assert resp.get_json() == [{"value": "Default", "label": "Default"}]


# ---------------------------------------------------------------------------
# Reporting an engine that installed but will not start
#
# Why this section exists
# -----------------------
# A user reported CT800 showing a green "Installed" badge on its card and
# "This engine cannot be configured because it is not installed" in the profile
# editor, on the same page load. Both were produced by the code as written: the
# card asks only whether the binary exists and is executable, while the editor
# tries to launch it. Neither statement is useful, and the contradiction made the
# report undiagnosable remotely -- the actual launch error existed only in the
# board's journal.
#
# The fix keeps the engines list free of probes (it renders every catalog engine
# at once) by deriving readiness from the seeded .uci already on disk, and makes
# the editor say what actually failed. These tests pin both.
# ---------------------------------------------------------------------------


def _probe_failure(reason_code):
    """Return a probe_options stand-in that fails the way a dead binary does."""

    def failing_probe(_path):
        raise webapp.uci_schema.EngineProbeError("could not launch", reason_code=reason_code)

    return failing_probe


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_all_engines_reports_profiles_not_ready_without_launching_anything(client, monkeypatch):
    """An installed engine with no seeded .uci reports profiles_ready false.

    Why this test exists: this is the CT800 card. The binary is present and
    executable, so `installed` is true and always will be -- the card needs a
    second, independent field to stop claiming the engine is ready. It must come
    from disk: the list renders every catalog engine, so probing here would spawn
    one process per card.

    How a regression manifests: if readiness were derived from `installed`,
    profiles_ready is true for an engine with no ladder and the card is back to
    contradicting the editor. If it were derived from a probe, the assertion
    below that probe_options was never called fails -- and on a real board the
    engines page would launch every installed engine at once.
    """
    probe_calls = []
    monkeypatch.setattr(
        webapp.uci_schema,
        "probe_options",
        lambda path: probe_calls.append(path) or _FAKE_OPTIONS,
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, name: name == PROFILES_ENGINE,
    )

    resp = client.get("/api/engines/all")

    assert resp.status_code == 200
    by_name = {e["name"]: e for e in json.loads(resp.data)}
    assert by_name[PROFILES_ENGINE]["installed"] is True
    assert by_name[PROFILES_ENGINE]["profiles_ready"] is False
    assert probe_calls == [], "the engines list must not launch engines"


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_all_engines_reports_profiles_ready_once_the_ladder_is_seeded(client, monkeypatch):
    """A seeded engine reports profiles_ready true and no failure.

    Why this test exists: the negative case above is only meaningful paired with
    this one. A readiness check that is too strict would flag every healthy
    engine, which is a louder bug than the one being fixed.

    How a regression manifests: profiles_ready is false for an engine with a
    full ladder on disk, so every card grows a warning badge.
    """
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, name: name == PROFILES_ENGINE,
    )
    # Seeding happens through the editor's first GET, which probes via the fixture.
    client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")

    resp = client.get("/api/engines/all")

    by_name = {e["name"]: e for e in json.loads(resp.data)}
    assert by_name[PROFILES_ENGINE]["profiles_ready"] is True
    assert by_name[PROFILES_ENGINE]["last_failure"] is None


@pytest.mark.usefixtures("profile_paths")
def test_all_engines_surfaces_the_recorded_failure_reason(client, monkeypatch, failure_store):
    """A recorded initialize failure reaches the card as phase plus reason.

    Why this test exists: "profiles unavailable" alone still leaves the user with
    no next step. The reason code is what distinguishes a binary built for the
    wrong architecture (rebuild) from a crash at startup (reinstall), and it is
    the one fact a screenshot can carry back to a maintainer.

    How a regression manifests: last_failure stays null even though the store
    holds a record, so the card can only report that something is wrong.
    """
    from universalchess.services.engine_failure_record import PHASE_INITIALIZE

    failure_store.record_failure(
        PROFILES_ENGINE,
        phase=PHASE_INITIALIZE,
        reason_code="incompatible_binary",
        detail="OSError ENOEXEC",
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, name: name == PROFILES_ENGINE,
    )

    resp = client.get("/api/engines/all")

    entry = {e["name"]: e for e in json.loads(resp.data)}[PROFILES_ENGINE]
    assert entry["last_failure"] == {
        "phase": PHASE_INITIALIZE,
        "reason_code": "incompatible_binary",
        "detail": "OSError ENOEXEC",
        "failed_at": failure_store.get(PROFILES_ENGINE).failed_at,
        "dismissed": False,
    }


@pytest.mark.usefixtures("profile_paths")
def test_dismissing_a_failure_hides_the_notice_but_not_the_badge(
    client, monkeypatch, failure_store
):
    """Dismissal acknowledges the notice; the engine is still reported unready.

    Why this test exists: dismissal must not be mistaken for a fix. The notice is
    a message about an event and can be acknowledged; profiles_ready describes
    the engine's current state and is derived from disk, so it has to survive.
    Letting dismissal flip the badge back to a healthy "Installed" would recreate
    the exact false claim this whole change removes.

    How a regression manifests: profiles_ready is true after dismissing, and the
    card says the engine is fine while its Elo menu is still empty.
    """
    from universalchess.services.engine_failure_record import PHASE_INITIALIZE

    failure_store.record_failure(
        PROFILES_ENGINE, phase=PHASE_INITIALIZE, reason_code="incompatible_binary"
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, name: name == PROFILES_ENGINE,
    )

    dismiss = client.post(f"/api/engines/{PROFILES_ENGINE}/failure/dismiss")

    assert dismiss.status_code == 200
    assert dismiss.get_json()["success"] is True
    entry = {e["name"]: e for e in json.loads(client.get("/api/engines/all").data)}[PROFILES_ENGINE]
    assert entry["last_failure"]["dismissed"] is True
    assert entry["profiles_ready"] is False


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_dismissing_an_unknown_engine_is_rejected(client):
    """Dismiss validates the engine name instead of writing an arbitrary record.

    Why this test exists: the engine name arrives from the URL. An endpoint that
    recorded a dismissal for any string would let a caller grow the store without
    bound, and would mask a genuine client bug that sends the wrong name.

    How a regression manifests: the endpoint answers 200 for a name that is in
    neither the catalog nor the custom-engine store.
    """
    resp = client.post("/api/engines/not-a-real-engine/failure/dismiss")

    assert resp.status_code == 404


@pytest.mark.usefixtures("profile_paths")
def test_all_engines_response_carries_no_filesystem_paths(client, monkeypatch, failure_store):
    """The failure payload exposes codes only, never engine paths.

    Why this test exists: the reason travels from an exception raised while
    launching a binary, and the obvious "helpful" implementation attaches the
    exception's text -- which contains the absolute path of the engine. That is
    the stack-trace exposure class of finding, and it is easiest to reintroduce
    exactly here, at the boundary where the record becomes a response.

    How a regression manifests: the engines directory appears in the JSON body.
    """
    from universalchess.services.engine_failure_record import PHASE_INITIALIZE

    failure_store.record_failure(
        PROFILES_ENGINE, phase=PHASE_INITIALIZE, reason_code="incompatible_binary"
    )
    monkeypatch.setattr(
        "universalchess.managers.engine_manager.EngineManager.is_installed",
        lambda _self, name: name == PROFILES_ENGINE,
    )

    resp = client.get("/api/engines/all")

    assert "/opt/universalchess/engines" not in resp.get_data(as_text=True)


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_get_profiles_distinguishes_a_dead_binary_from_a_missing_one(client, monkeypatch):
    """The editor reports why it cannot configure the engine, not a false claim.

    Why this test exists: today both "no binary" and "binary will not launch"
    render the same sentence -- "not installed" -- which is untrue in the second
    case and is the half of the contradiction the user saw. The reason code lets
    the editor pick the truthful message without probing anything extra.

    How a regression manifests: unavailable_reason is absent or is
    "binary_missing" for an engine whose binary is present, and the editor goes
    back to telling the user to install something already installed.
    """
    monkeypatch.setattr(webapp.uci_schema, "probe_options", _probe_failure("incompatible_binary"))

    resp = client.get(f"/api/engines/{PROFILES_ENGINE}/profiles")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["editable"] is False
    assert body["unavailable_reason"] == "incompatible_binary"


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_get_profiles_reports_binary_missing_for_an_uninstalled_engine(client):
    """A genuinely absent binary still reports binary_missing.

    Why this test exists: the truthful-message change must not overcorrect. An
    engine that really is not installed has to keep saying so, or the install
    prompt disappears for the case where installing is the fix.

    How a regression manifests: unavailable_reason reports a launch failure for
    an engine that was never installed, and the editor suggests a rebuild
    instead of an install.
    """
    resp = client.get(f"/api/engines/{SYSTEM_ENGINE}/profiles")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["editable"] is False
    assert body["unavailable_reason"] == "binary_missing"


@pytest.mark.usefixtures("profile_paths", "failure_store")
def test_reset_profiles_reports_409_and_the_reason_when_the_engine_wont_start(client, monkeypatch):
    """Reset against an installed-but-dead engine is 409, not 404.

    Why this test exists: the user in the report clicked Reset repeatedly. It
    answered 404 "Engine is not installed", which is why they kept trying -- the
    response described a state they could see was false. 404 has to stay reserved
    for a missing binary so the client can tell the two apart.

    How a regression manifests: the status stays 404 and the client cannot
    distinguish "install this" from "this install is broken", so Reset keeps
    presenting an action that cannot succeed.
    """
    monkeypatch.setattr(webapp.uci_schema, "probe_options", _probe_failure("crashed_at_startup"))

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/reset")

    assert resp.status_code == 409
    body = resp.get_json()
    assert body["success"] is False
    assert body["reason_code"] == "crashed_at_startup"


@pytest.mark.usefixtures("profile_paths")
def test_failed_reset_records_the_reason_for_the_card(client, monkeypatch, failure_store):
    """A failed reset updates the durable record the engines list reads.

    Why this test exists: Reset is an initialize attempt, and it is the one the
    user performs deliberately after seeing something wrong. If only install-time
    failures were recorded, the card would keep showing a stale reason (or none)
    while the editor shows a fresh one -- the same disagreement in a new place.

    How a regression manifests: the store holds no record after a failed reset,
    so the card shows "profiles unavailable" with no explanation.
    """
    from universalchess.services.engine_failure_record import PHASE_INITIALIZE

    monkeypatch.setattr(webapp.uci_schema, "probe_options", _probe_failure("crashed_at_startup"))

    client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/reset")

    failure = failure_store.get(PROFILES_ENGINE)
    assert failure is not None
    assert (failure.phase, failure.reason_code) == (PHASE_INITIALIZE, "crashed_at_startup")


@pytest.mark.usefixtures("profile_paths")
def test_successful_reset_clears_a_stale_failure(client, failure_store):
    """A reset that succeeds retracts the recorded failure.

    Why this test exists: Reset is the documented repair for a stuck profile
    config. Leaving the record behind would keep warning about an engine the user
    just fixed, which is how warnings become noise.

    How a regression manifests: the store still holds the failure after a
    successful reseed and the card keeps its warning badge indefinitely.
    """
    from universalchess.services.engine_failure_record import PHASE_INITIALIZE

    failure_store.record_failure(
        PROFILES_ENGINE, phase=PHASE_INITIALIZE, reason_code="crashed_at_startup"
    )

    resp = client.post(f"/api/engines/{PROFILES_ENGINE}/profiles/reset")

    assert resp.status_code == 200
    assert failure_store.get(PROFILES_ENGINE) is None
