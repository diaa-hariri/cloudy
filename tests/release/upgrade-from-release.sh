#!/usr/bin/env bash
# Real upgrade test, run as root on a clean machine from the repository root, before install-scenario.sh:
#
#   tests/release/upgrade-from-release.sh FROM_VERSION IMAGES_ENV VERSION
#
# 1. downloads the PUBLISHED package FROM_VERSION from GitHub Releases, checks its SHA-256, and installs it with
#    its published images pulled anonymously from GHCR (exactly what a user has)
# 2. first owner, functional suite and persistent test data on FROM_VERSION
# 3. builds the candidate package VERSION from the images under test and runs `./cloudy update` with it
# 4. data still there, functional suite passes, security settings of VERSION in place, security regressions
# 5. removes everything (containers, volumes, folders, FROM_VERSION images) so install-scenario.sh starts clean
set -euo pipefail
FROM="${1:?from version}"; IMAGES="${2:?images.env}"; VERSION="${3:?version}"
REPO=diaa-hariri/cloudy
ROOT="$(pwd)"; T="$ROOT/tests/release"
WORK=/opt/cloudy-upgrade; INST="$WORK/cloudy-server"; OUT="$WORK/out"; mkdir -p "$OUT"
export CLOUDY_URL=https://cloudy.test
step() { printf '\n\033[1m### upgrade %s -> %s: %s\033[0m\n' "$FROM" "$VERSION" "$*"; }
mask() { sed -E 's/(token=)[A-Za-z0-9_-]+/\1[masked]/g'; }
dc() { (cd "$INST" && docker compose --project-directory . --env-file images.env --env-file .env --profile https "$@"); }

step "0. machine: ext4 storage volume (loop file), host name"
if ! mountpoint -q /srv/cloudy-storage; then
	truncate -s 40G /mnt/cloudy-storage.img && mkfs.ext4 -q -F /mnt/cloudy-storage.img
	mkdir -p /srv/cloudy-storage && mount -o loop /mnt/cloudy-storage.img /srv/cloudy-storage
fi
grep -q ' cloudy.test$' /etc/hosts || echo '127.0.0.1 cloudy.test' >> /etc/hosts

step "1. published $FROM package and images"
pkg="cloudy-server-v$FROM.tar.gz"
# UPGRADE_PACKAGE_DIR: a package of FROM_VERSION built on this machine from its tag (a version that was never
# published as a package), with images built here too. Otherwise the published files, downloaded anonymously.
unset GH_TOKEN
if [ -n "${UPGRADE_PACKAGE_DIR:-}" ]; then
	cp "$UPGRADE_PACKAGE_DIR/$pkg" "$UPGRADE_PACKAGE_DIR/$pkg.sha256" "$WORK/"
	export CLOUDY_SKIP_PULL=1
else
	unset CLOUDY_SKIP_PULL
	curl -fsSL -o "$WORK/$pkg" "https://github.com/$REPO/releases/download/v$FROM/$pkg"
	curl -fsSL -o "$WORK/$pkg.sha256" "https://github.com/$REPO/releases/download/v$FROM/$pkg.sha256"
fi
(cd "$WORK" && sha256sum -c "$pkg.sha256")
tar -C "$WORK" -xzf "$WORK/$pkg"
[ "$(cat "$INST/VERSION")" = "$FROM" ] || { echo "not the $FROM package"; exit 1; }
# Loopback only: some GitHub runners have a program of their own on 127.0.0.2:443, which blocks 0.0.0.0:443.
install -m 0600 "$INST/.env.example" "$INST/.env"; printf 'CLOUDY_TLS=internal\nCLOUDY_HTTPS_BIND=127.0.0.1\n' >> "$INST/.env"
# Published images, pulled without authentication (no docker login on this runner).
( cd "$INST" && env CLOUDY_YES=1 CLOUDY_PUBLIC_URL=$CLOUDY_URL CLOUDY_HTTPS=caddy \
	CLOUDY_DATA_DIR=/srv/cloudy CLOUDY_STORAGE_DIR=/srv/cloudy-storage/data CLOUDY_BACKUP_DIR=/srv/cloudy-backups \
	CLOUDY_TIMEZONE=Europe/Zurich CLOUDY_ADMIN_EMAIL=owner@cloudy.test ./cloudy install ) > "$OUT/install.log" 2>&1 \
	|| { mask < "$OUT/install.log" | tail -n 40; exit 1; }
mask < "$OUT/install.log" | tail -n 8
(umask 077; grep -o 'https://cloudy.test/invite#token=[A-Za-z0-9_-]*' "$OUT/install.log" > "$OUT/invite")
export CLOUDY_CA_FILE=/srv/cloudy/caddy/data/caddy/pki/authorities/local/root.crt
for _ in $(seq 30); do [ -s "$CLOUDY_CA_FILE" ] && curl -fs --cacert "$CLOUDY_CA_FILE" -o /dev/null "$CLOUDY_URL/api/cloudy/v1/health/ready" && break; sleep 2; done
for i in SERVER EDGE TRANSFER MEDIA OFFICE ML; do
	want="$(sed -n "s/^CLOUDY_IMAGE_$i=//p" "$INST/images.env")"
	if [ -n "${UPGRADE_PACKAGE_DIR:-}" ]; then
		[[ "$want" == cloudy-previous/cloudy-*:"$FROM" ]] || { echo "unexpected image $want"; exit 1; }
		continue
	fi
	[[ "$want" == ghcr.io/$REPO-*:"$FROM"@sha256:* || "$want" == ghcr.io/diaa-hariri/cloudy-*:"$FROM"@sha256:* ]] || { echo "unexpected image $want"; exit 1; }
