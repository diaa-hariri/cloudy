<p align="center"><img src="docs/images/cloudy-lockup.svg" alt="Cloudy" width="220"></p>

<p align="center"><b>Your photos and files, on your own server.</b><br>
<a href="https://cloudy.hariri.ch">Website</a> · <a href="docs/INSTALL.md">Install</a> · <a href="https://cloudy.hariri.ch/en/docs/">Documentation</a> · <a href="https://github.com/diaa-hariri/cloudy/releases">Releases</a> · <a href="SECURITY.md">Security</a></p>

---

Cloudy is an independent, personal, non-commercial, self-hosted cloud. You install **Cloudy Server** on a
machine you control; it keeps your photos, videos and documents in your own storage, with your own accounts,
and nothing is sent to anyone else. There is no hosted Cloudy service and no subscription.

> **Status: v1.5.0.** Optional translation in Flow, Basket, Agenda and Tempo, on your own server, and corrections to Lens
> (see the [release notes](docs/releases/v1.5.0.md)). Cloudy is used and tested, but it is maintained by one
> person: keep independent backups.

![Cloudy Lens](docs/images/lens-photos-light-1440.webp)
<sub>Screenshots with synthetic sample content, from the official website. Face recognition ("People") is not enabled in this release.</sub>

## What it does

**Cloudy Lens**: photos and videos. Upload from the browser (resumable, large files), a timeline sorted by date,
albums, favourites, archive, a locked folder, places on a map, sharing links, duplicate review, trash. Optional:
smart search ("beach at sunset") and text recognition in photos, running on your server.

**Cloudy Drive**: files and folders. Uploads and downloads of any size, previews of photos, videos, PDF and
office documents, search, sharing with people of your Cloudy and links with expiry, trash and restore. Files keep
their original modification times. Network scanners can send their documents straight into Drive as searchable
PDFs, read on your server.

**Cloudy Basket, Agenda and Tempo**: shared shopping lists, appointments for the household, and reminders and
due dates. Administrators choose which apps are available. **Smart Scan** reads a letter or an appointment card
(on the iPhone, or on your server) and proposes the appointment, the reminder or a readable file name; no
external AI service is involved.

**Cloudy Flow**: tasks and projects. Your day, projects shared with people of your Cloudy, sprints, and a conversation
with files next to each task. Off until an administrator turns it on; used on the web.

**Cloudy Core**: accounts and security. Invitations or administrator-created accounts, two-factor authentication
(required for administrators), devices and sessions, storage quotas, an audit log, and a sign-in for native apps
(OAuth 2.0 with PKCE). Web interface in English, French and Arabic.

| Drive | Home |
|---|---|
| ![Drive](docs/images/drive-home-light-1440.webp) | ![Home](docs/images/home-light-1440.webp) |

## How it works

Each installation is independent: its own address, database, storage, accounts, security settings and backups.
Cloudy Server is a set of containers started by Docker Compose: Cloudy Core, Lens, Drive, Basket, Agenda,
Tempo and Flow (Frappe v16 apps), MariaDB, Valkey, a transfer service for uploads and downloads (Go, tus), isolated workers
for thumbnails, video and document previews, the integrated scanner services (idle until enabled), an edge
serving the web app, and optional HTTPS with automatic certificates (Caddy).
Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Requirements (summary)

| | Minimum | Recommended |
|---|---|---|
| System | 64-bit Linux (x86_64) with Docker Engine 24+ and Compose 2.24+ | Ubuntu 24.04 LTS or Debian 12/13 |
| CPU / memory | 2 cores, 4 GB | 4 cores, 8 GB (more for large video libraries or smart search) |
| Storage | ext4 filesystem with your data **plus 21 GiB free** | a dedicated ext4 disk, sized for your library ×1.2 |

Cloudy always keeps max(20 GiB, 5 %) of the storage disk free. ARM64 (for example Raspberry Pi) is not supported
yet. Full details: [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md).

## Quick installation

On a server with Docker installed, as root:

```bash
mkdir -p /opt/cloudy && cd /opt/cloudy
curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v1.5.0/cloudy-server-v1.5.0.tar.gz
curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v1.5.0/cloudy-server-v1.5.0.tar.gz.sha256
sha256sum -c cloudy-server-v1.5.0.tar.gz.sha256
tar -xzf cloudy-server-v1.5.0.tar.gz && cd cloudy-server
less cloudy                 # read what you are about to run
sudo ./cloudy install
```

The installer checks the machine, asks for your address and folders, generates secrets, starts Cloudy and prints
a one-time link for the first administrator. Read [docs/INSTALL.md](docs/INSTALL.md) first (DNS, HTTPS, storage).

## Updates

Releases are published here on GitHub, with release notes, checksums and pinned container images
(`ghcr.io/diaa-hariri/cloudy-*`). Nothing updates by itself: `sudo ./cloudy update --check` tells you whether a
new release exists, and `sudo ./cloudy update cloudy-server-vX.Y.Z.tar.gz` makes a backup, installs it and runs
the database migrations. See [docs/UPGRADE.md](docs/UPGRADE.md). Watch the repository (Releases only) to be told.

## Mobile apps

The Cloudy iPhone app connects to your own server's address; it is distributed separately through Apple, and
availability is announced on [cloudy.hariri.ch](https://cloudy.hariri.ch). Its 1.1 version uses the new apps
of server 1.1.0 and works with every release since. Lock-screen notifications reach it only from servers configured with its publisher's key
(`./cloudy apns`, see [CONFIGURATION.md](docs/CONFIGURATION.md)); other installations show notifications in the
app. The web app works in mobile browsers; an Android app is planned for later.

## Documentation

[Install](docs/INSTALL.md) · [Requirements](docs/REQUIREMENTS.md) · [Configuration](docs/CONFIGURATION.md) ·
[HTTPS](docs/HTTPS.md) · [Backup and restore](docs/BACKUP.md) · [Upgrade](docs/UPGRADE.md) ·
[Troubleshooting](docs/TROUBLESHOOTING.md) · [Architecture](docs/ARCHITECTURE.md) ·
[Mobile compatibility](docs/MOBILE.md) · [Changelog](CHANGELOG.md) · [Website documentation](https://cloudy.hariri.ch/en/docs/)

A public demonstration server exists for testers and app review (https://demo.cloudy.hariri.ch, accounts on
request). It runs on a small machine, so smart search, text recognition and face recognition are off there.

## Problems, ideas, security

- Bugs and feature requests: [GitHub issues](https://github.com/diaa-hariri/cloudy/issues) (templates provided).
- Security vulnerabilities: **not** in public issues. Write to diaa@hariri.ch, see [SECURITY.md](SECURITY.md).
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

Cloudy is free and open-source software under the [GNU Affero General Public License v3.0](LICENSE)
(AGPL-3.0-only). If you run a modified version for others over a network, you must offer them its source code.
Third-party components keep their own licences: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

Copyright © 2026 Diaa Al Hariri.
