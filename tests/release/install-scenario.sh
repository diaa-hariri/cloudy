#!/usr/bin/env bash
# End-to-end release scenario on a clean Linux machine (GitHub-hosted runner), run as root from the repository root:
#
#   tests/release/install-scenario.sh IMAGES_ENV VERSION
#
# 1. fresh installation from the release package (non-interactive), HTTPS through the bundled Caddy (local CA)
# 2. first owner steps: admin invitation, two-factor enrolment, two user accounts (bootstrap.py)
# 3. functional, security and native-API suite (verify_install.py) + persistent test data (persistence.py)
# 4. every container recreated: data still there
# 5. backup with stored files; the server is wiped completely (data, secrets, settings); a fresh install on the
#    same machine; restore; original accounts and files work again
# 5b. security regressions (tests/release/security-regressions.sh)
# 6. update to a newer package (same images, higher version): backup, migrations, restart, data kept
# 7. doctor
# Secrets, passwords and invitation tokens are never printed.
set -euo pipefail
IMAGES="${1:?images.env}"; VERSION="${2:?version}"
ROOT="$(pwd)"; T="$ROOT/tests/release"
WORK=/opt/cloudy-ci; INST="$WORK/cloudy-server"; OUT="$WORK/out"; mkdir -p "$OUT"
export CLOUDY_URL=https://cloudy.test
# CANDIDATE_PACKAGE: test this finished package (its .sha256 beside it) with its published images, pulled without
# signing in. Otherwise the package is built here and the images under test are the local ones of this runner.
if [ -n "${CANDIDATE_PACKAGE:-}" ]; then unset CLOUDY_SKIP_PULL; else export CLOUDY_SKIP_PULL=1; fi
step() { printf '\n\033[1m### %s\033[0m\n' "$*"; }
mask() { sed -E 's/(token=)[A-Za-z0-9_-]+/\1[masked]/g'; }

step "0. machine: ext4 storage volume (loop file), host name"
if ! mountpoint -q /srv/cloudy-storage; then
	truncate -s 40G /mnt/cloudy-storage.img && mkfs.ext4 -q -F /mnt/cloudy-storage.img
	mkdir -p /srv/cloudy-storage && mount -o loop /mnt/cloudy-storage.img /srv/cloudy-storage
fi
grep -q ' cloudy.test$' /etc/hosts || echo '127.0.0.1 cloudy.test' >> /etc/hosts

fresh_install() { # writes $OUT/install.log; prints the invitation link to $OUT/invite (0600)
	rm -rf "$INST"; mkdir -p "$WORK"
	tar -C "$WORK" -xzf "$OUT/pkg/cloudy-server-v$VERSION.tar.gz"
	# Loopback only: some GitHub runners have a program of their own on 127.0.0.2:443, which blocks 0.0.0.0:443.
	install -m 0600 "$INST/.env.example" "$INST/.env"; printf 'CLOUDY_TLS=internal\nCLOUDY_HTTPS_BIND=127.0.0.1\n' >> "$INST/.env"
	( cd "$INST" && CLOUDY_YES=1 CLOUDY_PUBLIC_URL=$CLOUDY_URL CLOUDY_HTTPS=caddy \
		CLOUDY_DATA_DIR=/srv/cloudy CLOUDY_STORAGE_DIR=/srv/cloudy-storage/data CLOUDY_BACKUP_DIR=/srv/cloudy-backups \
		CLOUDY_TIMEZONE=Europe/Zurich CLOUDY_ADMIN_EMAIL="${1:-}" ./cloudy install ) > "$OUT/install.log" 2>&1 \
		|| { mask < "$OUT/install.log"; exit 1; }
	mask < "$OUT/install.log" | tail -n 25
	(umask 077; grep -o 'https://cloudy.test/invite#token=[A-Za-z0-9_-]*' "$OUT/install.log" > "$OUT/invite" || true)
	export CLOUDY_CA_FILE=/srv/cloudy/caddy/data/caddy/pki/authorities/local/root.crt
	for _ in $(seq 30); do [ -s "$CLOUDY_CA_FILE" ] && curl -fs --cacert "$CLOUDY_CA_FILE" -o /dev/null "$CLOUDY_URL/api/cloudy/v1/health/ready" && break; sleep 2; done
	curl -fs --cacert "$CLOUDY_CA_FILE" -o /dev/null "$CLOUDY_URL/api/cloudy/v1/health/ready" || { echo "HTTPS not ready"; exit 1; }
}

