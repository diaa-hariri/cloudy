#!/usr/bin/env bash
# End-to-end checks through the Cloudy edge: routing, API contract, error format, security headers and
# session handling. Usage: smoke.sh <edge base URL>. Optional: CLOUDY_SMOKE_ADMIN_PASSWORD enables the
# signed-in session checks (the password is never printed).
set -uo pipefail
BASE=${1:-http://127.0.0.1:18410}
API=$BASE/api/cloudy/v1
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
pass=0; fail=0

check() {
	local name=$1 expected=$2 actual=$3
	if [ "$actual" = "$expected" ]; then
		printf '  ok    %s\n' "$name"; pass=$((pass + 1))
	else
		printf '  FAIL  %s (expected %q, got %q)\n' "$name" "$expected" "$actual"; fail=$((fail + 1))
	fi
}

# request <method> <url> [curl args...]: body -> $TMP/body, headers -> $TMP/headers, status echoed
request() {
	local method=$1 url=$2; shift 2
	curl -s -X "$method" -o "$TMP/body" -D "$TMP/headers" -w '%{http_code}' "$@" "$url"
}
header() { grep -i "^$1:" "$TMP/headers" | head -1 | cut -d' ' -f2- | tr -d '\r'; }
# json <dot.path>: print one value of the last response body (e.g. json checks.database)
json() {
	python3 -c 'import json, sys
value = json.load(open(sys.argv[1]))
for key in sys.argv[2].split("."):
	value = value[key]
print(value)' "$TMP/body" "$1" 2>/dev/null
}

echo "smoke tests against $BASE"

check "edge health" 200 "$(request GET "$BASE/edge/health")"

check "live: status" 200 "$(request GET "$API/health/live")"
check "live: body" ok "$(json status)"
check "live: JSON content type" application/json "$(header Content-Type)"
check "live: request id" true "$([ -n "$(header X-Request-Id)" ] && echo true)"
# Frappe appends its own directives (no-cache, must-revalidate, max-age=0); no-store must be among them.
check "live: not cacheable" true "$(header Cache-Control | tr ',' '\n' | grep -qx 'no-store' && echo true)"

check "ready: status" 200 "$(request GET "$API/health/ready")"
for name in database cache queue workers; do check "ready: $name" ok "$(json "checks.$name")"; done

check "session (guest)" False "$(request GET "$API/session" >/dev/null; json authenticated)"

check "unknown route: 404" 404 "$(request GET "$API/does/not/exist")"
check "unknown route: problem+json" application/problem+json "$(header Content-Type)"
check "unknown route: code" not_found "$(json code)"

check "wrong method: 405" 405 "$(request POST "$API/health/live")"
check "wrong method: Allow" GET "$(header Allow)"

check "invalid characters: 404" 404 "$(request GET "$API/health%20live")"
check "outside v1: 404" 404 "$(request GET "$BASE/api/cloudy/v9/health/live")"

# A client must not be able to reach the dispatcher with its own route header.
check "route header injection: 404" 404 "$(request GET "$BASE/api/method/cloudy_core.api.v1.dispatch" -H 'X-Cloudy-Api-Route: health/live')"

request GET "$API/health/live" >/dev/null
check "header: nosniff" nosniff "$(header X-Content-Type-Options)"
check "header: frame options" SAMEORIGIN "$(header X-Frame-Options)"
check "header: no backend banner" nginx "$(header Server)"

check "discovery" 200 "$(request GET "$BASE/.well-known/cloudy")"
check "discovery: service" cloudy "$(json service)"
check "page served by the edge" 200 "$(request GET "$BASE/signin")"
check "guest desk -> emergency sign-in" 302 "$(request GET "$BASE/desk")"
check "generic Frappe API hidden" 404 "$(request GET "$BASE/api/resource/User")"
check "Frappe sign-in refused" 401 "$(request POST "$BASE/api/method/login" -H 'Content-Type: application/json' --data-binary '{"usr":"Administrator","pwd":"not-the-password"}')"

if [ -n "${CLOUDY_SMOKE_ADMIN_PASSWORD:-}" ]; then
	jar="$TMP/cookies"
	# Administrators sign in with a second factor (admin_two_factor_required). RFC 6238 with the
	# standard library only; the secret comes from the environment and is never printed.
	check "sign in: second factor requested" 202 "$(request POST "$API/auth/login" -c "$jar" -H 'Content-Type: application/json' \
		--data-binary @<(printf '{"email":"Administrator","password":%s}' "$(python3 -c 'import json,os; print(json.dumps(os.environ["CLOUDY_SMOKE_ADMIN_PASSWORD"]))')"))"
	challenge="$(json challenge)"
	code="$(python3 -c '
import base64, hashlib, hmac, os, struct, time
key = base64.b32decode(os.environ["CLOUDY_SMOKE_ADMIN_TOTP"].strip())
mac = hmac.new(key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
o = mac[-1] & 15
print("%06d" % ((struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1000000))')"
	check "sign in" 200 "$(request POST "$API/auth/login/two-factor" -c "$jar" -b "$jar" -H 'Content-Type: application/json' \
		--data-binary "{\"challenge\":\"$challenge\",\"code\":\"$code\"}")"
	csrf="$(json csrf_token)"
	check "session (signed in)" 200 "$(request GET "$API/session" -b "$jar")"
	check "session: authenticated" True "$(json authenticated)"
	check "session: admin" True "$(json admin)"
	check "sign out without CSRF token refused" 403 "$(request POST "$API/auth/logout" -b "$jar")"
	check "sign out" 204 "$(request POST "$API/auth/logout" -b "$jar" -c "$jar" -H "X-Frappe-CSRF-Token: $csrf")"
	check "session after sign-out" False "$(request GET "$API/session" -b "$jar" >/dev/null; json authenticated)"
	check "wrong password refused" 401 "$(request POST "$API/auth/login" -H 'Content-Type: application/json' --data-binary '{"email":"Administrator","password":"not-the-password"}')"
else
	echo "  skip  signed-in session checks (CLOUDY_SMOKE_ADMIN_PASSWORD not set)"
fi

echo "smoke: $pass passed, $fail failed"
[ "$fail" = 0 ]
