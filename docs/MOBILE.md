# Mobile apps and server compatibility

The native Cloudy app for iPhone is distributed separately through Apple (Android later). This page describes
what the server provides for it.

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
- Apps and server are released together and the release notes state the minimum server version each app needs.
- Lock-screen notifications: see [CONFIGURATION.md](CONFIGURATION.md#push-notifications-iphone).

| Cloudy Server | API | Native apps |
|---|---|---|
| 0.1.0, 0.1.1 | v1 | none released yet (iPhone app in development) |
| 1.5.0 | v1 | iPhone app 1.1 unchanged: it shows the originals. Records of Flow, Basket, Agenda and Tempo gain `i18n`; the session gains `translate`. Links to originals gain `size` and `sha256`; AVI videos are accepted as `video/avi` |
| 1.4.0 | v1 | iPhone app 1.1 unchanged: it does not show Flow, which is used on the web. New endpoints and fields only |
| 1.3.2 | v1 | iPhone app 1.1 unchanged. Security correction and web corrections, no API change (1.3.1 was never packaged) |
| 1.3.0 | v1 | iPhone app 1.1 unchanged. Manual double-sided scanning is administration only; new scanner fields are additions |
| 1.2.0 | v1 | iPhone app 1.1 unchanged. Appointments seen through the optional administrators' view arrive read-only (role `viewer`, with `admin_view` and the owner); app 1.1 shows them read-only, names the owner only on appointments without other people, and its "Remove from my agenda" is refused with a message. Separator sheets are administration only |
| 1.1.0 | v1 | iPhone app 1.1 (Basket, Agenda, Tempo, Smart Scan); discovery lists the optional features (for example `push`) and the app builds the server supports |
