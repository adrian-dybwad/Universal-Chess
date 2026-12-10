# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for TLS trust-anchor download and legacy CA cleanup endpoints.

Guards the install page (the board's root over plain HTTP), /ca.pem (leaf
download), /cert-cleanup, and /api/tls/legacy.
These bootstrap endpoints are served over HTTP so clients can pin the device
leaf (and remove a retired CA) before HTTPS is available.
"""

import datetime
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

from universalchess.tests.webapp_fixture import make_test_client

pytest.importorskip("flask")
pytest.importorskip("sqlalchemy")
pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image

from universalchess import tls
from universalchess.tls import CertManager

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


PLAIN_HTTP = {"X-Forwarded-Proto": "http"}
REACT_SHELL = "<!doctype html><div id=root></div>"


def _install_page(client, host=None):
    """GET the board's root as nginx forwards it from the plain-HTTP listener."""
    headers = dict(PLAIN_HTTP)
    if host:
        headers["Host"] = host
    return client.get("/", headers=headers)


@pytest.fixture
def react_build(tmp_path, monkeypatch):
    """A React build directory holding only the app shell."""
    build = tmp_path / "react"
    build.mkdir()
    (build / "index.html").write_text(REACT_SHELL, encoding="utf-8")
    monkeypatch.setattr(webapp, "get_react_app_dir", lambda: build)
    return build


def _banner(body: str, variant: str) -> str:
    """The markup of the install page's ``variant`` banner, up to its closing tag."""
    start = body.index(f'<div class="banner" data-variant="{variant}"')
    return body[start : body.index("</div>", start)]


@pytest.fixture
def leaf_cert_dir(tmp_path):
    """Create a temporary self-signed leaf for download endpoint tests."""
    from universalchess.tls.leaf import issue_self_signed_leaf

    ssl_dir = tmp_path / "ssl"
    ssl_dir.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.UTC)
    leaf = issue_self_signed_leaf(key, "dgtcentaur", now=now)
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
            }
        )
    )
    return leaf_cert_dir


