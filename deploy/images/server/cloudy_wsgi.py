"""WSGI entry for gunicorn: Frappe's application behind exactly one trusted proxy (the Cloudy edge).

Forwarded headers are honoured ONLY for connections from the edge's fixed address (CLOUDY_EDGE_IP, set in
compose.yaml); for every other peer (workers on the internal network, health checks) all X-Forwarded-* and
Forwarded headers are removed before Frappe or Cloudy (cloudy_core.net.client_ip) can see them, so no other
container can choose the client address or the scheme. For edge requests this matches `bench serve --proxy`
(the edge overwrites X-Forwarded-For/-Proto and clears Host/Port/Prefix), so session cookies are Secure.
"""
import os

from werkzeug.middleware.proxy_fix import ProxyFix

import frappe.app

EDGE_IP = os.environ["CLOUDY_EDGE_IP"]
_FORWARDED = ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_X_FORWARDED_HOST", "HTTP_X_FORWARDED_PORT",
              "HTTP_X_FORWARDED_PREFIX", "HTTP_FORWARDED")
_behind_edge = ProxyFix(frappe.app.application, x_for=1, x_proto=1, x_host=0, x_port=0, x_prefix=0)


def application(environ, start_response):
	if environ.get("REMOTE_ADDR") == EDGE_IP:
		return _behind_edge(environ, start_response)
	for key in _FORWARDED:
		environ.pop(key, None)
	return frappe.app.application(environ, start_response)
