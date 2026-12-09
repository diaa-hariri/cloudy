#!/usr/bin/env bash
# Logical backups of the development site database (D-110), run by the db-backup service.
#
#   db_backup.sh serve   at start (if the newest dump is older than 55 minutes), then every hour
#   db_backup.sh once    one dump now
#
# Each run writes hourly/cloudy-<UTC stamp>.sql.gz atomically (mariadb-dump --single-transaction: a
# consistent snapshot without locking writers), checks it (gzip integrity and the dump's completion
# trailer), links the first dump of each day into daily/, then keeps the newest KEEP_HOURLY hourly and
# KEEP_DAILY daily dumps. status/last-success or status/last-failure record the outcome.
# The dump names no database (no CREATE DATABASE or USE): a restore always chooses its target.
set -euo pipefail
umask 077

DEST=/backups
KEEP_HOURLY="${KEEP_HOURLY:-48}"
KEEP_DAILY="${KEEP_DAILY:-30}"
: "${BACKUP_DATABASE:?BACKUP_DATABASE is not set (cloudy.sh db-backup-init writes it)}"

log() { printf '%s db-backup: %s\n' "$(date -u +%FT%TZ)" "$*"; }

dump() {
	local stamp day tmp out
	stamp="$(date -u +%Y%m%dT%H%M%SZ)"
	day="${stamp:0:8}"
	mkdir -p "$DEST/hourly" "$DEST/daily" "$DEST/status"
	# One dump at a time (the service and `cloudy.sh db-backup` may overlap); the lock ends with the subshell.
	exec 9> "$DEST/status/.lock"
	flock 9
	find "$DEST/hourly" -name '.partial-*' -mmin +60 -delete  # left behind by an interrupted run
	out="$DEST/hourly/cloudy-$stamp.sql.gz"
	tmp="$DEST/hourly/.partial-$stamp.sql.gz"
	if ! MYSQL_PWD="$(cat /run/secrets/db_backup_password)" mariadb-dump -h db -u cloudy_backup \
		--single-transaction --quick --triggers --events --hex-blob \
		--default-character-set=utf8mb4 "$BACKUP_DATABASE" | gzip -6 > "$tmp"; then
		rm -f "$tmp"
		printf '%s dump failed\n' "$stamp" > "$DEST/status/last-failure"
		log "dump failed"
		return 1
	fi
	if ! gzip -t "$tmp" || ! gzip -dc "$tmp" | tail -n 1 | grep -q '^-- Dump completed'; then
		rm -f "$tmp"
		printf '%s verification failed\n' "$stamp" > "$DEST/status/last-failure"
		log "verification failed"
		return 1
	fi
	mv "$tmp" "$out"
	compgen -G "$DEST/daily/cloudy-$day*.sql.gz" > /dev/null || ln "$out" "$DEST/daily/cloudy-$stamp.sql.gz"
	ls -1t "$DEST"/hourly/cloudy-*.sql.gz | tail -n +"$((KEEP_HOURLY + 1))" | xargs -r rm -f
	ls -1t "$DEST"/daily/cloudy-*.sql.gz | tail -n +"$((KEEP_DAILY + 1))" | xargs -r rm -f
	printf '%s %s %s\n' "$stamp" "$(stat -c %s "$out")" "${out#"$DEST"/}" > "$DEST/status/last-success"
	log "wrote ${out#"$DEST"/} ($(stat -c %s "$out") bytes)"
}

fresh() {
	local newest
	newest="$(ls -1t "$DEST"/hourly/cloudy-*.sql.gz 2> /dev/null | head -n 1 || true)"
	[ -n "$newest" ] && [ $(($(date +%s) - $(stat -c %Y "$newest"))) -lt 3300 ]
}

case "${1:-serve}" in
	once) (dump) ;;
	serve)
		log "started (hourly; keeps $KEEP_HOURLY hourly and $KEEP_DAILY daily dumps)"
		fresh || (dump) || true
		while true; do
			# Wake two minutes past each full hour.
			sleep $((3600 - $(date +%s) % 3600 + 120))
			(dump) || true
		done
		;;
	*)
		echo "usage: db_backup.sh serve|once" >&2
		exit 2
		;;
esac
