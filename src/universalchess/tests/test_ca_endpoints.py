"""Tests for TLS trust-anchor download and legacy CA cleanup endpoints.

Guards /ca-install, /ca.pem (leaf download), /cert-cleanup, and /api/tls/legacy.
These bootstrap endpoints are served over HTTP so clients can pin the device
leaf (and remove a retired CA) before HTTPS is available.
"""

import datetime
import importlib
import sys
from pathlib import Path

import pytest

from universalchess.tests.webapp_fixture import make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")
pytest.importorskip("cryptography")

from PIL import Image
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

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
        assert body.count('class="legacy-fingerprint"') == 2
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

    def test_legacy_dismiss(self, client, legacy_record_dir, monkeypatch):
        """An authenticated POST dismiss must persist notice_dismissed.

        Why: the general removal notice is per-device; once the operator has
        cleaned every client it should stop showing. Regression: the flag is
        not written and the notice returns on every page load.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (True, "tester"))
        resp = client.post("/api/tls/legacy/dismiss")
        assert resp.status_code == 200
        assert resp.get_json()["success"] is True
        state = client.get("/api/tls/legacy").get_json()
        assert state["notice_dismissed"] is True

    def test_legacy_dismiss_requires_auth(self, client, legacy_record_dir, monkeypatch):
        """An unauthenticated dismiss must be refused and change nothing.

        Why: dismissal silences the device-wide removal notice for every
        visitor. pi-netkit requires a login for it; unauthenticated, any LAN
        client (or a plain-HTTP attacker) could hide the warning. Regression:
        status 200 and ``notice_dismissed`` flips to true without credentials.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        monkeypatch.setattr(webapp, "verify_webdav_authentication", lambda: (False, None))
        resp = client.post("/api/tls/legacy/dismiss")
        assert resp.status_code == 401
        state = client.get("/api/tls/legacy").get_json()
        assert state["notice_dismissed"] is False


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

    def test_dismiss_is_not_served_over_http(self):
        """No state-changing endpoint may be reachable on the HTTP listener.

        Why: plain HTTP has no integrity (pi-netkit keeps its HTTP routes to
        GETs for this reason). Regression: a ``location`` for the dismiss
        endpoint reappears in the port-80 block.
        """
        assert "/api/tls/legacy/dismiss" not in _http_server_block()
