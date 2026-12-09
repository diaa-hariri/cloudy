# Mobile apps and server compatibility

The native Cloudy apps (iPhone first, Android later) are **in development and not released**. This page
describes what the server already provides for them, so a Cloudy Server installed today will work with them.

## How an app finds and talks to a server

1. The user types the server's public address. The app reads `GET /.well-known/cloudy` (discovery): service
   name, Cloudy version (`version`), server name, supported API versions (`api.versions`, currently `["v1"]`),
   authentication methods and the sign-in endpoints.
2. Sign-in uses OAuth 2.0 Authorization Code with PKCE (S256) and the app's registered redirect
   (`cloudy://oauth/callback`); the app receives an access token and a rotating refresh token, and appears in
   the user's devices (revocable).
3. All calls use `/api/cloudy/v1/...` (OpenAPI: `docs/api/openapi.json`, also served at
   `/api/cloudy/v1/openapi.json`). Uploads and downloads go through `/transfer/` (tus, signed links).

These steps are part of every release's automated test (tests/release/verify_install.py).

## Compatibility rules

- The API major version (`v1`) changes only with a breaking change; a server can serve several versions during
  a transition. Additions (new fields, new endpoints) do not change the version.
- Apps must read `api.versions` and `version` from discovery and refuse, with a clear message, a server that
  does not offer the API version they need.
- During the 0.x preview, apps and server are released together and the release notes state the minimum
  server version each app needs.

| Cloudy Server | API | Native apps |
|---|---|---|
| 0.1.0, 0.1.1 | v1 | none released yet (iPhone app in development) |
