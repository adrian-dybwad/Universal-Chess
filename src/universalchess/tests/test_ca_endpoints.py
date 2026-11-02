"""Tests for TLS trust-anchor download and legacy CA cleanup endpoints.

Guards /ca-install, /ca.pem (leaf download), /cert-cleanup, and /api/tls/legacy.
These bootstrap endpoints are served over HTTP so clients can pin the device
leaf (and remove a retired CA) before HTTPS is available.
"""

import datetime
import importlib
import json
import sys
from pathlib import Path

import pytest

from universalchess.tests.webapp_fixture import make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")
pytest.importorskip("cryptography")

from PIL import Image
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import universalchess.db.uri as _uri

_uri.get_database_uri = lambda: "sqlite:///:memory:"
_orig_image_open = Image.open
Image.open = lambda *a, **k: Image.new("RGBA", (8, 8))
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
def leaf_cert_dir(tmp_path):
    """Create a temporary self-signed leaf for download endpoint tests."""
    from universalchess.tls.leaf import issue_self_signed_leaf

    ssl_dir = tmp_path / "ssl"
    ssl_dir.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    leaf = issue_self_signed_leaf(key, "dgtcentaur", ("localhost", "127.0.0.1"), now=now)
    (ssl_dir / "server.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    (ssl_dir / "server-key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return tmp_path


@pytest.fixture
def legacy_record_dir(leaf_cert_dir):
    """Leaf layout plus a recorded removed CA for cleanup/banner tests."""
    import json

    ssl_dir = leaf_cert_dir / "ssl"
    (ssl_dir / "legacy-ca-removed.json").write_text(
        json.dumps(
            {
                "common_name": "Universal Chess Test CA",
                "sha256": "a" * 64,
                "sha1": "b" * 40,
                "notice_dismissed": False,
            }
        )
    )
    return leaf_cert_dir


class TestCaInstallPage:
    def test_returns_html(self, client):
        """The install page must return HTML so browsers render it."""
        resp = client.get("/ca-install")
        assert resp.status_code == 200
        assert b"Install Certificate" in resp.data

    def test_contains_platform_tabs(self, client):
        """The page must include platform-specific install instructions."""
        resp = client.get("/ca-install")
        assert b"platform-ios" in resp.data
        assert b"platform-android" in resp.data
        assert b"platform-mac" in resp.data
        assert b"platform-win" in resp.data
        assert b"platform-linux" in resp.data

    def test_contains_universal_chess_branding(self, client):
        """Page must reference Universal Chess, not another product."""
        resp = client.get("/ca-install")
        assert b"Universal Chess" in resp.data

    def test_describes_device_only_trust(self, client):
        """Copy must say the cert covers only this board (not a general CA)."""
        resp = client.get("/ca-install")
        assert b"only this board" in resp.data.lower() or b"only this board" in resp.data

    def test_windows_download_is_crt_not_pem(self, client):
        """Windows Certificate Manager associates .crt/.cer, not .pem."""
        resp = client.get("/ca-install")
        html = resp.data.decode()
        start = html.find('id="platform-win"')
        end = html.find('id="platform-linux"')
        assert start != -1, "Windows platform section missing"
        assert end != -1 and end > start, "Linux section must follow Windows"
        win_section = html[start:end]
        assert "UniversalChess.crt" in win_section
        assert "format=der" in win_section
        assert "UniversalChess.pem" not in win_section
        assert "UniversalChess-CA" not in win_section


class TestCaDownload:
    def test_pem_format_default(self, client, leaf_cert_dir, monkeypatch):
        """Default download must return PEM of the leaf with correct MIME type."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        resp = client.get("/ca.pem")
        assert resp.status_code == 200
        assert b"BEGIN CERTIFICATE" in resp.data
        assert resp.content_type == "application/x-pem-file"
        assert "UniversalChess.pem" in resp.headers.get("Content-Disposition", "")

    def test_der_format(self, client, leaf_cert_dir, monkeypatch):
        """DER format download must return binary cert named .crt."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        resp = client.get("/ca.pem?format=der")
        assert resp.status_code == 200
        assert resp.content_type == "application/x-x509-ca-cert"
        assert b"BEGIN CERTIFICATE" not in resp.data
        assert "UniversalChess.crt" in resp.headers.get("Content-Disposition", "")

    def test_mobileconfig_format(self, client, leaf_cert_dir, monkeypatch):
        """Mobileconfig download must return Apple profile XML for the leaf."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        resp = client.get("/ca.pem?format=mobileconfig")
        assert resp.status_code == 200
        assert resp.content_type == "application/x-apple-aspen-config"
        assert b"com.universalchess" in resp.data
        assert b"UniversalChess-CA" not in resp.data

    def test_404_when_no_cert(self, client, tmp_path, monkeypatch):
        """When no leaf exists (TLS not configured), return 404."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(tmp_path))
        resp = client.get("/ca.pem")
        assert resp.status_code == 404

    def test_qr_format(self, client, leaf_cert_dir, monkeypatch):
        """?qr=1 serves an SVG QR code pointing at this board's own /ca.pem."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        pytest.importorskip("segno")

        resp = client.get("/ca.pem?qr=1")

        assert resp.status_code == 200
        assert resp.mimetype == "image/svg+xml"
        body = resp.data.decode()
        assert "<svg" in body
        assert "<path" in body


class TestCertCleanupAndLegacyApi:
    def test_cleanup_page_lists_platforms(self, client, legacy_record_dir, monkeypatch):
        """Cleanup page must render per-OS removal guidance for the recorded CA."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        resp = client.get("/cert-cleanup")
        assert resp.status_code == 200
        assert b"Remove the old Universal Chess CA" in resp.data
        assert b"Universal Chess Test CA" in resp.data
        assert b"platform-ios" in resp.data or b'data-platform="ios"' in resp.data

    def test_install_page_danger_copy_states_root_was_deleted(
        self, client, legacy_record_dir, monkeypatch
    ):
        """The trust warning must say the root was deleted and who could misuse it.

        Why: the earlier copy ("anyone who obtained its key can impersonate any
        website") read as an active, open-ended threat. The facts are narrower:
        the upgrade deleted the root and its key from the board, and the key
        was only ever on the board, so misuse needs a copy taken by someone
        with access to the board beforehand. Regression: the deletion or the
        board-access condition is dropped, or the old sentence returns.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = client.get("/ca-install").data.decode()
        danger = body[
            body.index('<div class="banner" data-variant="danger"'):
            body.index('<div class="banner" data-variant="notice"')
        ]
        assert "deleted" in danger
        assert "access to the board" in danger
        assert "anyone who obtained its key" not in body

    def test_install_page_fingerprint_is_in_a_wrapping_block(
        self, client, legacy_record_dir, monkeypatch
    ):
        """Each banner's fingerprint sits in its own wrapping element.

        Why: the 95-character colon-separated SHA-256 has no break points, so
        inline in a sentence it overflowed the banner box. Regression: the
        fingerprint is back inline (no ``legacy-fingerprint`` wrapper), or the
        wrapper's CSS no longer allows breaking anywhere.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = client.get("/ca-install").data.decode()
        wrapped = body.count('<span class="legacy-fingerprint">Fingerprint (SHA-256)')
        assert wrapped > 0
        assert wrapped == body.count("Fingerprint (SHA-256)")
        rule = body[body.index(".legacy-fingerprint {"):]
        rule = rule[: rule.index("}")]
        assert "overflow-wrap: anywhere" in rule

    def test_legacy_api_reports_removed_root(self, client, legacy_record_dir, monkeypatch):
        """GET /api/tls/legacy must expose the removed CA for the warning banner."""
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        resp = client.get("/api/tls/legacy")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["removed"] is True
        assert data["common_name"] == "Universal Chess Test CA"
        assert data["sha256"] == "a" * 64
        assert data["cleanup_path"] == "/cert-cleanup"

BOARD_HOST = "dgtcentaur.local"

# Each state-changing legacy endpoint and the request the oneshot receives.
LEGACY_CHANGE_ENDPOINTS = [
    ("/api/tls/legacy/switch", "end_bridge"),
    ("/api/tls/legacy/switch-back", "resume_bridge"),
    ("/api/tls/legacy/dismiss", "dismiss_notice"),
]


@pytest.fixture
def bridged_board(tmp_path, monkeypatch):
    """A config dir the oneshot has upgraded from the mkcert root (bridge active)."""
    import universalchess.tls as tls
    from universalchess.tests.tls_fixtures import write_legacy_ca

    monkeypatch.setattr(tls.manager.socket, "gethostname", lambda: "dgtcentaur")
    write_legacy_ca(tmp_path / tls.SSL_DIR_NAME)
    tls.ensure_certificates(tmp_path)
    monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(tmp_path))
    return tmp_path


