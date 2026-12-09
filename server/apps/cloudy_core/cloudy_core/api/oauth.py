"""OAuth 2.0 endpoints for native apps (see cloudy_core.identity.oauth): consent check and approval
from the signed-in web app, token exchange and refresh, revocation."""

from __future__ import annotations

from cloudy_core.api.router import ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import obj, string
from cloudy_core.identity import oauth

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _oauth_error(e: oauth.OAuthError, browser: bool = False) -> ApiResponse:
	# In the signed-in web app a 401 means "your session ended": consent errors answer 400 there.
	status = 400 if browser and e.status == 401 else e.status
	return ApiResponse({"error": e.code, "error_description": e.description}, status, NO_STORE)


def check(r: ApiRequest):
	q = r.query
	try:
		c = oauth.check_request(
			q.get("client_id"), q.get("redirect_uri"), q.get("code_challenge"), q.get("code_challenge_method")
		)
	except oauth.OAuthError as e:
		return _oauth_error(e, browser=True)
	return {"client_id": c.name, "client_name": c.title}


def approve(r: ApiRequest):
	b = r.body
	try:
		url = oauth.authorize(
			r.user,
			b["client_id"],
			b["redirect_uri"],
			b["code_challenge"],
			b.get("code_challenge_method", ""),
			b.get("state"),
			b.get("device_name"),
		)
	except oauth.OAuthError as e:
		return _oauth_error(e, browser=True)
	return {"redirect_to": url}


def token(r: ApiRequest):
	b = r.body or {}
	try:
		grant = b.get("grant_type")
		if grant == "authorization_code":
			result = oauth.exchange_code(
				b.get("client_id"), b.get("code"), b.get("redirect_uri"), b.get("code_verifier")
			)
		elif grant == "refresh_token":
			result = oauth.refresh(b.get("client_id"), b.get("refresh_token"))
		else:
			raise oauth.OAuthError("unsupported_grant_type", "Use authorization_code or refresh_token")
	except oauth.OAuthError as e:
		return _oauth_error(e)
	return ApiResponse(result, 200, NO_STORE)


def revoke(r: ApiRequest):
	oauth.revoke_token((r.body or {}).get("token") or "")
	return ApiResponse({}, 200, NO_STORE)


ANY = {"type": "string", "maxLength": 600, "nullable": True}
ROUTES = (
	Route(
		"GET",
		"oauth/authorize",
		check,
		query=obj(
			{
				"client_id": ANY,
				"redirect_uri": ANY,
				"code_challenge": ANY,
				"code_challenge_method": ANY,
				"state": ANY,
				"device_name": ANY,
				"response_type": ANY,
				# OpenID: preferred interface languages, used by the web sign-in page only.
				"ui_locales": ANY,
			}
		),
		summary="Check an authorization request before asking for consent",
	),
	Route(
		"POST",
		"oauth/authorize",
		approve,
		body=obj(
			{
				"client_id": string(1, 80),
				"redirect_uri": string(1, 500),
				"code_challenge": string(43, 128),
				"code_challenge_method": string(1, 10),
				"state": string(0, 500),
				"device_name": string(0, 80),
			},
			("client_id", "redirect_uri", "code_challenge"),
		),
		summary="Approve a native app (after consent): returns the redirect with a one-time code",
	),
	Route(
		"POST",
		"oauth/token",
		token,
		access="guest",
		body=obj(
			{
				k: ANY
				for k in ("grant_type", "client_id", "code", "redirect_uri", "code_verifier", "refresh_token")
			}
		),
		summary="Exchange a code (PKCE) or a refresh token for tokens",
	),
	Route(
		"POST",
		"oauth/revoke",
		revoke,
		access="guest",
		body=obj({"token": ANY, "token_type_hint": ANY}),
		summary="Revoke a token: signs the app's device out (RFC 7009)",
	),
)
