#!/usr/bin/env bash
# Regression tests for the package vulnerabilities fixed in 0.1.1 (GHSA for 0.1.0), run as root against an
# installed, running Cloudy:
#
#   tests/release/security-regressions.sh INSTALL_DIR [BACKUP_DIR]
#
# A compromised container runs as uid 1000 and can write in the storage folder, sites/ and backups/db. Each test
# plants what such a container could plant, runs the root command that used to follow it, and checks that root
# refused (or replaced the link) and that the files outside Cloudy's folders are unchanged:
#   1. storage area replaced by a symbolic link           (install: chown/chmod through the link)
#   2. nested work folder replaced by a symbolic link      (install)
#   3. storage marker temporary file planted as a link     (install rewrote the marker through it)
#   4. storage marker itself replaced by a link            (install read and replaced it through the link)
#   5. newest database dump replaced by a link             (backup copied the link target)
#   6. backup whose configuration archive holds a link     (restore; must be refused before Cloudy stops)
#   7. X-Forwarded-For / X-Forwarded-Proto on the published port are not believed; from the bundled Caddy they are
set -euo pipefail
INST="$(cd "${1:?install dir}" && pwd)"; BACKUP="${2:-}"
envget() { sed -n "s/^$1=//p" "$INST/.env" | tail -n1; }
S="$(envget CLOUDY_STORAGE_DIR)"; B="$(envget CLOUDY_BACKUP_DIR)"; SUBNET="$(envget CLOUDY_SUBNET)"; SUBNET="${SUBNET:-10.247.71}"
BIND="$(envget CLOUDY_HTTP_BIND)"; BIND="${BIND:-127.0.0.1:8080}"; EDGE="http://127.0.0.1:${BIND##*:}"
CANARY_DIR=/srv/cloudy-canary-dir; CANARY=/srv/cloudy-canary-file; LOG="$(mktemp)"
as() { local uid="$1"; shift; setpriv --reuid="$uid" --regid="$uid" --clear-groups "$@"; }
pass() { printf '  PASS %s\n' "$*"; }
fail() { printf '  FAIL %s\n' "$*"; sed -E 's/(token=)[A-Za-z0-9_-]+/\1[masked]/g' "$LOG" | tail -n 15; exit 1; }
canaries_intact() {
	[ "$(stat -c %u:%g:%a "$CANARY_DIR")" = 0:0:755 ] && [ "$(stat -c %u:%g:%a "$CANARY")" = 0:0:644 ] \
		&& [ "$(cat "$CANARY")" = canary ] && [ -z "$(ls -A "$CANARY_DIR")" ]
}
cloudy() { (cd "$INST" && ./cloudy "$@") > "$LOG" 2>&1; }
ready() { curl -fs -o /dev/null "$EDGE/api/cloudy/v1/health/ready"; }

