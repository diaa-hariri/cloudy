# Installing Cloudy Server

This guide installs Cloudy Server v1.5.0 from its release package on a Linux server. It takes about
15 minutes, most of it downloading container images (about 5 GB).

## 1. Prerequisites

- A 64-bit **x86_64** Linux server you control (physical, virtual or cloud), meeting
  [REQUIREMENTS.md](REQUIREMENTS.md). Ubuntu 24.04 LTS and Debian 12/13 are the tested families.
- **Docker Engine 24+ with the Compose plugin 2.24+**. Install it from Docker's official repository
  (https://docs.docker.com/engine/install/), then check: `docker version` and `docker compose version`.
- `python3`, `curl`, `tar` and `findmnt` (present on Ubuntu and Debian; otherwise `apt install python3 curl util-linux`).
- An **ext4** filesystem for your photos and files with more than 21 GiB free beyond your data (see
  [REQUIREMENTS.md](REQUIREMENTS.md#storage)).
- For access from the internet: a domain name (for example `cloud.example.org`) whose DNS `A` (and `AAAA`)
  record points to the server, and ports **80 and 443** reachable. For home use only, see
  [HTTPS.md](HTTPS.md) for the alternatives.

## 2. Download and verify the package

```bash
sudo mkdir -p /opt/cloudy && cd /opt/cloudy
sudo curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v1.5.0/cloudy-server-v1.5.0.tar.gz
sudo curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v1.5.0/cloudy-server-v1.5.0.tar.gz.sha256
sha256sum -c cloudy-server-v1.5.0.tar.gz.sha256        # must print: OK
sudo tar -xzf cloudy-server-v1.5.0.tar.gz && cd cloudy-server
```

The package contains `compose.yaml`, `images.env` (the container images of this release, pinned by digest),
`.env.example` (settings), the `cloudy` administration script and its helpers. Read `cloudy` before running it:
it is plain Bash, and nothing is downloaded and executed from elsewhere.

## 3. Install

```bash
sudo ./cloudy install
```

The installer:

1. checks the system (Linux x86_64, Docker and Compose versions, memory, CPU);
2. asks for the **public address** (`https://cloud.example.org`), the **HTTPS mode**, the **data**, **storage**
   and **backup** folders and the **time zone**, and writes them to `.env` (you can also prepare `.env` from
   `.env.example` beforehand; values already in `.env` are not asked again);
3. checks that the storage folder is on ext4 with enough free space, creates the folders with the right owners
   and marks the storage volume;
4. downloads the images and creates the scanner services' spool volume (`cloudy_scanner-spool`);
5. generates the secrets once (database passwords, transfer keys) in `secrets/`, readable by root only;
6. creates the database and the site with its seven apps, runs the migrations;
7. starts every service, waits until Cloudy answers, and asks for the **first administrator's e-mail address**.

At the end it prints a one-time **invitation link** for that administrator. Open it, choose a name and a
password, then enrol **two-factor authentication** (an authenticator app): Cloudy requires it before giving
administrator rights.

Running `sudo ./cloudy install` again is safe: it reuses `.env` and `secrets/`, never deletes data, and applies
changed settings.

### Non-interactive installation

Every question can be answered with an environment variable (the same names as in `.env`):

```bash
sudo CLOUDY_YES=1 CLOUDY_PUBLIC_URL=https://cloud.example.org CLOUDY_HTTPS=caddy \
     CLOUDY_DATA_DIR=/srv/cloudy CLOUDY_STORAGE_DIR=/mnt/photos/cloudy CLOUDY_BACKUP_DIR=/mnt/backup/cloudy \
     CLOUDY_TIMEZONE=Europe/Zurich CLOUDY_ADMIN_EMAIL=you@example.org ./cloudy install
```

## 4. Add people

E-mail delivery is not built into this release, so links are shown to the administrator instead of being
mailed:

- in the web app, **Administration → Users → New account** creates an account and shows its activation link;
- **Administration → Invitations** creates an invitation link;
- on the server, `sudo ./cloudy invite person@example.org` prints an invitation link (`--admin` for an administrator).

Send the link to the person yourself. Each link works once and expires (72 hours by default, Administration → Settings).

## 5. Check

```bash
sudo ./cloudy status     # services, versions, free space
sudo ./cloudy doctor     # security and health checks
```

Then open your address in a browser, sign in, upload a photo in Lens and a file in Drive.

## 6. Next steps

- **Backups**: set up copies to another machine now. See [BACKUP.md](BACKUP.md).
- **Optional features**: `sudo ./cloudy translate enable` (reading each other in English, French or Arabic; 8 GB of memory), `sudo ./cloudy ml enable` (smart search and text in photos, needs about 3 GB more memory)
  and `sudo ./cloudy places` (offline place names). See [CONFIGURATION.md](CONFIGURATION.md).
- **Apps**: administrators choose which apps (Lens, Drive, Basket, Agenda, Tempo, Flow) are offered, in Administration. Flow is off after installation.
- **Network scanners**: the scanner services run idle until you turn the integration on in
  **Administration › Scanners**; see [CONFIGURATION.md](CONFIGURATION.md#integrated-network-scanners).
- **iPhone app**: sign in with your server's public address (HTTPS required).
- **Updates**: [UPGRADE.md](UPGRADE.md).

## Uninstall

`sudo ./cloudy stop`, then `sudo docker compose --project-directory . --env-file images.env --env-file .env down`.
Your data stays in the data, storage and backup folders until you delete them yourself.
