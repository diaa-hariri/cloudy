#!/usr/bin/env bash
# Create or update the Cloudy site. Runs in a one-off container of the cloudy-server image
# (`./cloudy install` and `./cloudy update` start it); safe to run again at any time.
#
# Input: the MariaDB root password on stdin (it is never stored in this container or in the running
# services), the transfer keys and the backup password as compose secrets, settings from the environment.
set -euo pipefail

SITE=cloudy.localhost
# Order matters: Core first (the others require it). An installation from before 1.1.0 or 1.4.0 gets the new
# apps installed here, before the migrations.
APPS=(cloudy_core cloudy_lens cloudy_drive cloudy_basket cloudy_agenda cloudy_tempo cloudy_flow)
STATE=sites/.cloudy
: "${CLOUDY_PUBLIC_URL:?CLOUDY_PUBLIC_URL is not set}"
: "${CLOUDY_BACKEND_SCOPE:?CLOUDY_BACKEND_SCOPE is not set}"
TIMEZONE="${CLOUDY_TIMEZONE:-UTC}"

step() { printf '==> %s\n' "$*"; }

IFS= read -r DB_ROOT_PW || true
[ -n "${DB_ROOT_PW:-}" ] || { echo "setup: the database root password is expected on stdin" >&2; exit 1; }
DB_ROOT_PW_FILE="$(mktemp -p /dev/shm)"; trap 'rm -f "$DB_ROOT_PW_FILE"' EXIT
printf '%s' "$DB_ROOT_PW" > "$DB_ROOT_PW_FILE"; unset DB_ROOT_PW
exec </dev/null

umask 077; mkdir -p "$STATE"; umask 022

step "configuration"
bench set-config -g db_host db
bench set-config -g redis_cache redis://valkey-cache:6379
bench set-config -g redis_queue redis://valkey-queue:6379
bench set-config -g redis_socketio redis://valkey-queue:6379
bench set-config -g socketio_port 9000
bench set-config -g webserver_port 8000
# The realtime service checks sessions against the web service directly, not through the public address.
bench set-config -g webserver_host http://web
bench set-config -g developer_mode 0 --parse
bench set-config -g serve_default_site False --parse

if [ ! -f "sites/$SITE/site_config.json" ]; then
	step "create the site (first installation)"
	[ -s "$STATE/admin_password" ] || (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$STATE/admin_password")
	rm -rf "sites/$SITE"
	bench new-site "$SITE" --db-root-username root --db-root-password "$(cat "$DB_ROOT_PW_FILE")" \
		--admin-password "$(cat "$STATE/admin_password")" --mariadb-user-host-login-scope "$CLOUDY_BACKEND_SCOPE"
fi

step "restrict the site's database account to the internal data network"
env/bin/python - "$DB_ROOT_PW_FILE" "$SITE" "$CLOUDY_BACKEND_SCOPE" "$STATE" <<'PY'
import json, os, sys, MySQLdb
pw = open(sys.argv[1]).read().strip(); site, scope, state = sys.argv[2], sys.argv[3], sys.argv[4]
conf = json.load(open(f"sites/{site}/site_config.json")); user = conf.get("db_user") or conf["db_name"]
db = MySQLdb.connect(host="db", user="root", passwd=pw); c = db.cursor()
c.execute("select host from mysql.user where user = %s", (user,))
for (host,) in c.fetchall():
    if host != scope:
        c.execute("rename user %s@%s to %s@%s", (user, host, user, scope))
# Read-only account for the db-backup service (logical dumps), same network restriction.
bpw = open("/run/secrets/db_backup_password").read().strip()
c.execute("create user if not exists 'cloudy_backup'@%s identified by %s", (scope, bpw))
c.execute("alter user 'cloudy_backup'@%s identified by %s", (scope, bpw))
c.execute(f"grant select, show view, trigger, event, lock tables on `{conf['db_name']}`.* to 'cloudy_backup'@%s", (scope,))
db.close()
with open(os.path.join(state, "db_name"), "w") as f:
    f.write(conf["db_name"] + "\n")
PY

step "site settings (production)"
bench --site "$SITE" set-config cloudy_environment production
# Test and clean-up tooling refuses a protected site, whatever its other settings.
bench --site "$SITE" set-config cloudy_protected 1 --parse
bench --site "$SITE" set-config cloudy_mail_mode disabled
bench --site "$SITE" set-config mute_emails 1 --parse
bench --site "$SITE" set-config cloudy_public_url "$CLOUDY_PUBLIC_URL"
bench --site "$SITE" set-config host_name "$CLOUDY_PUBLIC_URL"
bench --site "$SITE" set-config cloudy_trust_forwarded_for 1 --parse
bench --site "$SITE" set-config developer_mode 0 --parse
bench --site "$SITE" set-config allow_tests 0 --parse
bench use "$SITE"

installed="$(bench --site "$SITE" list-apps --format json 2>/dev/null || true)"
for app in "${APPS[@]}"; do
	grep -q "\"$app\"" <<<"$installed" || { step "install $app"; bench --site "$SITE" install-app "$app"; }
done

step "database migrations"
bench --site "$SITE" migrate
bench --site "$SITE" execute cloudy_core.install.configure_transfer --kwargs "{'path': '/run/secrets/core_transfer'}" >/dev/null
bench --site "$SITE" execute frappe.db.set_single_value --args "[\"System Settings\", \"time_zone\", \"$TIMEZONE\"]" >/dev/null

if [ ! -f "$STATE/initial-settings" ]; then
	step "initial Cloudy settings (first installation only; change them later in Administration)"
	# Face recognition stays off: no face model is distributed (see THIRD-PARTY-NOTICES.md).
	# Smart search and text recognition follow CLOUDY_ML (./cloudy ml enable installs their models).
	bench --site "$SITE" execute cloudy_lens.faces.save_settings --kwargs "{'changes': {'enabled': False}}" >/dev/null
	if [ "${CLOUDY_ML:-0}" = 1 ]; then ml=True; else ml=False; fi
	bench --site "$SITE" execute cloudy_lens.clip.save_settings --kwargs "{'changes': {'enabled': $ml}}" >/dev/null
	bench --site "$SITE" execute cloudy_lens.ocr.save_settings --kwargs "{'changes': {'enabled': $ml}}" >/dev/null
	touch "$STATE/initial-settings"
fi

bench --site "$SITE" clear-cache
bench --site "$SITE" enable-scheduler >/dev/null
cp /home/frappe/cloudy/release.json "$STATE/deployed-release.json"
printf '%s %s\n' "$(date -u +%FT%TZ)" "$(python3 -c 'import json; print(json.load(open("/home/frappe/cloudy/release.json"))["version"])')" >> "$STATE/history"
touch "$STATE/setup-complete"
step "setup complete"
