# Changelog

All notable changes to Cloudy Server. Versions follow [Semantic Versioning](https://semver.org); during the
0.x preview a minor version may contain breaking changes, always stated here and in the release notes.

## [1.5.0] - 2026-12-25

Adds optional translation of what people write, the source of videos in Lens, and a Photo Organiser for administrators.
Four new tables and one new account setting; no existing table changes its columns. Update with `./cloudy update`; see [docs/releases/v1.5.0.md](docs/releases/v1.5.0.md).

### Added
- **Translation** in Flow, Basket, Agenda and Tempo between English, French and Arabic: each person reads tasks, lists,
  appointments and reminders in their own language, whoever wrote them. The original is kept unchanged and one tap away;
  search finds both. The model runs on your server and no text leaves it. Off until `./cloudy translate enable`; needs 8 GB
  of memory. Lens and Drive are not translated. See [CONFIGURATION.md](docs/CONFIGURATION.md#translation).
- Administration › Translation: state, queue, pause, daily limit. Everyone can turn translation off for themselves.
- Lens says where a video comes from, how sure it is and why, and takes corrections, which always win. Everything is worked
  out on the server.
- Administration › Photo Organiser: evaluate intelligent albums again, by hand only, with pause, resume and stop.
- Links to originals say the file's size and SHA-256 checksum, so that an app can continue an interrupted download and
  check the result.

### Changed
- Flow and Tempo on the web show details in the same full-height side panel as Agenda.

### Fixed
- AVI videos sent by an iPhone (`video/avi`) were refused. They are accepted and their originals kept unchanged.
- Live changes could stop on open pages when another tab closed or reloaded, until they were reloaded themselves. A live
  connection the server refused was not tried again.
- The Tempo panel slid unevenly in Safari.
- Basket and Tempo on the web could go back to an older state when two changes came within moments of each other.
- Day titles in the Lens timeline of the web app could lie over each other.

## [1.4.0] - 2026-12-25

Adds Cloudy Flow. The API only gains endpoints and fields; no existing table changes its columns. Update with
`./cloudy update`; see [docs/releases/v1.4.0.md](docs/releases/v1.4.0.md).

### Added
- **Cloudy Flow**, an app for tasks and projects: My Day, dates and priorities recognised while typing (English, French,
  Arabic), projects with members, tasks given to one or several people, sprints with a kept result, and a conversation
  with files for each task. Off until an administrator turns it on, like the other apps.
- Archiving a project puts all its tasks to rest without deleting or completing them; restoring brings them back. A project
  with tasks in a sprint that is prepared or running cannot be archived.
- An app switcher in the sidebar of the web app on wide screens.

### Fixed
- Hints in empty fields had too little contrast in the light and dark themes.

## [1.3.2] - 2026-12-24

Security release; includes everything in 1.3.1. No database or API change. Everyone should update with
`./cloudy update`; see [docs/releases/v1.3.2.md](docs/releases/v1.3.2.md).

### Security
- Functions of the underlying Frappe framework could be called through the Cloudy API address with the `cmd` request
  parameter, past Cloudy's access policy: with a session, those Frappe opens to every signed-in user (for example its
  file upload); without one, those it opens to visitors. Frappe's own permission checks still applied. `cmd` is now
  refused. Affected: 1.3.0 and earlier, and the 1.3.1 source.
- Transfer, media and document services are built with Go 1.27.5 (security fixes of the Go standard library).

### Changed
- Installation and update instructions name packages that exist. The upgrade test starts from the newest older release
  with an installation package and fails if there is none.

## [1.3.1] - 2026-12-24

Source tag only, never published as a package: its changes are part of 1.3.2.

Corrections to the web app. No database or API change.

### Fixed
- Lens in phone and tablet browsers: dragging the date handle through a large library no longer moves the whole page
  under the finger, which could use a lot of memory in Safari. While scrolling very fast, new thumbnails wait, then
  those on screen load first; months that failed to load are requested again.
- Lens viewer: a photo or video opens with the information panel closed; the panel stays open while moving between
  items, and a late answer never appears on another item.
- `/admin/emergency` works in a browser that is already signed in to Cloudy (it answered "Invalid CSRF token").

### Known issues
- Safari on iPhone may still close the page when returning to the top from deep in a very large Lens library by tapping
  the status bar.
- The server refuses AVI videos sent as `video/avi`, the name the iPhone uses.

## [1.3.0] - 2026-12-21

Feature release. Update with `./cloudy update`; see [docs/releases/v1.3.0.md](docs/releases/v1.3.0.md).

### Added
- Manual double-sided scanning for integrated scanners with a one-sided feeder: a per-scanner setting (off by
  default) and a printable A4 duplex control sheet with QR codes (French, English and Arabic on one page) in
  Administration › Scanners. Put the sheet on top and scan the fronts; then turn the stack over and scan it again
  without the sheet within the waiting time (120 s by default, 30–600). Both passes become one PDF in reading
  order, read and named like any scan. Separator sheets are ignored for that document only.
- Safety checks before the passes are joined: same page count, no control sheet in the second pass, unchanged
  scanner settings, and not the same sides scanned twice. Otherwise every page is kept and the administration
  offers "File each pass separately", "Assemble anyway" (only where it is safe) or "Discard" (with confirmation).
- Optional calibration pages (A4, printed double-sided) measure in which order and orientation a scanner returns
  the backs; the result can be applied with one click.

### Changed
- Scanner worker and OCR service 1.3.0. API additions only (`v1`): `duplex`, `duplex_order`, `duplex_rotation`,
  `duplex_wait` on scanners, `POST admin/scanners/{id}/duplex/{session}/{action}`, discovery feature
  `scanner.duplex_v1`. The scanner status reports whether a device advertises automatic duplex (not used yet).

## [1.2.0] - 2026-12-21

Security and feature release. Everyone running 0.1.0, 0.1.1 or 1.1.0 should update. Update with
`./cloudy update`; see [docs/releases/v1.2.0.md](docs/releases/v1.2.0.md).

### Security
- Public Lens album links could still serve photos that were moved to the Locked Folder after the link was created:
  the listing hid them, but a single download by item id and the album ZIP still delivered them. One visibility
  rule (not trashed, not a Live Photo motion part on its own, not in the Locked Folder) now applies to the link
  listing, single downloads, ZIPs and the transfer service's re-check, so URLs issued earlier stop working within
  seconds. ZIPs (owner, member or link) never contain Locked Folder items. Severity medium (CVSS 3.1 5.9,
  AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:N/A:N). Affected: v0.1.0, v0.1.1, v1.1.0. Drive links were not affected.

### Added
- Separator sheets for integrated scanners: a per-scanner setting (off by default) and a printable A4 sheet with
  QR codes (English, French, Arabic) in Administration › Scanners. A feed with sheets between documents becomes one
  PDF per document, each named like any scan; when a sheet cannot be read with certainty, the whole feed is filed
  as one PDF, as before. Detection runs in the network-less `scanner-ocr` service (zxing-cpp added to the
  `cloudy-scanner` image).
- Agenda: optional setting "Allow administrators to view all appointments" (Administration › Agenda, off by
  default). Administrators (two-factor authentication met) who use Agenda then also see everyone's appointments,
  read-only and with the owner's name; they cannot change, delete or leave them, and sharing, reminders and
  notifications are unchanged. Changes to the setting are audited.

### Changed
- Password recovery: when the server cannot send e-mail, the page says that an administrator provides the new
  password link instead of promising a message (discovery `capabilities.account_email`).
- Scanner worker and OCR service 1.2.0. API additions only (`v1`): `admin_view` on Agenda events, `admin/agenda`,
  `separation` on scanners, discovery features `agenda.admin_view_v1` and `scanner.separation_v1`.

### Notes
- 1.1.1 was the maintainer's own deployment of the security fix and was not published as a package; 1.2.0
  contains it.
- The iPhone app 1.1 works with this server unchanged (see [docs/MOBILE.md](docs/MOBILE.md)).

## [1.1.0] - 2026-12-20

> **Security:** public Lens album links could still serve photos moved to the Locked Folder after the link was created (single download and album ZIP); fixed in 1.2.0. Affected: v0.1.0 to v1.1.0. Update to 1.2.0; see the [1.2.0 release notes](https://github.com/diaa-hariri/cloudy/blob/v1.2.0/docs/releases/v1.2.0.md#security).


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

> **Security:** public Lens album links could still serve photos moved to the Locked Folder after the link was created (single download and album ZIP); fixed in 1.2.0. Affected: v0.1.0 to v1.1.0. Update to 1.2.0; see the [1.2.0 release notes](https://github.com/diaa-hariri/cloudy/blob/v1.2.0/docs/releases/v1.2.0.md#security).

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

> **Security notice:** 0.1.0 has the package vulnerabilities fixed in 0.1.1 and the album link issue fixed in 1.2.0. Update to 1.2.0.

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

[1.2.0]: https://github.com/diaa-hariri/cloudy/releases/tag/v1.2.0
[1.1.0]: https://github.com/diaa-hariri/cloudy/releases/tag/v1.1.0
[0.1.1]: https://github.com/diaa-hariri/cloudy/releases/tag/v0.1.1
[0.1.0]: https://github.com/diaa-hariri/cloudy/releases/tag/v0.1.0