class TestCaInstallPage:
    def test_returns_html(self, client):
        """The install page must return HTML so browsers render it."""
        resp = _install_page(client)
        assert resp.status_code == 200
        assert b"Install Certificate" in resp.data

    @pytest.mark.usefixtures("react_build")
    @pytest.mark.parametrize("proto", ["https", None], ids=["https", "direct"])
    def test_board_root_is_the_app_unless_reached_over_plain_http(self, client, proto):
        """Over HTTPS, or straight to Flask with no forwarded scheme, the root is the app.

        Why: the install page bootstraps trust, which a browser loading the
        board over HTTPS already has (or has refused by clicking through), and
        a development server reached directly has no certificate at all.
        Failure: the root shows the install page instead of the app shell, and
        the app is unreachable over HTTPS.
        """
        headers = {"X-Forwarded-Proto": proto} if proto else {}
        resp = client.get("/", headers=headers)

        assert resp.status_code == 200
        assert resp.data.decode() == REACT_SHELL

    @pytest.mark.usefixtures("react_build")
    @pytest.mark.parametrize("proto", ["http", "https"])
    def test_ca_install_path_no_longer_serves_the_install_page(self, client, proto):
        """/ca-install is not a second address for the install page on either scheme.

        Why: the page answered at both the plain-HTTP root and /ca-install, and
        over HTTPS too, so the app linked one address while the board showed
        another. Failure: /ca-install renders the install page instead of
        falling through to the app shell like any unknown path.
        """
        resp = client.get("/ca-install", headers={"X-Forwarded-Proto": proto})

        assert resp.data.decode() == REACT_SHELL

    def test_header_shows_the_app_knight_logo(self, client):
        """The header shows the app's knight logo, not the Unicode knight character.

        Why: the page is the first thing a new user sees from the board, and
        the "&#9816;" glyph looked nothing like the app's logo. Failure: the
        image is missing from the header, or the glyph is back.
        """
        body = _install_page(client).data.decode()
        header = body[body.index('<div class="logo">') : body.index("<h1>")]

        assert '<img class="logo-icon" src="/icons/logo-full.png" alt=""' in header
        assert "&#9816;" not in body

    def test_contains_platform_tabs(self, client):
        """The page must include platform-specific install instructions."""
        resp = _install_page(client)
        assert b"platform-ios" in resp.data
        assert b"platform-android" in resp.data
        assert b"platform-mac" in resp.data
        assert b"platform-win" in resp.data
        assert b"platform-linux" in resp.data

    def test_contains_universal_chess_branding(self, client):
        """Page must reference Universal Chess, not another product."""
        resp = _install_page(client)
        assert b"Universal Chess" in resp.data

    def test_names_every_address_the_certificate_is_valid_for(self, client, monkeypatch):
        """The scope line lists the names the certificate covers, and only says what it does.

        Why: the line said what the certificate cannot do ("cannot be used to
        create certificates for other sites"), which leaves the reader to work
        out what it can. Naming its addresses answers that directly, and every
        covered name has to be listed or "only valid for" is untrue. The mDNS
        name, the one a user types, leads.

        Failure: a covered name is missing, the order changes, a name the
        certificate does not cover (such as ``localhost``) is listed, or the
        negative sentence is back.
        """
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "dgt-test"
        )

        body = " ".join(_install_page(client).data.decode().split())

        assert (
            "This certificate is only valid for this board's addresses:"
            " <strong>dgt-test.local, dgt-test</strong>." in body
        )
        assert "cannot be used to create certificates" not in body

    def test_says_what_does_not_work_without_the_certificate(self, client):
        """The card says what an untrusted connection costs, the installable app included.

        Why: the page asked for an install without saying what is lost by
        skipping it, so "go anyway" looked free. Failure: the sentence is
        missing or no longer names the service worker and the app install.
        """
        body = " ".join(_install_page(client).data.decode().split())

        assert (
            "Without it, the browser warns that the connection to the board is not secure"
            " and will not run Universal Chess's service worker, and Chrome and Edge will"
            " not offer to install it as an app (PWA)." in body
        )

    def test_fingerprint_wraps_only_between_bytes(self, client, leaf_cert_dir, monkeypatch):
        """The fingerprint breaks only after a colon, and nothing on the page breaks mid-word.

        Why: ``word-break: break-all`` on the paragraph let the browser split
        the fingerprint anywhere, leaving a lone final character on a line, and
        split the sentence before it mid-word. Failure: ``break-all`` is back,
        or a byte loses its ``<wbr>`` (that colon can no longer wrap) or gains
        one elsewhere.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        display = CertManager(leaf_cert_dir).state().trust_anchor_sha256_display
        body = _install_page(client).data.decode()

        assert "break-all" not in body
        assert f'<code class="fingerprint">{display.replace(":", ":<wbr>")}</code>' in body

    def test_go_button_carries_a_label_for_each_trust_state(self, client):
        """The go button starts neutral and carries the label for every trust result.

        Why: "I've installed it" was a claim the page never checked. The page
        script swaps the label once it knows whether this browser trusts the
        board's certificate; until then, or when it cannot tell, the button
        claims nothing. Failure: a label is missing or worded differently, or
        the button starts out claiming the certificate is installed.
        """
        body = _install_page(client).data.decode()
        start = body.index('<a id="go-link"')
        link = " ".join(body[start : body.index("</a>", start)].split())

        assert 'data-trust="unknown"' in link
        assert 'data-label-unknown="Go to Universal Chess"' in link
        assert 'data-label-installed="Installed — go to Universal Chess"' in link
        assert 'data-label-not-installed="Not installed — go to Universal Chess anyway"' in link
        assert link.endswith("> Go to Universal Chess")

    def test_windows_download_is_crt_not_pem(self, client):
        """Windows Certificate Manager associates .crt/.cer, not .pem."""
        resp = _install_page(client)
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
        assert b"Remove the old certificate from this device" in resp.data
        assert b"Universal Chess Test CA" in resp.data
        assert b"platform-ios" in resp.data or b'data-platform="ios"' in resp.data

    @pytest.mark.parametrize(
        ("proto", "back_href", "back_text", "offers_install"),
        [
            ("https", "/", "Back to the board", False),
            ("http", "/", "Back to install certificate", True),
            (None, "/", "Back to install certificate", True),
        ],
    )
    def test_cleanup_page_offers_the_install_only_over_http(
        self, client, legacy_record_dir, monkeypatch, proto, back_href, back_text, offers_install
    ):
        """Over HTTPS the page leaves out the install step; over HTTP it keeps it.

        Why: after the switch the board's HTTPS port serves only the new
        certificate, so a browser reading the page over HTTPS already trusts
        it, and telling it to install the certificate is wrong. Over plain HTTP
        (the install page's link, or no forwarded scheme at all) the device may
        lack it. Failure: the install line or the link back to the install page
        appears over HTTPS, or disappears over HTTP.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        headers = {"X-Forwarded-Proto": proto} if proto else {}
        body = " ".join(client.get("/cert-cleanup", headers=headers).data.decode().split())

        assert f'<a class="back" href="{back_href}">&larr; {back_text}</a>' in body
        install_line = "If this device does not have the new certificate yet, install it from"
        assert (install_line in body) is offers_install
        assert ("Install the new device certificate" in body) is False

    def test_cleanup_page_explains_the_old_certificate_in_plain_words(
        self, client, legacy_record_dir, monkeypatch
    ):
        """The opening text names the certificate, says the update deleted it, and avoids jargon.

        Why: the page led with "the old Universal Chess CA", a name absent
        from every trust store (the real one is the recorded common name), and
        with "Certificate Authority" and "a CA can vouch for any website",
        the jargon the banners dropped. Failure: the recorded name or the
        deletion sentence is gone from the opening text, or the jargon is back
        in it or in the title. The per-OS steps keep the operating systems'
        own terms, such as the Windows ``Root`` store.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = client.get("/cert-cleanup").data.decode()
        lead_start = body.index('<p class="lead">')
        lead = " ".join(body[lead_start : body.index("</p>", lead_start)].split())

        assert (
            'Before its update, the board used a certificate called "Universal Chess Test CA".'
            " The update deleted it and its key from the board, but devices that installed it"
            " still trust it. Anyone who copied it from the board beforehand could use it to make"
            " fake websites look genuine on those devices. Remove it from every phone and"
            " computer that installed it." in lead
        )
        title = body[body.index("<title>") : body.index("</title>")]
        for jargon in ("Certificate Authority", "a CA", "Old CA", "root"):
            assert jargon not in lead
            assert jargon not in title

    def test_cleanup_page_key_says_what_to_keep_remove_and_review(
        self, client, legacy_record_dir, monkeypatch
    ):
        """A key above the steps names the entry to keep, the one to remove, and what to review.

        Why: a reader running the list steps saw a dozen names (every
        "mkcert root@..." from other devices, the board's new certificate,
        developer certificates) and could not tell which was good or bad.
        Failure: the key does not name the board's new certificate as the
        one to keep or its old one as the one to remove, omits either
        fingerprint the lists print (SHA-1 on macOS and Windows, SHA-256
        elsewhere), the review line
        drops the ask-first caveat for an employer's or school's certificate,
        or a platform tab loses its section for other certificates.
        """
        from universalchess.tls.cleanup import Platform

        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = " ".join(client.get("/cert-cleanup").data.decode().split())
        key_start = body.index('<section class="key"')
        key = body[key_start : body.index("</section>", key_start)]

        assert "<h2>What to look for in the list</h2>" in key
        assert (
            '<li class="keep"><strong>Keep</strong> "dgtcentaur": this board\'s new certificate.'
            " It can vouch only for this board.</li>" in key
        )
        assert (
            '<li class="remove"><strong>Remove</strong> "Universal Chess Test CA": this'
            " board's old certificate." in key
        )
        assert f'<span class="fingerprint">SHA-1 {"B" * 40}</span>' in key
        sha256 = ":".join(["AA"] * 32)
        assert f'<span class="fingerprint">SHA-256 {sha256}</span>' in key
        assert (
            '<li class="review"><strong>Review</strong> every other name. A name starting'
            ' with "mkcert" was made by the mkcert tool on the device named after the "@",'
            " can vouch for any website, and its key is still on that device: remove the ones"
            " you no longer use. Remove any name you do not recognise too, but if one came from"
            " your employer or school, ask them first: work apps or networks may stop"
            " connecting without it.</li>" in key
        )
        assert body.count("<h3>Other certificates you added</h3>") == len(Platform)

    def test_cleanup_page_key_without_a_record_has_no_remove_line(
        self, client, leaf_cert_dir, monkeypatch
    ):
        """A board with no old certificate keeps the keep and review lines only.

        Why: the remove line names the recorded certificate, and a fresh
        board has none. Failure: the key shows a remove line with no name.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        body = client.get("/cert-cleanup").data.decode()
        key_start = body.index('<section class="key"')
        key = body[key_start : body.index("</section>", key_start)]

        assert 'class="keep"' in key
        assert 'class="remove"' not in key
        assert 'class="review"' in key

    def test_cleanup_page_without_a_record_claims_no_deletion(
        self, client, leaf_cert_dir, monkeypatch
    ):
        """A board that never had the old certificate says so instead of reporting a deletion.

        Why: the deletion sentence is only true when the board recorded one.
        Failure: the page tells a fresh board's user the update deleted a
        certificate it never had.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        body = " ".join(client.get("/cert-cleanup").data.decode().split())

        assert "The update deleted it" not in body
        assert (
            "This board has no record of an old certificate. If this device trusts one from"
            " an earlier release, use the steps below to find and remove it." in body
        )

    def test_install_page_carries_the_four_banner_variants(
        self, client, legacy_record_dir, monkeypatch
    ):
        """The install page renders the same four cases as the app's banner, and only those.

        Why: the page is the plain-HTTP landing page and kept its own copy of
        the earlier two-banner logic, so it disagreed with the app. Failure: a
        variant is missing, or an old one (the board-wide notice, or the red
        "remove after the switch" warning) is back.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = _install_page(client).data.decode()

        variants = set(re.findall(r'<div class="banner" data-variant="([a-z-]+)"', body))
        assert variants == {"install", "migrate", "ready-to-switch", "remove-old"}

    def test_install_page_removal_warning_names_the_certificate_in_plain_words(
        self, client, legacy_record_dir, monkeypatch
    ):
        """The red warning names the old certificate and links to the removal steps.

        Why: the earlier copy led with "trusts the old root certificate",
        explained private keys, and showed a fingerprint, and was called
        confusing. The fingerprint is on the removal page. It must still say
        the board deleted the certificate, or a reader can ask why the device
        matters. Failure: the jargon or the fingerprint is back, the name or
        the deletion is gone, or the link does not go to /cert-cleanup.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = _install_page(client).data.decode()
        warning = " ".join(_banner(body, "remove-old").split())

        assert "Remove an old certificate from this device." in warning
        assert '"Universal Chess Test CA"' in warning
        assert (
            "The update deleted it and its key from the board, but this device still trusts it,"
            " so anyone who copied it from the board beforehand could use it to make fake"
            " websites look genuine on this device." in warning
        )
        assert 'href="/cert-cleanup"' in warning
        for jargon in ("Fingerprint", "SHA-256", "private key", "root certificate"):
            assert jargon not in warning

    def test_install_page_ready_banner_says_who_loses_access_at_the_switch(
        self, client, legacy_record_dir, monkeypatch
    ):
        """The green banner says only browsers without the new certificate lose access.

        Why: "other browsers will be unable to connect" read as every browser,
        including ones already set up. Failure: the sentence is reworded back
        to all browsers, or the switch is not pointed to.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        body = _install_page(client).data.decode()
        ready = " ".join(_banner(body, "ready-to-switch").split())

        assert "This browser trusts the new certificate." in ready
        assert "browsers without the new certificate will be unable to connect" in ready

    def test_install_page_runs_the_checks_on_a_board_that_never_had_the_old_root(
        self, client, leaf_cert_dir, monkeypatch
    ):
        """The banner script is not limited to upgraded boards.

        Why: "trusts neither" applies to a fresh board too. The script used to
        stop at once unless the board had removed an old root. Failure: the
        ``data-has-removed`` gate is back, or no readiness URL reaches the page.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(leaf_cert_dir))
        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "dgt-test"
        )
        body = _install_page(client, host="dgt-test.local").data.decode()

        assert "data-has-removed" not in body
        assert 'data-ready-url="https://dgt-test.local:8444/tls-ready"' in body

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
        assert "notice_dismissed" not in data


BOARD_HOST = "dgtcentaur.local"

# Each state-changing legacy endpoint and the request the oneshot receives.
LEGACY_CHANGE_ENDPOINTS = [
    ("/api/tls/legacy/switch", "end_bridge"),
    ("/api/tls/legacy/switch-back", "resume_bridge"),
]
LEGACY_CHANGE_PATHS = [path for path, _action in LEGACY_CHANGE_ENDPOINTS]


@pytest.fixture
def bridged_board(tmp_path, monkeypatch):
    """A config dir the oneshot has upgraded from the mkcert root (bridge active)."""
    from universalchess import tls
    from universalchess.tests.tls_fixtures import write_legacy_ca

    monkeypatch.setattr("universalchess.connectivity.mdns.socket.gethostname", lambda: "dgtcentaur")
    write_legacy_ca(tmp_path / tls.SSL_DIR_NAME)
    tls.ensure_certificates(tmp_path)
    monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(tmp_path))
    return tmp_path


def _request_file(config_dir: Path) -> Path:
    from universalchess import tls

    return config_dir / tls.TLS_REQUEST_FILENAME


class TestLegacyChangeRequests:
    @pytest.mark.parametrize("path,action", LEGACY_CHANGE_ENDPOINTS)
    def test_authenticated_post_queues_the_request_for_the_oneshot(
        self, client, bridged_board, monkeypatch, path, action
    ):
        """An authenticated POST writes the request file and answers 202.

        Why: the TLS state lives in root-owned ssl/, which the web process
        cannot write; a direct write failed on a board with a
        PermissionError. The web queues the request and the root oneshot,
        started by the path unit, applies it. Regression: a 500 from a direct
        write, a 200 claiming it is already applied, or the wrong action.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = client.post(path)

        assert resp.status_code == 202
        assert resp.get_json() == {"success": True}
        assert json.loads(_request_file(bridged_board).read_text()) == {"action": action}

    @pytest.mark.parametrize("path", LEGACY_CHANGE_PATHS)
    def test_unauthenticated_post_is_refused_and_queues_nothing(
        self, client, bridged_board, monkeypatch, path
    ):
        """Without a login each change endpoint returns 401 and writes no request.

        Why: switching changes the certificate every visitor gets; any LAN
        client could do it. Regression: a 2xx status or a request file.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: None)

        resp = client.post(path)

        assert resp.status_code == 401
        assert not _request_file(bridged_board).exists()

    def test_the_board_wide_dismiss_endpoint_is_gone(self, client, bridged_board, monkeypatch):
        """POST /api/tls/legacy/dismiss no longer exists, even with a login.

        Why: it hid the old amber notice for every visitor, and that notice no
        longer exists; the install banner is dismissed per browser. Failure:
        a 2xx status, or a request file the root oneshot would act on.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = client.post("/api/tls/legacy/dismiss")

        assert resp.status_code in (404, 405)
        assert not _request_file(bridged_board).exists()

    @pytest.mark.usefixtures("bridged_board")
    def test_state_reports_the_bridge_and_its_readiness_url(self, client):
        """During the bridge, /api/tls/legacy reports it and where to test the new leaf.

        Why: the banner must know the board is bridging (so it never says
        "remove the old root" while removing it would break the board) and
        where the new leaf is served so it can check this browser trusts it.
        Regression: bridge_active missing or false, or no ready_url.
        """
        data = client.get("/api/tls/legacy", headers={"Host": BOARD_HOST}).get_json()

        assert data["bridge_active"] is True
        assert data["ready_url"] == f"https://{BOARD_HOST}:8444/tls-ready"

    def test_state_after_the_switch_offers_the_way_back_and_the_readiness_url(
        self, client, bridged_board
    ):
        """After the switch, bridge_active is false, switching back offered, and ready_url kept.

        Why: a device that stopped connecting needs the way back, and the
        banner still has to tell "trusts the new certificate" from "trusts
        neither" (install banner) and "old root only" (migrate banner). A page
        that loaded over 443 proves nothing, because the user may have clicked
        through the browser's warning. Regression: bridge_active true,
        bridge_resumable not true, or no ready_url.
        """
        from universalchess import tls

        tls.request_tls_change(bridged_board, tls.TlsChange.END_BRIDGE)
        tls.ensure_certificates(bridged_board)

        data = client.get("/api/tls/legacy", headers={"Host": BOARD_HOST}).get_json()

        assert data["bridge_active"] is False
        assert data["bridge_resumable"] is True
        assert data["ready_url"] == f"https://{BOARD_HOST}:8444/tls-ready"

    def test_state_on_a_board_that_never_had_the_old_root_has_the_readiness_url(
        self, client, tmp_path, monkeypatch
    ):
        """A fresh board reports no old root, no probe, and where to check the certificate.

        Why: the install banner is for any browser that trusts neither
        certificate, fresh boards included. Regression: no ready_url, so the
        banner can never tell this browser to install the certificate; or a
        probe URL for a root that never existed.
        """
        from universalchess import tls

        monkeypatch.setattr(
            "universalchess.connectivity.mdns.socket.gethostname", lambda: "dgtcentaur"
        )
        tls.ensure_certificates(tmp_path)
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(tmp_path))

        data = client.get("/api/tls/legacy", headers={"Host": BOARD_HOST}).get_json()

        assert data["removed"] is False
        assert data["probe_url"] is None
        assert data["bridge_active"] is False
        assert data["ready_url"] == f"https://{BOARD_HOST}:8444/tls-ready"

    @pytest.mark.usefixtures("bridged_board")
    def test_csp_allows_the_readiness_and_probe_origins(self, client):
        """Pages may fetch both the :8443 trust probe and the :8444 readiness check.

        Why: a CSP block fails the fetch exactly like an untrusted
        certificate, so a ready browser would be told to install the
        certificate it already trusts. Regression: either origin missing from
        connect-src.
        """
        resp = _install_page(client, host=BOARD_HOST)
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
        from cryptography import x509

        from universalchess import tls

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

        def fake_fetch(host, port, **_kwargs):
            connections.append((host, port))
            if presented == "refused":
                raise ConnectionRefusedError
            return presented_der[presented]

        monkeypatch.setattr("universalchess.tls.served.fetch_presented_der", fake_fetch)

        resp = client.get("/api/tls/served", headers={"Host": BOARD_HOST})

        assert resp.status_code == 200
        assert resp.get_json() == {"serving": expected}
        assert connections == [("127.0.0.1", 443)]

    @pytest.mark.parametrize("switched", [False, True], ids=["bridge", "switched"])
    def test_install_page_carries_both_check_urls(self, client, bridged_board, switched):
        """The install page has the probe and readiness URLs and the bridge state, before and after the switch.

        Why: the script needs all three to pick a case, and after the switch it
        still has to tell "old root only" (migrate) from "both" (remove the
        old root). Failure: a URL missing, so a check never runs and the page
        shows nothing; or the wrong bridge state, so the switch is offered
        after it happened.
        """
        from universalchess import tls

        if switched:
            tls.request_tls_change(bridged_board, tls.TlsChange.END_BRIDGE)
            tls.ensure_certificates(bridged_board)

        body = _install_page(client, host=BOARD_HOST).data.decode()

        assert f'data-bridge-active="{"false" if switched else "true"}"' in body
        assert f'data-ready-url="https://{BOARD_HOST}:8444/tls-ready"' in body
        assert f'data-probe-url="https://{BOARD_HOST}:8443/' in body


