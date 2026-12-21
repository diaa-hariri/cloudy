"""Public discovery document (/.well-known/cloudy) and the launcher's app list.

Clients (the web app now, native apps later) learn from discovery where the API is, how sign-in
works, which pages exist and what the server can do. It contains no account data.
"""

from __future__ import annotations

import frappe

import cloudy_core
from cloudy_core import apps as app_registry
from cloudy_core.api.router import ApiRequest, Route
from cloudy_core.api.schema import nullable, result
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
				# OpenID `max_age` (at most 600 s): a fresh sign-in, e.g. to delete the account from an app.
				"max_age_supported": True,
			},
		},
		"registration": {
			"policy": settings.registration_policy,
			"open": settings.registration_policy == "open",
			"invitations": settings.registration_policy != "admin",
		},
		# `enabled`: turned on for this installation (D-189); whether a person may use it is in their session.
		"apps": [
			{
				"id": a["id"],
				"name": a["name"],
				"path": a["path"],
				"features": sorted(a.get("features") or ()),
				"enabled": app_registry.enabled(a["id"]),
			}
			for a in app_registry.registry()
		],
		"pages": PAGES,
		"capabilities": _capabilities(),
		"clients": _clients(),
	}


def launcher(request: ApiRequest):
	"""`enabled`: the person can use the app (it is on and they hold its role); `on`: the app is turned on for
	this installation (D-189); `admins`: who can change that, for the read-only Settings > Applications."""
	from cloudy_core.api.apps import _admins

	access = app_registry.access_for(request.user)
	on = app_registry.states()
	return {
		"apps": [
			{
				"id": a["id"],
				"name": a["name"],
				"path": a["path"],
				"enabled": access[a["id"]],
				"on": on[a["id"]],
			}
			for a in app_registry.registry()
		],
		"admins": _admins(),
	}


def openapi(_request: ApiRequest):
	from cloudy_core.api.openapi import build

	return build()


_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_STRINGS = {"type": "array", "items": _STR}
DISCOVERY_SCHEMA = result(
	{
		"service": {"const": "cloudy"},
		"version": _STR,
		"server": result({"name": _STR}),
		"api": result({"versions": _STRINGS, "base": _STR, "openapi": _STR}),
		"auth": result(
			{
				"methods": _STRINGS,
				"second_factors": _STRINGS,
				"session": result({"type": _STR, "csrf_header": _STR}),
				"oauth": result(
					{
						"enabled": _BOOL,
						"flow": _STR,
						"authorization_endpoint": _STR,
						"token_endpoint": _STR,
						"revocation_endpoint": _STR,
						"code_challenge_methods": _STRINGS,
						"token_type": _STR,
						"ui_locales_supported": _STRINGS,
						"max_age_supported": _BOOL,
					}
				),
			}
		),
		"registration": result({"policy": _STR, "open": _BOOL, "invitations": _BOOL}),
		"apps": {
			"type": "array",
			"items": result(
				{"id": _STR, "name": _STR, "path": _STR, "features": _STRINGS, "enabled": _BOOL},
				("id", "name", "path", "features"),
			),
		},
		"pages": {
			"type": "object",
			"additionalProperties": result({"path": _STR, "access": _STR}, ("path", "access")),
		},
		"capabilities": result(
			{
				"features": {**_STRINGS, "description": "Optional contracts, such as lens.match_v1"},
				"account_email": {
					**_BOOL,
					"description": "Account e-mail (password reset links) is delivered",
				},
				"storage": result({"ready": _BOOL}),
				"transfer": result(
					{
						"ready": _BOOL,
						"protocol": _STR,
						"uploads": _STR,
						"max_upload_bytes": {"type": "integer"},
					}
				),
			}
		),
		"clients": result(
			{
				"ios": result(
					{
						"minimum_build": nullable({"type": "integer"}),
						"latest_build": nullable({"type": "integer"}),
						"update_url": nullable(_STR),
					}
				)
			}
		),
	}
)

ROUTES = (
	Route(
		"GET",
		"discovery",
		discovery,
		access="guest",
		summary="Discovery document (also /.well-known/cloudy)",
		response=DISCOVERY_SCHEMA,
	),
	Route("GET", "openapi.json", openapi, access="guest", summary="This API's OpenAPI description"),
	Route(
		"GET",
		"apps",
		launcher,
		summary="Apps for the launcher, with the user's access",
		response=result(
			{
				"apps": {
					"type": "array",
					"items": result(
						{"id": _STR, "name": _STR, "path": _STR, "enabled": _BOOL, "on": _BOOL},
						("id", "name", "path", "enabled"),
					),
				},
				"admins": _STRINGS,
			},
			("apps",),
		),
	),
)


# Optional contracts newer clients may use; an absent name means the server predates it, so a client hides
# the feature instead of failing. Apps declare their own in their `cloudy_apps` entry ("features").
# oauth.companion_share: oauth/companion takes a purpose (files, share), one family each; an older server would
# treat a share grant as the Files one and end the Files extension's tokens.
# apps_v1: Settings > Applications, `app_disabled` errors and `app_states` in the session (D-189).
# scan.lang_v1: scan/analyses takes `lang`, the language the app shows, for proposed titles and names.
# scanner.separation_v1: integrated scanners take `separation` (separator sheets, D-200; administration only).
# scanner.duplex_v1: integrated scanners take `duplex` (QR-controlled manual duplex, D-202; administration only).
CORE_FEATURES = (
	"storage_summary_v2",
	"oauth.companion_share",
	"apps_v1",
	"scan.lang_v1",
	"scanner.separation_v1",
	"scanner.duplex_v1",
)


def _clients() -> dict:
	"""Native app builds this server works with. `minimum_build`: older builds are told to update before
	signing in (a server that drops an API they use); `latest_build`: newer builds exist (a gentle notice);
	`update_url`: where to get them. Set per installation in site_config (`cloudy_ios_minimum_build`,
	`cloudy_ios_latest_build`, `cloudy_ios_update_url`); absent means no requirement. This release keeps
	build 92, the first public build, working."""
	conf = frappe.conf

	def build(key: str) -> int | None:
		value = conf.get(key)
		return (
			int(value) if isinstance(value, int | str) and str(value).isdigit() and int(value) > 0 else None
		)

	url = conf.get("cloudy_ios_update_url")
	url = url if isinstance(url, str) and url.startswith("https://apps.apple.com/") else None
	return {
		"ios": {
			"minimum_build": build("cloudy_ios_minimum_build"),
			"latest_build": build("cloudy_ios_latest_build"),
			"update_url": url,
		}
	}


def _capabilities() -> dict:
	storage = storage_status()
	features = set(CORE_FEATURES)
	from cloudy_core import push

	if push.enabled():
		features.add("push")  # lock-screen alerts can be turned on in the apps
	for a in app_registry.registry():
		features.update(f"{a['id']}.{f}" for f in a.get("features") or ())
	from cloudy_core import mail

	return {
		"features": sorted(features),
		# Whether account e-mail (password reset, verification) can reach people (CLD-03): when it cannot,
		# the sign-in pages send people to an administrator instead of promising a message.
		"account_email": mail.mode() != "disabled",
		"storage": {"ready": storage["ready"]},
		"transfer": {
			"ready": storage["writable"],
			"protocol": "tus/1.0.0",
			"uploads": "/transfer/uploads/",
			"max_upload_bytes": int(get_settings().max_upload_size_gb) * 1_000_000_000,
		},
	}