step "1. package and fresh installation"
if [ -n "${CANDIDATE_PACKAGE:-}" ]; then
	mkdir -p "$OUT/pkg"; cp "$CANDIDATE_PACKAGE" "$CANDIDATE_PACKAGE.sha256" "$OUT/pkg/"
	(cd "$OUT/pkg" && sha256sum -c "cloudy-server-v$VERSION.tar.gz.sha256")
else
	deploy/package/build-package.sh "$VERSION" "$IMAGES" "$OUT/pkg"
fi
fresh_install owner@cloudy.test
[ -s "$OUT/invite" ] || { echo "no administrator invitation in the install output"; exit 1; }
( cd "$INST" && ./cloudy install ) > "$OUT/reinstall.log" 2>&1 || { mask < "$OUT/reinstall.log"; exit 1; }
echo "install run a second time: no change, no data loss (idempotent)"

step "2. first owner steps"
python3 -I "$T/bootstrap.py" "$(cat "$OUT/invite")" "$OUT/accounts"

step "3. functional suite and persistent data"
python3 -I "$T/verify_install.py" "$OUT/accounts"
python3 -I "$T/admin_access.py" "$OUT/accounts" /srv/cloudy/sites/.cloudy/admin_password
python3 -I "$T/persistence.py" seed "$OUT/accounts" "$OUT/persist.json"

step "4. all containers recreated"
( cd "$INST" && docker compose --project-directory . --env-file images.env --env-file .env --profile https down \
	&& ./cloudy start ) > "$OUT/recreate.log" 2>&1 || { cat "$OUT/recreate.log"; exit 1; }
python3 -I "$T/persistence.py" check "$OUT/accounts" "$OUT/persist.json"

step "5. backup, complete loss, fresh installation, restore"
( cd "$INST" && ./cloudy backup --storage ) | tail -n 4
BK="$(ls -1d /srv/cloudy-backups/snapshots/cloudy-* | tail -n1)"
cp -a "$BK" "$WORK/backup-copy"
( cd "$INST" && docker compose --project-directory . --env-file images.env --env-file .env --profile https down -v )
rm -rf /srv/cloudy /srv/cloudy-backups /srv/cloudy-storage/data "$INST"
echo "wiped: database, application data, stored files, settings and secrets"
fresh_install ""
( cd "$INST" && ./cloudy restore "$WORK/backup-copy" --yes ) > "$OUT/restore.log" 2>&1 || { cat "$OUT/restore.log"; exit 1; }
tail -n 3 "$OUT/restore.log"
python3 -I "$T/persistence.py" check "$OUT/accounts" "$OUT/persist.json"
python3 -I "$T/verify_install.py" "$OUT/accounts"
python3 -I "$T/admin_access.py" "$OUT/accounts" /srv/cloudy/sites/.cloudy/admin_password

step "5b. security regressions (symbolic links planted by a container, forged forwarded headers)"
bash "$T/security-regressions.sh" "$INST" "$WORK/backup-copy"
python3 -I "$T/persistence.py" check "$OUT/accounts" "$OUT/persist.json"

step "6. update to a newer package"
NEXT="${VERSION%%-*}"; NEXT="${NEXT%.*}.$(( ${NEXT##*.} + 1 ))-ci"
CLOUDY_UPGRADE_FROM="$VERSION" deploy/package/build-package.sh "$NEXT" "$IMAGES" "$OUT/next" >/dev/null
( cd "$INST" && ./cloudy update "$OUT/next/cloudy-server-v$NEXT.tar.gz" ) > "$OUT/update.log" 2>&1 || { cat "$OUT/update.log"; exit 1; }
tail -n 3 "$OUT/update.log"
[ "$(cat "$INST/VERSION")" = "$NEXT" ] || { echo "VERSION not updated"; exit 1; }
( cd "$INST" && ./cloudy update "$OUT/pkg/cloudy-server-v$VERSION.tar.gz" ) > "$OUT/downgrade.log" 2>&1 \
	&& { echo "a downgrade was accepted"; exit 1; } || echo "downgrade refused, as documented"
python3 -I "$T/persistence.py" check "$OUT/accounts" "$OUT/persist.json"

step "7. doctor"
( cd "$INST" && ./cloudy doctor )
( cd "$INST" && ./cloudy status )
echo; echo "release scenario passed"