def _request_file(config_dir: Path) -> Path:
    import universalchess.tls as tls

    return config_dir / tls.TLS_REQUEST_FILENAME


class TestLegacyChangeRequests:
    @pytest.mark.parametrize("path,action", LEGACY_CHANGE_ENDPOINTS)
    def test_authenticated_post_queues_the_request_for_the_oneshot(
        self, client, bridged_board, monkeypatch, path, action
    ):
        """An authenticated POST writes the request file and answers 202.

        Why: the TLS state lives in root-owned ssl/, which the web process
        cannot write; dismissing directly failed on a board with a
        PermissionError. The web queues the request and the root oneshot,
        started by the path unit, applies it. Regression: a 500 from a direct
        write, a 200 claiming it is already applied, or the wrong action.
        """
        monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))

        resp = client.post(path)

        assert resp.status_code == 202
        assert resp.get_json() == {"success": True}
        assert json.loads(_request_file(bridged_board).read_text()) == {"action": action}

    @pytest.mark.parametrize("path,action", LEGACY_CHANGE_ENDPOINTS)
    def test_unauthenticated_post_is_refused_and_queues_nothing(
        self, client, bridged_board, monkeypatch, path, action
    ):
        """Without a login each change endpoint returns 401 and writes no request.

        Why: switching changes the certificate every visitor gets, and
        dismissing hides a device-wide security notice; any LAN client could
        do either. Regression: a 2xx status or a request file.
        """
        monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (False, None))

        resp = client.post(path)

        assert resp.status_code == 401
        assert not _request_file(bridged_board).exists()

    def test_state_reports_the_bridge_and_its_readiness_url(self, client, bridged_board):
        """During the bridge, /api/tls/legacy reports it and where to test the new leaf.

        Why: the banner must know the board is bridging (so it never says
        "remove the old root" while removing it would break the board) and
        where the new leaf is served so it can check this browser trusts it.
        Regression: bridge_active missing or false, or no ready_url.
        """
        data = client.get("/api/tls/legacy", headers={"Host": BOARD_HOST}).get_json()

        assert data["bridge_active"] is True
        assert data["ready_url"] == f"https://{BOARD_HOST}:8444/tls-ready"

    def test_state_has_no_readiness_url_after_the_switch(self, client, bridged_board):
        """After the switch, bridge_active is false, ready_url null, and switching back offered.

        Why: the new leaf is then on 443 itself; offering a readiness check
        would show switch controls for a switch that already happened, while a
        device that stopped connecting needs the way back. Regression:
        bridge_active true, a ready_url, or bridge_resumable not true.
        """
        import universalchess.tls as tls

        tls.request_tls_change(bridged_board, tls.TlsChange.END_BRIDGE)
        tls.ensure_certificates(bridged_board)

        data = client.get("/api/tls/legacy", headers={"Host": BOARD_HOST}).get_json()

        assert data["bridge_active"] is False
        assert data["bridge_resumable"] is True
        assert data["ready_url"] is None

    def test_csp_allows_the_readiness_and_probe_origins(self, client, bridged_board):
        """Pages may fetch both the :8443 trust probe and the :8444 readiness check.

        Why: a CSP block fails the fetch exactly like an untrusted
        certificate, so a ready browser would be told to install the
        certificate it already trusts. Regression: either origin missing from
        connect-src.
        """
        resp = client.get("/ca-install", headers={"Host": BOARD_HOST})
        csp = resp.headers["Content-Security-Policy"]
        connect_src = next(d for d in csp.split("; ") if d.startswith("connect-src"))

        assert f"https://{BOARD_HOST}:8443" in connect_src.split()
        assert f"https://{BOARD_HOST}:8444" in connect_src.split()

    @pytest.mark.parametrize(
        "presented,expected",
        [("leaf", "leaf"), ("probe", "probe"), ("other", "unknown"), ("refused", "unknown")],
    )
    def test_served_reports_the_certificate_443_presents(
        self, client, bridged_board, monkeypatch, presented, expected
    ):
        """GET /api/tls/served names the certificate a fresh connection to 443 gets.

        Why: after a switch the page reloaded when the record changed, about
        half a second before nginx served the new certificate, so the reloaded
        page could still get the old one. Only what 443 presents shows the
        switch finished. Regression: the answer follows the record or the
        files (``probe`` mid-bridge whatever 443 presents), a refused or
        unrecognised connection is named as a certificate, or the check
        connects somewhere other than the board's own 443.
        """
        import universalchess.tls as tls
        from cryptography import x509

        ssl_dir = bridged_board / tls.SSL_DIR_NAME

        def der_of(filename):
            pem = (ssl_dir / filename).read_bytes()
            return x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)

        presented_der = {
            "leaf": der_of(tls.SERVER_CERT_FILENAME),
            "probe": der_of(tls.legacy.LEGACY_PROBE_CERT_FILENAME),
            "other": b"not a certificate this board holds",
        }
        connections = []

        def fake_fetch(host, port, *, timeout_seconds):
            connections.append((host, port))
            if presented == "refused":
                raise ConnectionRefusedError
            return presented_der[presented]

        monkeypatch.setattr("universalchess.tls.served.fetch_presented_der", fake_fetch)

        resp = client.get("/api/tls/served", headers={"Host": BOARD_HOST})

        assert resp.status_code == 200
        assert resp.get_json() == {"serving": expected}
        assert connections == [("127.0.0.1", 443)]

    def test_install_page_carries_the_bridge_variants(self, client, bridged_board):
        """During the bridge, /ca-install renders both bridge variants and the readiness URL.

        Why: the install page is the plain-HTTP landing page and must guide
        the same order as the app: install the new certificate, then switch.
        Regression: the bridge variants or the readiness URL missing, so the
        page falls back to "remove the old root" mid-bridge.
        """
        body = client.get("/ca-install", headers={"Host": BOARD_HOST}).data.decode()

        assert 'data-bridge-active="true"' in body
        assert f'data-ready-url="https://{BOARD_HOST}:8444/tls-ready"' in body
        assert 'data-variant="bridge-install"' in body
        assert 'data-variant="bridge-ready"' in body

    def test_install_page_warns_a_trusting_browser_during_the_bridge(self, client, bridged_board):
        """Mid-bridge, /ca-install carries a red warning that says to remove the root after the switch.

        Why: a browser that trusts the old root must always see the red
        warning, and the bridge banner alone never said so. During the bridge
        443 serves the old root's certificate, so the warning must tell the
        user to remove the root after the switch, not now. The probe URL
        must be on the page for the script to run the check. Regression: no
        mid-bridge warning, a warning that says "Remove it now", or an empty
        probe URL, so the check never runs.
        """
        body = client.get("/ca-install", headers={"Host": BOARD_HOST}).data.decode()
        start = body.index('<div class="banner" data-variant="danger-bridge"')
        warning = body[start:body.index("</div>", start)]

        assert "still trusts" in warning
        assert "after the board switches" in warning
        assert "Remove it now" not in warning
        assert f'data-probe-url="https://{BOARD_HOST}:8443/' in body