CERTIFICATE_ENDPOINTS = [
    ("/api/tls/router-suffix", {"router_suffix": "lan"}),
    ("/api/tls/reissue", None),
]
CERTIFICATE_PATHS = [path for path, _body in CERTIFICATE_ENDPOINTS]


@pytest.fixture
def fresh_board(tmp_path, monkeypatch):
    """A config dir the oneshot has set up on a board that never had the old root."""
    monkeypatch.setattr("universalchess.connectivity.mdns.socket.gethostname", lambda: "dgtcentaur")
    tls.ensure_certificates(tmp_path)
    monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(webapp, "_RESOLV_CONF_PATH", tmp_path / "resolv.conf")
    return tmp_path


@pytest.fixture
def oneshot(monkeypatch):
    """Apply each queued request at once, as the path unit and root oneshot do on a board."""

    def queue_then_apply(queue):
        def queued(config_dir, *args):
            queue(config_dir, *args)
            tls.ensure_certificates(config_dir)

        return queued

    monkeypatch.setattr(webapp, "request_tls_change", queue_then_apply(tls.request_tls_change))
    monkeypatch.setattr(
        webapp, "request_router_suffix", queue_then_apply(tls.request_router_suffix)
    )


def _leaf_fingerprint(config_dir: Path) -> str:
    cert, _key = tls.get_server_cert_paths(config_dir)
    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    return leaf.fingerprint(hashes.SHA256()).hex()


