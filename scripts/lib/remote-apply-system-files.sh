#!/usr/bin/env bash
# ============================================================================
# Universal-Chess system-file install for deploys (runs on the board)
# ============================================================================
#
# Description:
#   Install the nginx site and systemd units that the .deb ships under /etc,
#   from a staging dir deploy-to-pi.sh uploaded to the SSH user's home.
#
#   The deploy otherwise syncs only /opt/universalchess, so a board updated by
#   deploys alone kept the nginx config of its last .deb install: the HTTP
#   listener 301'd /api/tls/legacy to HTTPS the browser did not trust yet, and
#   the install page showed the generic legacy-CA notice instead of the trust
#   warning.
#
#   Units are copied without --delete: /etc/systemd/system is shared with the
#   OS and other packages. The nginx site is backed up first and restored if
#   `nginx -t` rejects the new one, because a rejected site left in place takes
#   the web interface down at the next nginx start.
#
#   The packaged app units are templates: they say `User=pi` and the .deb
#   postinst rewrites that to the board's primary user. Installing them as-is
#   stopped both services on a board with no `pi` account (217/USER). The same
#   rewrite is applied here, using the user the installed universal-chess.service
#   already runs as; with no installed unit to read, nothing is changed.
#
#   Other files the .deb ships under /etc (udev, sysctl, modprobe,
#   NetworkManager, logrotate, ...) are not handled: each needs its own
#   subsystem reload to take effect. Install the .deb for those.
#
# Usage:
#   remote-apply-system-files.sh STAGING_DIR
#
#   STAGING_DIR    Holds systemd/ (contents of etc/systemd/system) and
#                  nginx/universal-chess-web.
#
#   UC_SYSTEM_ROOT (env) Prefix for /etc; empty on a board. Tests point it at a
#                  temp tree.
#
# Exit status:
#   0  installed; systemd reloaded; TLS oneshot run; nginx reloaded if it was
#      running
#   1  usage error, incomplete staging dir, or no installed service user to
#      keep (nothing was changed)
#   5  nginx rejected the new site; the previous site was restored
#   6  the TLS oneshot failed; units are installed, the nginx site is unchanged
# ============================================================================

set -euo pipefail

readonly STAGING="${1:-}"
readonly ROOT="${UC_SYSTEM_ROOT:-}"
readonly SITE_NAME="universal-chess-web"
readonly EXIT_NGINX_REJECTED=5
readonly EXIT_TLS_ONESHOT_FAILED=6
# The units postinst patches, and the user their templates name.
readonly USER_UNITS=(universal-chess.service universal-chess-web.service)
readonly TEMPLATE_USER="pi"

if [[ -z "$STAGING" ]]; then
	echo "usage: remote-apply-system-files.sh STAGING_DIR" >&2
	exit 1
fi

readonly UNITS_SRC="${STAGING%/}/systemd/"
readonly SITE_SRC="${STAGING%/}/nginx/${SITE_NAME}"
readonly UNITS_DST="${ROOT}/etc/systemd/system/"
readonly SITE_DST="${ROOT}/etc/nginx/sites-available/${SITE_NAME}"
readonly SITE_BACKUP="${SITE_DST}.deploy-bak"

if [[ ! -d "$UNITS_SRC" || ! -f "$SITE_SRC" ]]; then
	echo "Staging dir ${STAGING} is incomplete; /etc left unchanged." >&2
	exit 1
fi

service_user="$(sed -n 's/^User=//p' "${UNITS_DST}${USER_UNITS[0]}" 2>/dev/null | tail -n 1)"
if [[ -z "$service_user" ]]; then
	echo "No User= in an installed ${USER_UNITS[0]}; cannot tell which user the" \
		"services run as. /etc left unchanged; install the .deb instead." >&2
	exit 1
fi

# Mirrors postinst's `sed -i "s/^User=pi$/User=$PRIMARY_USER/"` on the staged
# copies (owned by the SSH user), via a temp file because BSD and GNU sed -i
# take different arguments.
for unit in "${USER_UNITS[@]}"; do
	staged="${UNITS_SRC}${unit}"
	[[ -f "$staged" ]] || continue
	sed "s/^User=${TEMPLATE_USER}\$/User=${service_user}/" "$staged" > "${staged}.tmp"
	mv "${staged}.tmp" "$staged"
done

# -rlptD, not -a: root receiving -o/-g would stamp the uploader's uid/gid.
# --checksum: compare content, so a same-size edit in the same second as the
# installed file (User=pa vs User=pi) is not skipped by the mtime quick check.
sudo rsync -rlptD --checksum "$UNITS_SRC" "$UNITS_DST"
sudo systemctl daemon-reload

# The site names ssl/served.pem, links only the deployed TLS code creates, so
# the oneshot runs before the site is tested. The path unit is restarted so it
# watches every path its deployed definition names.
if ! sudo systemctl start universal-chess-tls.service; then
	echo "TLS oneshot failed; the nginx site was left unchanged." >&2
	exit "$EXIT_TLS_ONESHOT_FAILED"
fi
sudo systemctl restart universal-chess-tls.path

had_site=0
if [[ -f "$SITE_DST" ]]; then
	sudo cp -p "$SITE_DST" "$SITE_BACKUP"
	had_site=1
fi
sudo install -m 644 "$SITE_SRC" "$SITE_DST"

if ! sudo nginx -t; then
	if [[ $had_site -eq 1 ]]; then
		sudo mv "$SITE_BACKUP" "$SITE_DST"
	else
		sudo rm -f "$SITE_DST"
	fi
	echo "nginx rejected the deployed ${SITE_NAME} site; the previous config was restored." >&2
	exit "$EXIT_NGINX_REJECTED"
fi
if [[ $had_site -eq 1 ]]; then
	sudo rm -f "$SITE_BACKUP"
fi

if systemctl is-active --quiet nginx.service; then
	sudo systemctl reload nginx.service
fi
echo "System files installed (systemd units, nginx site)."