install -d -m 0755 -o 0 -g 0 "$CANARY_DIR"; rm -rf "${CANARY_DIR:?}"/*
printf canary > "$CANARY"; chown 0:0 "$CANARY"; chmod 0644 "$CANARY"
echo "security regression tests (storage $S, backups $B)"

# 1. storage area -> link
as 1000 mv "$S/tmp" "$S/tmp.saved"; as 1000 ln -s "$CANARY_DIR" "$S/tmp"
if cloudy install; then fail "1. install accepted a storage area that is a symbolic link"; fi
grep -q "not a plain directory" "$LOG" || fail "1. install failed for another reason"
canaries_intact || fail "1. root changed the link target"
as 1000 rm "$S/tmp"; as 1000 mv "$S/tmp.saved" "$S/tmp"
pass "1. storage area replaced by a link: refused, target unchanged"

# 2. nested work folder -> link
as 1000 mv "$S/derived/.work" "$S/derived/.work.saved"; as 1000 ln -s "$CANARY_DIR" "$S/derived/.work"
if cloudy install; then fail "2. install accepted derived/.work as a symbolic link"; fi
canaries_intact || fail "2. root changed the link target"
as 1000 rm "$S/derived/.work"; as 1000 mv "$S/derived/.work.saved" "$S/derived/.work"
pass "2. nested work folder replaced by a link: refused, target unchanged"

# 3. marker temporary file -> link, with a marker that must be rewritten (other filesystem UUID)
uuid="$(findmnt -n -o UUID --target "$S")"
as 1000 python3 -I -c 'import json,sys; p=sys.argv[1]; m=json.load(open(p)); m["fs_uuid"]="00000000-0000-0000-0000-000000000000"; open(p,"w").write(json.dumps(m))' "$S/.cloudy-storage-id"
as 1000 ln -s "$CANARY" "$S/.cloudy-storage-id.tmp"
cloudy install || fail "3. install failed"
canaries_intact || fail "3. root wrote through the planted temporary link"
[ ! -e "$S/.cloudy-storage-id.tmp" ] && [ ! -L "$S/.cloudy-storage-id.tmp" ] || fail "3. temporary link left behind"
[ -f "$S/.cloudy-storage-id" ] && [ ! -L "$S/.cloudy-storage-id" ] && [ "$(stat -c %u "$S/.cloudy-storage-id")" = 1000 ] || fail "3. marker is not a regular file of uid 1000"
python3 -I -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["fs_uuid"].lower()!=sys.argv[2].lower())' "$S/.cloudy-storage-id" "$uuid" || fail "3. marker not rewritten"
pass "3. planted marker temporary link: replaced, marker rewritten, target unchanged"

# 4. marker -> link
as 1000 mv "$S/.cloudy-storage-id" "$S/.cloudy-storage-id.saved"; as 1000 ln -s "$CANARY" "$S/.cloudy-storage-id"
if cloudy install; then fail "4. install accepted a marker that is a symbolic link"; fi
canaries_intact || fail "4. root changed the link target"
as 1000 rm "$S/.cloudy-storage-id"; as 1000 mv "$S/.cloudy-storage-id.saved" "$S/.cloudy-storage-id"
pass "4. marker replaced by a link: refused, target unchanged"
cloudy install || fail "install after tests 1-4"
ready || fail "Cloudy not ready after tests 1-4"

# 5. newest database dump -> link (to a root-only file)
H="$B/db/hourly"; owner="$(stat -c %u "$H")"; link="$H/cloudy-20991231T235959Z.sql.gz"; SECRET=/srv/cloudy-canary-secret
(umask 077; printf 'root-only secret' > "$SECRET"); touch -d '2099-12-31 23:59:59' "$SECRET"   # newest by stat or lstat
# The dump container reaches db/ through its mount; on the host the backup root is root-only (0.1.1), so the
# link is planted as root and given to the folder's owner, exactly as the container would leave it.
ln -s "$SECRET" "$link"; touch -h -d '2099-12-31 23:59:59' "$link"; chown -h "$owner:$owner" "$link"
before="$(ls -1 "$B/snapshots" | sort)"
if cloudy backup; then fail "5. backup copied a dump that is a symbolic link"; fi
grep -q "not a regular file" "$LOG" || fail "5. backup failed for another reason"
for d in $(comm -13 <(echo "$before") <(ls -1 "$B/snapshots" | sort)); do
	! cmp -s "$SECRET" "$B/snapshots/$d/database.sql.gz" || fail "5. the link target was copied into a backup"
	rm -rf "${B:?}/snapshots/$d"
done
rm -f "$link" "$SECRET"
pass "5. newest dump replaced by a link: backup refused, nothing copied"

# 6. restore of a backup whose configuration archive contains a link
if [ -n "$BACKUP" ]; then
	E="$(mktemp -d)"; cp -a "$BACKUP/." "$E/"; X="$(mktemp -d)"
	tar -C "$X" -xf "$E/config.tar"; ln -s /etc/shadow "$X/sites/evil"; tar -C "$X" -cf "$E/config.tar" .
	python3 -I - "$E" <<'PY'
import hashlib, json, os, sys
d = sys.argv[1]; p = os.path.join(d, "manifest.json"); m = json.load(open(p))
b = open(os.path.join(d, "config.tar"), "rb").read()
m["files"]["config.tar"] = {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
json.dump(m, open(p, "w"))
PY
	if cloudy restore "$E" --yes; then fail "6. restore accepted a configuration archive with a link"; fi
	grep -q "symbolic links" "$LOG" || fail "6. restore failed for another reason"
	ready || fail "6. Cloudy was stopped by a refused restore"
	[ ! -e "$(envget CLOUDY_DATA_DIR)/sites/evil" ] || fail "6. the link was restored"
	rm -rf "$E" "$X"
	pass "6. backup with a link in its configuration: refused before stopping, Cloudy still running"
fi

# 7. forwarded headers
probe="regression-probe-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
curl -s -o /dev/null -H "X-Forwarded-For: 203.0.113.9" -H "X-Forwarded-Proto: https" "$EDGE/$probe-direct" || true
if [ "$(envget CLOUDY_HTTPS)" = caddy ]; then
	curl -s --cacert "${CLOUDY_CA_FILE:?}" -o /dev/null -H "X-Forwarded-For: 203.0.113.10" "${CLOUDY_URL:?}/$probe-caddy" || true
fi
sleep 2
lines="$(cd "$INST" && docker compose --project-directory . --env-file images.env --env-file .env logs --no-log-prefix --since 10m edge 2>/dev/null | grep "$probe" || true)"
direct="$(grep -- "-direct" <<<"$lines" | head -n1)"
[ -n "$direct" ] || fail "7. probe not found in the edge log"
case "$direct" in 203.0.113.9*) fail "7. X-Forwarded-For from the published port was believed" ;; esac
if [ "$(envget CLOUDY_HTTPS)" = caddy ]; then
	via="$(grep -- "-caddy" <<<"$lines" | head -n1)"
	[ -n "$via" ] || fail "7. Caddy probe not found in the edge log"
	case "$via" in "$SUBNET.11 "*|203.0.113.10*) fail "7. client address through Caddy wrong: ${via%% *}" ;; esac
	pass "7. forwarded headers: ignored on the published port (${direct%% *}), believed from Caddy (${via%% *})"
else
	pass "7. forwarded headers: ignored on the published port (${direct%% *})"
fi
rm -rf "$CANARY_DIR" "$CANARY" "$LOG"
echo "security regression tests passed"