def _post(client, path, body):
    return client.post(path, json=body) if body is not None else client.post(path)


class TestCertificateSettings:
    def test_state_describes_the_certificate_and_suggests_the_router_suffix(
        self, client, fresh_board
    ):
        """GET /api/tls/certificate reports the names, fingerprint, expiry and suffix.

        Why: the Settings card shows what the certificate covers and offers
        the router's DHCP search domain as the suffix. It is open because the
        same facts are in the certificate any visitor downloads. Failure: a
        field is missing or wrong, the names are out of display order, or the
        suggestion ignores resolv.conf.
        """
        (fresh_board / "resolv.conf").write_text("nameserver 192.168.1.1\nsearch lan\n")
        state = CertManager(fresh_board).state()

        resp = client.get("/api/tls/certificate")

        assert resp.status_code == 200
        assert resp.get_json() == {
            "hostname": "dgtcentaur",
            "names": ["dgtcentaur.local", "dgtcentaur"],
            "sha256_display": state.trust_anchor_sha256_display,
            "not_after": state.not_after.isoformat(),
            "router_suffix": "",
            "suggested_router_suffix": "lan",
            "bridge_active": False,
        }

    @pytest.mark.usefixtures("fresh_board")
    def test_state_without_resolv_conf_suggests_nothing(self, client):
        """With no resolv.conf the suggestion is empty rather than an error.

        Why: a board without DHCP (USB gadget only) has no search domain, and
        the card must still load. Failure: a 500 or a made-up suggestion.
        """
        resp = client.get("/api/tls/certificate")

        assert resp.status_code == 200
        assert resp.get_json()["suggested_router_suffix"] == ""

    @pytest.mark.usefixtures("oneshot")
    def test_saving_a_suffix_answers_once_the_new_leaf_is_on_disk(
        self, client, fresh_board, monkeypatch
    ):
        """An authenticated suffix save waits for the oneshot and reports the new leaf.

        Why: the page sends the browser to the install page as soon as this
        returns, and that page offers whatever certificate is on disk; an
        answer before the oneshot finished would hand out the old one.
        Failure: not 200, the leaf lacks ``dgtcentaur.lan``, or the setting is
        not saved.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = client.post("/api/tls/router-suffix", json={"router_suffix": " LAN "})

        assert resp.status_code == 200
        assert resp.get_json() == {"success": True, "replaced": True}
        manager = CertManager(fresh_board)
        assert manager.router_suffix() == "lan"
        assert "dgtcentaur.lan" in manager.leaf_names()

    @pytest.mark.usefixtures("oneshot")
    def test_reissue_answers_once_a_new_leaf_is_on_disk(self, client, fresh_board, monkeypatch):
        """An authenticated reissue waits for the oneshot to replace the leaf.

        Why: as for the suffix, the install page must offer the new
        certificate. Failure: not 200, or the fingerprint is unchanged.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
        before = _leaf_fingerprint(fresh_board)

        resp = client.post("/api/tls/reissue")

        assert resp.status_code == 200
        assert resp.get_json() == {"success": True, "replaced": True}
        assert _leaf_fingerprint(fresh_board) != before

    def test_saving_the_current_suffix_queues_nothing(self, client, fresh_board, monkeypatch):
        """Saving the suffix already set answers ``replaced`` false and queues no request.

        Why: a request would reissue nothing but still make the endpoint wait
        for a leaf change that never comes, and the page must not send the
        browser to reinstall a certificate that did not change. Failure: a
        request file, a timeout status, or ``replaced`` true.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = client.post("/api/tls/router-suffix", json={"router_suffix": " . "})

        assert resp.status_code == 200
        assert resp.get_json() == {"success": True, "replaced": False}
        assert not _request_file(fresh_board).exists()

    @pytest.mark.parametrize(("path", "body"), CERTIFICATE_ENDPOINTS)
    def test_unauthenticated_change_is_refused_and_queues_nothing(
        self, client, fresh_board, monkeypatch, path, body
    ):
        """Without a login each certificate change returns 401 and writes no request.

        Why: both make every device reinstall the certificate; any LAN client
        could otherwise force that. Failure: a 2xx status or a request file.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: None)

        resp = _post(client, path, body)

        assert resp.status_code == 401
        assert not _request_file(fresh_board).exists()

    @pytest.mark.parametrize(
        "body",
        [{"router_suffix": "home.local"}, {"router_suffix": 7}, {}, None],
        ids=["refused-suffix", "not-a-string", "missing", "no-body"],
    )
    def test_an_invalid_suffix_is_refused_and_queues_nothing(
        self, client, fresh_board, monkeypatch, body
    ):
        """A suffix the rules refuse answers 400 and writes no request.

        Why: the page shows the 400 as "enter a domain like lan"; queuing it
        would make the endpoint wait out the timeout for a change the oneshot
        discards. Failure: any other status or a request file.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = _post(client, "/api/tls/router-suffix", body)

        assert resp.status_code == 400
        assert resp.get_json()["success"] is False
        assert not _request_file(fresh_board).exists()

    @pytest.mark.parametrize(("path", "body"), CERTIFICATE_ENDPOINTS)
    def test_changes_are_refused_during_the_bridge(
        self, client, bridged_board, monkeypatch, path, body
    ):
        """During the bridge both changes answer 409 and write no request.

        Why: either would strand the browsers the bridge keeps connected (see
        the oneshot test of the same name). Failure: a 2xx status or a
        request file.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")

        resp = _post(client, path, body)

        assert resp.status_code == 409
        assert not _request_file(bridged_board).exists()

    @pytest.mark.parametrize(("path", "body"), CERTIFICATE_ENDPOINTS)
    @pytest.mark.usefixtures("fresh_board")
    def test_a_change_the_board_does_not_apply_in_time_answers_504(
        self, client, monkeypatch, path, body
    ):
        """When the oneshot does not replace the leaf before the timeout, the answer is 504.

        Why: the page must not send the browser to the install page claiming
        a new certificate that does not exist. No oneshot runs here and the
        timeout is zero, so the leaf never changes. Failure: a 200, which
        would redirect to the old certificate.
        """
        monkeypatch.setattr(webapp, "signed_in_username", lambda: "tester")
        monkeypatch.setattr(webapp, "_TLS_CHANGE_TIMEOUT_SECONDS", 0)

        resp = _post(client, path, body)

        assert resp.status_code == 504
        assert resp.get_json()["success"] is False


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
        ["/", "/cert-cleanup", "/ca.pem", "/api/tls/legacy", "/icons/logo-full.png"],
    )
    def test_bootstrap_path_is_proxied_over_http(self, path):
        """Each read-only bootstrap path must be served on port 80.

        Why: ``/api/tls/legacy`` tells the page whether the probe listener is
        up. If it 301s to an untrusted HTTPS origin the fetch fails, the page
        classifies the probe as unavailable, and a browser that still trusts
        the old root sees the generic notice instead of the danger warning.
        ``/cert-cleanup`` is the banner's fix link and fails the same way.
        ``/icons/logo-full.png`` is the install page's logo, which shows as a
        broken image on exactly the devices that have no certificate yet.
        Regression: the location is missing and the path falls into the
        catch-all 301.
        """
        assert f"location = {path} {{" in _http_server_block()

    def test_http_root_reaches_the_app_root_and_ca_install_is_gone(self):
        """The plain-HTTP root is proxied to the app's own root, and /ca-install exists nowhere.

        Why: the app serves the install page at ``/`` when nginx forwards the
        plain-HTTP scheme, so the install page has a single address. nginx
        rewriting the root to ``/ca-install`` (or keeping a location for it)
        brings back the second address. Failure: the root's proxy_pass carries
        a path, or ``/ca-install`` appears anywhere in the site config.
        """
        block = _http_server_block()
        root = block[block.index("location = / {") :]
        root = root[: root.index("}")]

        assert "proxy_pass http://127.0.0.1:5000;" in root
        assert "proxy_set_header X-Forwarded-Proto $scheme;" in root
        assert "/ca-install" not in NGINX_SITE.read_text()

    @pytest.mark.parametrize("path", [*LEGACY_CHANGE_PATHS, *CERTIFICATE_PATHS])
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


