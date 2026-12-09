"""Public discovery document (/.well-known/cloudy) and the launcher's app list.

Clients (the web app now, native apps later) learn from discovery where the API is, how sign-in
works, which pages exist and what the server can do. It contains no account data.
"""

from __future__ import annotations

import cloudy_core
from cloudy_core import apps as app_registry
from cloudy_core.api.router import ApiRequest, Route
from cloudy_core.settings import get_settings
from cloudy_core.storage import status as storage_status

API_BASE = "/api/cloudy/v1"

# Routing contract for the Cloudy web app (Milestone 4). The edge serves these paths itself; tokens
# travel in the URL fragment (#token=...), never in the path or query.
PAGES = {
	"launcher": {"path": "/", "access": "user"},
	"sign_in": {"path": "/signin", "access": "guest"},
	"register": {"path": "/register", "access": "guest"},
	"verify_email": {"path": "/verify-email", "access": "guest", "token": "fragment"},
	"accept_invitation": {"path": "/invite", "access": "guest", "token": "fragment"},
	"recover": {"path": "/recover", "access": "guest"},
	"reset_password": {"path": "/reset", "access": "guest", "token": "fragment"},
	"activate_account": {"path": "/activate", "access": "guest", "token": "fragment"},
	"oauth_consent": {"path": "/oauth/consent", "access": "user"},
	"account": {"path": "/account", "access": "user"},
	"devices": {"path": "/account/devices", "access": "user"},
	"admin": {"path": "/admin", "access": "admin"},
	"emergency_admin": {"path": "/admin/emergency", "access": "guest"},
}


# Languages of the web interface (web/nuxt.config.ts).
UI_LOCALES = ("en", "fr", "ar")


def discovery(_request: ApiRequest):
	settings = get_settings()
	return {
		"service": "cloudy",
		"version": cloudy_core.__version__,
		"server": {"name": settings.server_name},
		"api": {"versions": ["v1"], "base": API_BASE, "openapi": f"{API_BASE}/openapi.json"},
		"auth": {
			"methods": ["password"],
			"second_factors": ["totp"],
			"session": {"type": "cookie", "csrf_header": "X-Frappe-CSRF-Token"},
			# Native apps: OAuth 2.0 authorization code with PKCE (S256), rotating refresh tokens.
			"oauth": {
				"enabled": True,
				"flow": "authorization_code_pkce_s256",
				"authorization_endpoint": "/oauth/authorize",
				"token_endpoint": f"{API_BASE}/oauth/token",
				"revocation_endpoint": f"{API_BASE}/oauth/revoke",
				"code_challenge_methods": ["S256"],
				"token_type": "Bearer",
				# OpenID `ui_locales`: the sign-in page follows the app's language, not the browser's.
				"ui_locales_supported": list(UI_LOCALES),
			},
		},
		"registration": {
			"policy": settings.registration_policy,
			"open": settings.registration_policy == "open",
			"invitations": settings.registration_policy != "admin",
		},
		"apps": [{"id": a["id"], "name": a["name"], "path": a["path"]} for a in app_registry.registry()],
		"pages": PAGES,
		"capabilities": _capabilities(),
	}


def launcher(request: ApiRequest):
	access = app_registry.access_for(request.user)
	return {
		"apps": [
			{"id": a["id"], "name": a["name"], "path": a["path"], "enabled": access[a["id"]]}
			for a in app_registry.registry()
		]
	}


def openapi(_request: ApiRequest):
	from cloudy_core.api.openapi import build

	return build()


ROUTES = (
	Route(
		"GET", "discovery", discovery, access="guest", summary="Discovery document (also /.well-known/cloudy)"
	),
	Route("GET", "openapi.json", openapi, access="guest", summary="This API's OpenAPI description"),
	Route("GET", "apps", launcher, summary="Apps for the launcher, with the user's access"),
)


def _capabilities() -> dict:
	storage = storage_status()
	return {
		"storage": {"ready": storage["ready"]},
		"transfer": {
			"ready": storage["writable"],
			"protocol": "tus/1.0.0",
			"uploads": "/transfer/uploads/",
			"max_upload_bytes": int(get_settings().max_upload_size_gb) * 1_000_000_000,
		},
	}
