#!/usr/bin/env bash
# Entry point of the cloudy-server image. The role is the first argument (compose.yaml sets it):
#   web        gunicorn (port 8000) behind the Cloudy edge
#   realtime   Frappe socket.io (port 9000)
#   worker     background jobs (RQ)
#   scheduler  scheduled jobs
#   setup      create or migrate the site (database root password on stdin; see setup.sh)
#   bench ...  any bench command (operator use: `./cloudy bench ...`)
# Long-running roles wait until setup has completed once, so a fresh installation starts cleanly.
set -euo pipefail
cd /home/frappe/frappe-bench
SITE=cloudy.localhost

# The sites directory is a bind mount: keep the image-provided files current (they change with each release).
prepare_sites() {
	printf '%s\n' frappe cloudy_core cloudy_lens cloudy_drive cloudy_basket cloudy_agenda cloudy_tempo cloudy_flow > sites/apps.txt
	[ -L sites/assets ] && [ "$(readlink sites/assets)" = ../built-assets ] || { rm -rf sites/assets; ln -s ../built-assets sites/assets; }
	[ -s sites/common_site_config.json ] || echo '{}' > sites/common_site_config.json
}

wait_for_setup() {
	local n=0
	until [ -f sites/.cloudy/setup-complete ] && [ -f "sites/$SITE/site_config.json" ]; do
		[ $((n % 30)) = 0 ] && echo "waiting for setup (./cloudy install or ./cloudy update runs it)"
		n=$((n + 1)); sleep 2
	done
}

role="${1:-web}"; shift || true
# Frappe's socket.io server reads the shared realtime secret from the queue Valkey but never creates it (only
# Python does, lazily): on a fresh or restarted Valkey the first socket of a signed-in user would be refused.
# Create it before serving (Frappe's own function: set if absent, first writer wins). Never printed.
ensure_socket_secret() {
	local _
	for _ in $(seq 30); do
		env/bin/python -c 'import frappe; frappe.init("cloudy.localhost", sites_path="sites"); from frappe.realtime import get_socketio_secret; get_socketio_secret()' \
			>/dev/null 2>&1 && return 0
		sleep 2
	done
	echo "warning: could not prepare the realtime secret (Valkey unreachable?)" >&2
}

case "$role" in
	web)
		prepare_sites; wait_for_setup; ensure_socket_secret
		# ProxyFix trusts exactly one hop, the Cloudy edge (cloudy_wsgi.py). max-requests bounds memory growth.
		exec env/bin/gunicorn --chdir sites --pythonpath /home/frappe/cloudy -b 0.0.0.0:8000 \
			-w "${CLOUDY_WEB_WORKERS:-2}" --threads "${CLOUDY_WEB_THREADS:-4}" -k gthread -t 120 \
			--graceful-timeout 30 --keep-alive 5 --max-requests 2000 --max-requests-jitter 200 \
			--worker-tmp-dir /dev/shm --access-logfile - \
			--access-logformat '%(h)s %(m)s %(U)s %(s)s %(b)s %(M)sms' cloudy_wsgi:application ;;
	realtime) prepare_sites; wait_for_setup; ensure_socket_secret; exec node apps/frappe/socketio.js ;;
	worker) prepare_sites; wait_for_setup; exec bench worker "$@" ;;
	scheduler) prepare_sites; wait_for_setup; exec bench schedule ;;
	setup) prepare_sites; exec bash /home/frappe/cloudy/setup.sh "$@" ;;
	bench) exec bench "$@" ;;
	version) cat /home/frappe/cloudy/release.json ;;
	*) echo "unknown role: $role (web, realtime, worker, scheduler, setup, bench, version)" >&2; exit 2 ;;
esac