def _set_board_language(monkeypatch, code: str) -> None:
    monkeypatch.setattr("universalchess.services.language_service.get_language", lambda: code)


def _record_named(config_dir: Path, common_name: str) -> None:
    (config_dir / "ssl" / "legacy-ca-removed.json").write_text(
        json.dumps({"common_name": common_name, "sha256": "a" * 64, "sha1": "b" * 40})
    )


class TestCertificatePagesInTheBoardLanguage:
    def test_install_page_is_in_the_board_language(self, client, legacy_record_dir, monkeypatch):
        """The install page is written in the language the board is set to.

        Why: both certificate pages were English on a board set to another
        language, beside an app in that language. Failure: the page keeps an
        English lang attribute, heading, banner, card text, or button.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        _set_board_language(monkeypatch, "de")
        body = _install_page(client).data.decode()
        flat = " ".join(body.split())

        assert '<html lang="de">' in body
        assert "<h1>Universal Chess - Zertifikat installieren</h1>" in flat
        assert (
            "<strong>Dieser Browser vertraut dem Zertifikat des Bretts nicht.</strong>"
            in " ".join(_banner(body, "install").split())
        )
        warning = " ".join(_banner(body, "remove-old").split())
        assert (
            "Vor seinem Update verwendete das Brett ein Zertifikat namens „Universal Chess Test CA“."
            in warning
        )
        assert '<a href="/cert-cleanup">Entfernen</a>' in warning
        for english in (
            "Install Certificate",
            "This browser",
            "Scan the QR code",
            "Install once per phone",
            "Download certificate",
            "go to Universal Chess",
            "Go to Universal Chess",
            "only valid for",
            "Without it",
            "Trust it for HTTPS only",
        ):
            assert english not in flat, english
        assert "security add-trusted-cert -r trustRoot -p ssl" in body

    def test_removal_page_is_in_the_board_language(self, client, legacy_record_dir, monkeypatch):
        """/cert-cleanup, its key and its steps are written in the board's language.

        Why: as for the install page; the steps come from the cleanup guides,
        which must be built in the same language as the page around them.
        Failure: the heading, key, section names or steps stay English, or a
        removal command changes.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        _set_board_language(monkeypatch, "de")
        body = client.get("/cert-cleanup").data.decode()
        flat = " ".join(body.split())

        assert '<html lang="de">' in body
        assert "<h1>Das alte Zertifikat von diesem Gerät entfernen</h1>" in flat
        assert "<h2>Worauf Sie in der Liste achten sollten</h2>" in flat
        assert '<li class="keep"><strong>Behalten</strong> „dgtcentaur“' in flat
        assert "<h3>Andere von Ihnen hinzugefügte Zertifikate</h3>" in flat
        for english in (
            "Remove the old certificate from this device",
            "What to look for in the list",
            "Before its update",
            "<h3>List</h3>",
            "Other certificates you added",
            "lists installed profiles",
        ):
            assert english not in flat, english
        assert (
            f"security delete-certificate -t -Z {'B' * 40} ~/Library/Keychains/login.keychain-db"
            in flat
        )

    @pytest.mark.parametrize("language", ["en", "de"])
    @pytest.mark.parametrize("path", ["/", "/cert-cleanup"])
    def test_pages_escape_the_recorded_certificate_name(
        self, client, legacy_record_dir, monkeypatch, language, path
    ):
        """A certificate name holding markup is shown as text in every language.

        Why: the translated sentences carry their own tags and are marked safe,
        and the recorded name is read from a file and filled into them, so it
        must be escaped as it goes in. Failure: the name's tag reaches the page
        as markup.
        """
        monkeypatch.setattr("universalchess.web.app.CONFIG_DIR", str(legacy_record_dir))
        _record_named(legacy_record_dir, '<img src=x onerror="alert(1)">')
        _set_board_language(monkeypatch, language)
        body = client.get(path, headers=PLAIN_HTTP).data.decode()

        assert "<img src=x" not in body
        assert "&lt;img src=x onerror=" in body

    @pytest.mark.parametrize("locale", ["../../web/templates/x", "xx", ""])
    def test_page_text_refuses_a_locale_that_is_not_a_shipped_bundle(self, locale):
        """Page text is only ever read from the bundles shipped with the code.

        Why: page text is marked safe so its own tags render, which is sound
        only while it comes from the shipped bundles; a locale is a file name,
        so an unchecked one could select other JSON and its strings would reach
        the page as markup. Failure: no error, and the translator is returned.
        """
        from universalchess.web.page_text import page_translator

        with pytest.raises(ValueError, match="unsupported language"):
            page_translator(locale)