NGINX_SITE = (
    Path(__file__).resolve().parents[3]
    / "packaging/deb-root/etc/nginx/sites-available/universal-chess-web"
)


def _http_server_block() -> str:
    """Return the text of the ``listen 80`` server block."""
    text = NGINX_SITE.read_text()
    start = text.index("listen 80;")
    return text[start:]


class TestNginxHttpBootstrap:
    """The plain-HTTP listener is the only path a not-yet-trusting browser has.

    Before the device leaf is pinned, every HTTPS request fails, so whatever the
    install page needs must be proxied on port 80 instead of 301'd to HTTPS.
    """

    @pytest.mark.parametrize(
        "path",
        ["/ca-install", "/cert-cleanup", "/ca.pem", "/api/tls/legacy"],
    )
    def test_bootstrap_path_is_proxied_over_http(self, path):
        """Each read-only bootstrap path must be served on port 80.

        Why: ``/api/tls/legacy`` tells the page whether the probe listener is
        up. If it 301s to an untrusted HTTPS origin the fetch fails, the page
        classifies the probe as unavailable, and a browser that still trusts
        the old root sees the generic notice instead of the danger warning.
        ``/cert-cleanup`` is the banner's fix link and fails the same way.
        Regression: the location is missing and the path falls into the
        catch-all 301.
        """
        assert f"location = {path} {{" in _http_server_block()

    @pytest.mark.parametrize("path", [path for path, _action in LEGACY_CHANGE_ENDPOINTS])
    def test_change_endpoints_are_not_served_over_http(self, path):
        """No state-changing endpoint may be reachable on the HTTP listener.

        Why: plain HTTP has no integrity (pi-netkit keeps its HTTP routes to
        GETs for this reason); a switch request over HTTP could be forged by
        anyone on the path. Regression: a ``location`` for the endpoint
        appears in the port-80 block.
        """
        assert path not in _http_server_block()


