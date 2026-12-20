# Changelog

All notable changes to Cloudy Server. Versions follow [Semantic Versioning](https://semver.org); during the
0.x preview a minor version may contain breaking changes, always stated here and in the release notes.

## [1.1.0] - 2026-12-20

First release after the 0.1 preview. Update from 0.1.0 or 0.1.1 with `./cloudy update`; see
[docs/releases/v1.1.0.md](docs/releases/v1.1.0.md).

### Added
- Basket (shared shopping lists), Agenda (household appointments) and Tempo (reminders and due dates), with
  application switches for administrators.
- Smart Scan: appointments, reminders and readable file names proposed from scanned documents, read on the
  iPhone or on the server (no external service).
- Integrated eSCL network scanners (Administration › Scanners): new `scanner` and `scanner-ocr` services and
  `cloudy-scanner` image (OCRmyPDF, Tesseract), idle until enabled; spool volume `cloudy_scanner-spool`.
- Shared recipient picker for Drive, Lens album and Partner Sharing.
- Lens: album sync and backup options for the iPhone app, server-side library organisation, Memories, Undo.
- Drive: original modification and creation times; one My Drive per person (database constraint).
- Storage page with real available space per person; server details for administrators.
- Optional push notifications to the iPhone app (`./cloudy apns set | off | status`, `compose.push.yaml`), off by
  default; no key shipped.

### Changed
- The server image contains six apps; setup installs missing apps before the migrations.
- Media memory limit 2048m by default (an unchanged 1536m in `.env` is raised by the update).
- Publication guard: `.p8` and `AuthKey_*` files are refused.

### Known limitations
- Face recognition is not part of the package (no redistributable model).

## [0.1.1] - 2026-12-09

Security maintenance release. Everyone running 0.1.0 should update. No application or database change.

### Security
- `./cloudy` (run as root) no longer follows symbolic links inside folders the containers can write (storage,
  site configuration, database dumps): a compromised container could otherwise have made root change the owner
  of, or overwrite, a file elsewhere on the host during install, update, backup or restore.
- `X-Forwarded-For` / `X-Forwarded-Proto` are believed only from the bundled Caddy, or in `proxy` mode from
  `CLOUDY_TRUSTED_PROXIES` (default: the gateway); before, the gateway was always trusted, so in `caddy` mode a
  local user of the published port could forge a client address.
- Restore checks the backup's configuration archive (no links) before stopping anything.
- The backup folder belongs to root again (only `db/` is the dump container's).

### Fixed
- `./cloudy update --check` reads the release list: GitHub's "latest" release ignores the 0.x pre-releases.

### Tests
- Real upgrade test from the published previous release (package and GHCR images) in CI and before every release.
- Security regression tests for the fixes above (`tests/release/security-regressions.sh`).

## [0.1.0] - 2026-12-09

> **Security notice:** 0.1.0 has the package vulnerabilities fixed in 0.1.1. Update to 0.1.1.

First public release (preview).

### Added
- Cloudy Core: accounts by invitation or created by administrators, two-factor authentication (TOTP, required
  for administrators), devices and sessions, quotas, audit log, OAuth 2.0 + PKCE sign-in for native apps,
  discovery document (`/.well-known/cloudy`), versioned API `/api/cloudy/v1` with OpenAPI description.
- Cloudy Lens: resumable uploads, timeline, albums, favourites, archive, locked folder, places, sharing links,
  duplicate review, trash; optional smart search and text recognition (Apache-2.0 models, downloaded on request).
- Cloudy Drive: folders, uploads and downloads of any size, previews (images, video, PDF, office documents),
  search, sharing links with expiry, trash.
- Web app in English, French and Arabic.
- Self-hosted distribution: Docker Compose package with the `cloudy` administration script (install, update,
  backup, restore, doctor), pinned images on GitHub Container Registry (amd64), optional automatic HTTPS (Caddy),
  hourly database dumps.
- Release verification on clean GitHub-hosted runners: fresh installation, first administrator, functional and
  security suite, container recreation, backup and restore after a complete loss, update, downgrade refusal.

### Known limitations
- Face recognition is not available (no face model with redistribution rights).
- No e-mail delivery: invitation, activation and recovery links are shown to administrators.
- Storage must be on ext4; a fixed reserve of max(20 GiB, 5 %) is kept free.
- amd64 only; native mobile apps not released yet.

[1.1.0]: https://github.com/diaa-hariri/cloudy/releases/tag/v1.1.0
[0.1.1]: https://github.com/diaa-hariri/cloudy/releases/tag/v0.1.1
[0.1.0]: https://github.com/diaa-hariri/cloudy/releases/tag/v0.1.0