done
echo "installed $FROM from its ${UPGRADE_PACKAGE_DIR:+locally built }package; images:"; dc images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | sort -u | grep cloudy- || dc images

step "2. first owner, functional suite and persistent data on $FROM"
python3 -I "$T/bootstrap.py" "$(cat "$OUT/invite")" "$OUT/accounts"
CLOUDY_BEFORE_UPDATE=1 python3 -I "$T/verify_install.py" "$OUT/accounts"
python3 -I "$T/persistence.py" seed "$OUT/accounts" "$OUT/persist.json"

step "3. ./cloudy update with the $VERSION candidate package"
new="cloudy-server-v$VERSION.tar.gz"
# CANDIDATE_PACKAGE: a finished package with published images (see install-scenario.sh).
if [ -n "${CANDIDATE_PACKAGE:-}" ]; then
	mkdir -p "$OUT/pkg"; cp "$CANDIDATE_PACKAGE" "$CANDIDATE_PACKAGE.sha256" "$OUT/pkg/"; skip_pull=0
else
	deploy/package/build-package.sh "$VERSION" "$IMAGES" "$OUT/pkg" >/dev/null; skip_pull=1
fi
# The documented command: checksum first, then the update.
documented_update() { # FOLDER
	(cd "$1" && sha256sum -c "$new.sha256") && (cd "$INST" && CLOUDY_SKIP_PULL=$skip_pull ./cloudy update "$1/$new")
}
refused() { # WHAT LOG: the refused update changed nothing
	[ "$(cat "$INST/VERSION")" = "$FROM" ] && ! ls -d /srv/cloudy-backups/snapshots/cloudy-* >/dev/null 2>&1 \
		&& curl -fs --cacert "$CLOUDY_CA_FILE" -o /dev/null "$CLOUDY_URL/api/cloudy/v1/health/ready" \
		|| { echo "$1: something was changed"; mask < "$2" | tail -n 20; exit 1; }
	echo "$1: refused, nothing changed"
}
bad="$OUT/damaged"; mkdir -p "$bad"; cp "$OUT/pkg/$new" "$OUT/pkg/$new.sha256" "$bad/"; printf 'x' >> "$bad/$new"
if documented_update "$bad" > "$OUT/bad1.log" 2>&1; then echo "damaged package accepted by the documented command"; exit 1; fi
refused "damaged package, documented command" "$OUT/bad1.log"
if (cd "$INST" && ./cloudy update "$bad/$new") > "$OUT/bad2.log" 2>&1; then echo "damaged package accepted by ./cloudy update"; exit 1; fi
grep -q "does not match" "$OUT/bad2.log" || { mask < "$OUT/bad2.log"; exit 1; }
refused "damaged package, ./cloudy update of $FROM alone" "$OUT/bad2.log"
rm "$bad/$new.sha256"
if documented_update "$bad" > "$OUT/bad3.log" 2>&1; then echo "package without checksum accepted by the documented command"; exit 1; fi
refused "missing checksum file, documented command" "$OUT/bad3.log"
# The update itself runs the $FROM script (backup, version checks) which hands over to the $VERSION script.
documented_update "$OUT/pkg" > "$OUT/update.log" 2>&1 \
	|| { mask < "$OUT/update.log" | tail -n 40; exit 1; }
mask < "$OUT/update.log" | tail -n 4
[ "$(cat "$INST/VERSION")" = "$VERSION" ] || { echo "VERSION not updated"; exit 1; }
ls -1d /srv/cloudy-backups/snapshots/cloudy-* >/dev/null || { echo "no pre-update backup"; exit 1; }
echo "pre-update backup: $(ls -1d /srv/cloudy-backups/snapshots/cloudy-* | tail -n1)"

step "4. after the update"
export CLOUDY_SKIP_PULL=$skip_pull   # 1: every ./cloudy call uses the candidate images built on this runner
python3 -I "$T/persistence.py" check "$OUT/accounts" "$OUT/persist.json"
python3 -I "$T/verify_install.py" "$OUT/accounts"
python3 -I "$T/admin_access.py" "$OUT/accounts" /srv/cloudy/sites/.cloudy/admin_password
# Every running Cloudy container uses the candidate images.
for svc in web edge transfer media office scanner scanner-ocr; do
	id="$(dc ps -q "$svc")"; img="$(docker inspect -f '{{.Config.Image}}' "$id")"
	[[ "$img" == *":$VERSION" || "$img" == ghcr.io/diaa-hariri/cloudy-*":$VERSION@sha256:"* ]] || { echo "$svc still runs $img"; exit 1; }
done
grep -q "^CLOUDY_TRUSTED_PROXIES=" "$INST/.env" || { echo "trusted proxies not set by the update"; exit 1; }
[ "$(stat -c %u "/srv/cloudy-backups")" = 0 ] || { echo "backup root not root's after the update"; exit 1; }
echo "containers on $VERSION images; trusted proxies $(sed -n 's/^CLOUDY_TRUSTED_PROXIES=//p' "$INST/.env"); backup root owned by root"
bash "$T/security-regressions.sh" "$INST"
( cd "$INST" && ./cloudy doctor ) | tail -n 3

step "5. clean up for the fresh-installation scenario"
dc down -v --remove-orphans > "$WORK/down.log" 2>&1 || { cat "$WORK/down.log"; exit 1; }
rm -rf /srv/cloudy /srv/cloudy-backups /srv/cloudy-storage/data "$WORK"
# The published images were pulled by digest (no tag): remove them by repository to free the runner's disk.
docker image ls -q --filter "reference=ghcr.io/diaa-hariri/cloudy-*" | sort -u | xargs -r docker image rm -f >/dev/null || true
echo; echo "upgrade from $FROM to $VERSION passed"
