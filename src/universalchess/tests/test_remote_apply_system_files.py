# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for scripts/lib/remote-apply-system-files.sh (runs on the board).

Why these tests exist:
    deploy-to-pi.sh synced only /opt/universalchess. The nginx site and the
    systemd units the .deb ships under /etc never reached a deploy-only board,
    so the board ran new code behind an old nginx config: the plain-HTTP
    listener 301'd /api/tls/legacy to an HTTPS origin the browser did not yet
    trust, and the install page showed the generic legacy-CA notice instead of
    the trust warning. This script installs those files from a staging dir.

    The nginx step is the dangerous one: a site nginx rejects, left in place,
    takes the whole web interface down at the next nginx restart. So the
    previous file is restored whenever ``nginx -t`` fails.

How a regression manifests:
    - Units or the site are not copied: the installed tree lacks them.
    - The rejected site stays in place: the target file holds the bad content.
    - nginx reloads despite a failed test: the systemctl log shows ``reload``.

``sudo``, ``systemctl`` and ``nginx`` are recording shims on PATH (the boundary
to the OS). ``UC_SYSTEM_ROOT`` points the script's /etc at a temp tree. rsync,
cp, install and mv run for real.
"""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "remote-apply-system-files.sh"

_SITE = "universal-chess-web"
_UNIT = "universal-chess-tls.service"
_DROP_IN = "nginx.service.d/10-universal-chess-tls.conf"
_OLD_SITE = "# previous site\n"
_NEW_SITE = "# deployed site\n"
_UNIT_TEXT = "[Service]\nType=oneshot\n"
_DROP_IN_TEXT = "[Unit]\nAfter=universal-chess-tls.service\n"
_FOREIGN_UNIT = "some-other-package.service"
_EXIT_NGINX_REJECTED = 5
_BOARD_UNIT = "universal-chess.service"
_WEB_UNIT = "universal-chess-web.service"
_TEMPLATE_USER = "pi"
_BOARD_USER = "pa"
_INSTALLED_MTIME = 946684800  # 2000-01-01, well before any upload
_EXIT_TLS_ONESHOT_FAILED = 6
_ORDER_LOG = "calls.log"
_START_TLS_ONESHOT = "systemctl start universal-chess-tls.service"
_RESTART_TLS_PATH = "systemctl restart universal-chess-tls.path"


def _unit_with_user(user: str) -> str:
    return f"[Service]\nExecStart=/bin/true\nUser={user}\n"


def _shim(bin_dir: Path, name: str, body: str) -> Path:
    """Install an executable shim that logs its argv one call per line.

    Each call is also appended, prefixed with the command name, to a log
    shared by every shim, so tests can check the order across commands.
    """
    log = bin_dir / f"{name}.log"
    order_log = bin_dir / _ORDER_LOG
    shim = bin_dir / name
    shim.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(log))}\n'
        f'printf "{name} %s\\n" "$*" >> {shlex.quote(str(order_log))}\n'
        f"{body}\n"
    )
    shim.chmod(0o755)
    return log


@pytest.fixture
def board(tmp_path):
    """A staging dir plus a fake /etc that already holds an old site."""
    staging = tmp_path / "staging"
    (staging / "systemd" / "nginx.service.d").mkdir(parents=True)
    (staging / "nginx").mkdir()
    (staging / "systemd" / _UNIT).write_text(_UNIT_TEXT)
    (staging / "systemd" / _DROP_IN).write_text(_DROP_IN_TEXT)
    (staging / "systemd" / _BOARD_UNIT).write_text(_unit_with_user(_TEMPLATE_USER))
    (staging / "systemd" / _WEB_UNIT).write_text(_unit_with_user(_TEMPLATE_USER))
    (staging / "nginx" / _SITE).write_text(_NEW_SITE)

    root = tmp_path / "root"
    units = root / "etc" / "systemd" / "system"
    sites = root / "etc" / "nginx" / "sites-available"
    units.mkdir(parents=True)
    sites.mkdir(parents=True)
    (units / _FOREIGN_UNIT).write_text("[Unit]\n")
    (units / _BOARD_UNIT).write_text(_unit_with_user(_BOARD_USER))
    (units / _WEB_UNIT).write_text(_unit_with_user(_BOARD_USER))
    (sites / _SITE).write_text(_OLD_SITE)
    # Installed files predate the upload, as on a board. Same-second mtimes
    # plus same size (User=pa vs User=pi) would let rsync's quick check skip
    # the copy and hide a template being installed verbatim.
    for installed in units.iterdir():
        os.utime(installed, (_INSTALLED_MTIME, _INSTALLED_MTIME))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def run(nginx_test_exit=0, nginx_active=True, tls_oneshot_exit=0):
        _shim(bin_dir, "sudo", 'exec "$@"')
        systemctl_log = _shim(
            bin_dir,
            "systemctl",
            f'if [[ "$1" == is-active ]]; then exit {0 if nginx_active else 3}; fi\n'
            f'if [[ "$*" == "start {_UNIT}" ]]; then exit {tls_oneshot_exit}; fi\n'
            "exit 0",
        )
        nginx_log = _shim(bin_dir, "nginx", f"exit {nginx_test_exit}")
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
        env["UC_SYSTEM_ROOT"] = str(root)
        proc = subprocess.run(  # noqa: S603 - test invokes the repo's own script
            ["bash", str(_SCRIPT), str(staging)],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        systemctl_calls = systemctl_log.read_text().splitlines() if systemctl_log.exists() else []
        nginx_calls = nginx_log.read_text().splitlines() if nginx_log.exists() else []
        return proc, systemctl_calls, nginx_calls

    return run, units, sites


def test_units_and_site_are_installed_and_nginx_reloaded(board):
    """A valid site and new units land in /etc, systemd reloads, nginx reloads.

    Why: this is the drift being fixed -- deploy-only boards never received the
    current nginx site or units. Regression: either file is missing or stale,
    or daemon-reload / nginx reload is not issued so the old config stays live.
    """
    run, units, sites = board
    proc, systemctl_calls, nginx_calls = run()
    assert proc.returncode == 0, proc.stderr
    assert (units / _UNIT).read_text() == _UNIT_TEXT
    assert (units / _DROP_IN).read_text() == _DROP_IN_TEXT
    assert (sites / _SITE).read_text() == _NEW_SITE
    assert not (sites / f"{_SITE}.deploy-bak").exists()
    assert "daemon-reload" in systemctl_calls
    assert nginx_calls == ["-t"]
    assert "reload nginx.service" in systemctl_calls


def test_units_dir_is_not_pruned(board):
    """Units owned by other packages must survive the copy.

    Why: /etc/systemd/system is shared with the OS and other packages. A
    ``--delete`` copy would remove their units. Regression: the foreign unit is
    gone after the run.
    """
    run, units, _ = board
    proc, _, _ = run()
    assert proc.returncode == 0, proc.stderr
    assert (units / _FOREIGN_UNIT).exists()


def test_installed_service_user_is_kept(board):
    """Both app units keep the board's service user, not the template's ``pi``.

    Why: the packaged units say ``User=pi`` and postinst rewrites that to the
    board's primary user at install time. A deploy that copied the templates
    as-is left both services unable to start on a board without a ``pi``
    account (status 217/USER, "Failed to determine user credentials").
    Regression: either installed unit ends up with ``User=pi``.
    """
    run, units, _ = board
    proc, _, _ = run()
    assert proc.returncode == 0, proc.stderr
    for unit in (_BOARD_UNIT, _WEB_UNIT):
        text = (units / unit).read_text()
        assert f"User={_BOARD_USER}\n" in text, (unit, text)
        assert f"User={_TEMPLATE_USER}\n" not in text, (unit, text)


def test_unknown_service_user_changes_nothing(board):
    """Without an installed unit naming the user, /etc is left untouched.

    Why: the service user comes from the board's own installed unit; with none
    to read, any value would be a guess, and a wrong one stops the services.
    Regression: the templates are installed anyway (``User=pi``), the site is
    replaced, or the script exits 0.
    """
    run, units, sites = board
    (units / _BOARD_UNIT).unlink()
    proc, systemctl_calls, _ = run()
    assert proc.returncode != 0
    assert not (units / _BOARD_UNIT).exists()
    assert (units / _WEB_UNIT).read_text() == _unit_with_user(_BOARD_USER)
    assert (sites / _SITE).read_text() == _OLD_SITE
    assert systemctl_calls == []


def test_rejected_site_is_rolled_back_without_reload(board):
    """If ``nginx -t`` fails, the previous site is restored and nginx untouched.

    Why: a site nginx rejects, left in place, takes the web interface down at
    the next nginx restart (or boot). Regression: the bad content stays in
    sites-available, a ``.deploy-bak`` is left behind, nginx is reloaded, or
    the failure is reported as success.
    """
    run, _, sites = board
    proc, systemctl_calls, _ = run(nginx_test_exit=1)
    assert proc.returncode == _EXIT_NGINX_REJECTED, proc.stderr
    assert (sites / _SITE).read_text() == _OLD_SITE
    assert not (sites / f"{_SITE}.deploy-bak").exists()
    assert not any(call.startswith("reload") for call in systemctl_calls)
    assert "nginx rejected" in proc.stderr


def test_inactive_nginx_is_not_started(board):
    """A stopped nginx stays stopped; the new site is used when it next starts.

    Why: ``reload`` on an inactive unit fails, and starting nginx is not this
    step's decision. Regression: a reload is attempted and the step fails.
    """
    run, _, sites = board
    proc, systemctl_calls, _ = run(nginx_active=False)
    assert proc.returncode == 0, proc.stderr
    assert (sites / _SITE).read_text() == _NEW_SITE
    assert not any(call.startswith("reload") for call in systemctl_calls)


def test_incomplete_staging_changes_nothing(board, tmp_path):
    """A partial staging dir must abort before touching /etc.

    Why: a failed or interrupted upload would otherwise install half a set of
    files. Regression: the site is replaced or units copied from an incomplete
    staging dir, or the script exits 0.
    """
    run, _, sites = board
    (tmp_path / "staging" / "nginx" / _SITE).unlink()
    proc, systemctl_calls, _ = run()
    assert proc.returncode != 0
    assert (sites / _SITE).read_text() == _OLD_SITE
    assert systemctl_calls == []


def _order(tmp_path: Path) -> list[str]:
    return (tmp_path / "bin" / _ORDER_LOG).read_text().splitlines()


def test_tls_oneshot_runs_before_the_site_is_tested(board, tmp_path):
    """The TLS oneshot and path unit restart run after daemon-reload, before ``nginx -t``.

    Why: the site names the ``served.pem`` links, which only the new TLS code
    creates; testing the site before the oneshot ran fails on a missing file
    and rolls the deploy back. The path unit must be restarted to watch the
    request file its new definition names. Regression: either call missing,
    or ordered after ``nginx -t``.
    """
    run, _, _ = board
    proc, _, _ = run()
    assert proc.returncode == 0, proc.stderr
    order = _order(tmp_path)
    reload_at = order.index("systemctl daemon-reload")
    test_at = order.index("nginx -t")
    assert reload_at < order.index(_START_TLS_ONESHOT) < test_at
    assert reload_at < order.index(_RESTART_TLS_PATH) < test_at


def test_failed_tls_oneshot_leaves_the_site_and_stops(board):
    """If the TLS oneshot fails, the script exits 6 with the old site in place.

    Why: without the served links the new site cannot load, and a rejected
    site installed anyway takes the web interface down at the next nginx
    start; the deploy must stop before restarting anything. Regression: the
    site is replaced, nginx is tested or reloaded, or a different exit code.
    """
    run, _, sites = board
    proc, systemctl_calls, nginx_calls = run(tls_oneshot_exit=1)
    assert proc.returncode == _EXIT_TLS_ONESHOT_FAILED, proc.stderr
    assert (sites / _SITE).read_text() == _OLD_SITE
    assert nginx_calls == []
    assert not any(call.startswith("reload") for call in systemctl_calls)
    assert "TLS oneshot failed" in proc.stderr
