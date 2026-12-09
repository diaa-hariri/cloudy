#!/bin/sh
# Render the edge configuration and start nginx (read-only root filesystem: the result goes to /tmp).
# CLOUDY_TRUSTED_PROXIES: space-separated addresses whose X-Forwarded-For / X-Forwarded-Proto are believed:
# the gateway of the edge network (a reverse proxy on the host reaching the published port) and the
# optional Caddy container. Requests from any other address keep their own address and scheme.
set -eu
: "${CLOUDY_TRUSTED_PROXIES:?CLOUDY_TRUSTED_PROXIES is not set}"
for ip in $CLOUDY_TRUSTED_PROXIES; do
	echo "$ip" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || { echo "edge: invalid trusted proxy address: $ip" >&2; exit 1; }
done
awk -v proxies="$CLOUDY_TRUSTED_PROXIES" '
	/__TRUSTED_PROXY__/ { n = split(proxies, p, " "); for (i = 1; i <= n; i++) { line = $0; gsub(/__TRUSTED_PROXY__/, p[i], line); print line } next }
	{ print }
' /etc/cloudy/nginx.conf.template > /tmp/nginx.conf
nginx -t -q -c /tmp/nginx.conf
exec nginx -c /tmp/nginx.conf -g 'daemon off;'