def _server_block(listen: str) -> str:
    """Return the nginx ``server { ... }`` block whose first listen is ``listen``."""
    for block in NGINX_SITE.read_text().split("\nserver {")[1:]:
        if block.lstrip().startswith(f"listen {listen}"):
            return block
    raise AssertionError(f"no server block listening on {listen}")


TLS_PATH_UNIT = (
    Path(__file__).resolve().parents[3]
    / "packaging/deb-root/etc/systemd/system/universal-chess-tls.path"
)


class TestNginxBridge:
    """nginx serves whichever certificate the oneshot links, and the new leaf on :8444."""

    def test_https_serves_the_linked_certificate(self):
        """Port 443 loads served.pem / served-key.pem, not server.pem directly.

        Why: the oneshot points the served links at the old-root-signed
        certificate during the bridge and at the new leaf afterwards; a
        direct server.pem path skips the bridge and strands browsers that
        trust only the old root. Regression: 443 names server.pem.
        """
        block = _server_block("443 ssl")
        assert "ssl_certificate     /opt/universalchess/config/ssl/served.pem;" in block
        assert "ssl_certificate_key /opt/universalchess/config/ssl/served-key.pem;" in block

    def test_readiness_port_serves_only_the_new_leaf_check(self):
        """Port 8444 serves the new leaf, a 204 on /tls-ready, and 404 elsewhere.

        Why: during the bridge the new leaf is served nowhere else, so this is
        how a browser shows it trusts it before the switch. It must not reach
        the app: it would be a second HTTPS entry with no purpose beyond the
        check. Regression: a different certificate, no 204, or a proxy_pass.
        """
        block = _server_block("8444 ssl")
        assert "ssl_certificate     /opt/universalchess/config/ssl/server.pem;" in block
        assert "ssl_certificate_key /opt/universalchess/config/ssl/server-key.pem;" in block
        assert "location = /tls-ready {" in block
        assert "return 204;" in block
        assert "return 404;" in block
        assert "proxy_pass" not in block


class TestTlsRequestPathUnit:
    def test_request_file_starts_the_oneshot(self):
        """The path unit starts the TLS oneshot while a request file exists.

        Why: the web process cannot run root commands; the request reaches
        the oneshot only through this trigger. PathExists (not PathChanged)
        retriggers if a request arrives while the oneshot runs. Regression:
        switch and dismiss requests are written and never applied.
        """
        text = TLS_PATH_UNIT.read_text()
        assert "PathExists=/opt/universalchess/config/tls-request.json" in text
        assert "Unit=universal-chess-tls.service" in text
