# Updating Cloudy

Cloudy never updates itself. Releases are published on
[GitHub Releases](https://github.com/diaa-hariri/cloudy/releases) with release notes, a package, checksums and
container images pinned by digest.

## Is there a new release?

```bash
sudo ./cloudy update --check
```

It asks GitHub for the latest release and compares it with yours; nothing is downloaded or installed. (In 0.1.0 this command wrongly answers "could not reach GitHub"; fixed in 0.1.1. On 0.1.0, check the Releases page.) You can
also watch the repository on GitHub (Watch → Custom → Releases).

## Updating

Read the release notes first (breaking changes, minimum version to update from). Then, in the installation
directory:

```bash
v=X.Y.Z
sudo curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v$v/cloudy-server-v$v.tar.gz
sudo curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v$v/cloudy-server-v$v.tar.gz.sha256
sha256sum -c cloudy-server-v$v.tar.gz.sha256 && sudo ./cloudy update cloudy-server-v$v.tar.gz
```

`sha256sum -c` must print `OK`; otherwise the update does not start: delete both files and download them again.
Keep this step: `./cloudy update` itself stops when the package does not match the `.sha256` file beside it, but only
warns when that file is missing.

The update:

1. checks the package against its `.sha256` file, the version order (no downgrade) and the minimum version it can update from;
2. makes a backup (database dump, settings and secrets) in `$CLOUDY_BACKUP_DIR/snapshots`;
3. keeps the previous package files in `releases/<old version>/`;
4. installs the new package files (your `.env`, `secrets/` and data are untouched);
5. downloads the new images, creates what the new release needs (folders, volumes), stops the application (the
   database keeps running), installs new apps, runs the database migrations, starts everything and waits until
   Cloudy answers.

## Updating from 1.4.0 to 1.5.0

The commands above with `v=1.5.0`. One table is added and nothing changes in `.env`. Nobody notices a difference until you
turn translation on: `sudo ./cloudy translate enable` ([CONFIGURATION.md](CONFIGURATION.md#translation)). A video that was
refused before is sent again with "Retry" in the app's backup screen.

## Updating from 1.3.2 to 1.4.0

The commands above with `v=1.4.0`. The update installs the new Flow app and creates its tables; no existing table changes
its columns, and nothing is new in `.env`. Flow stays off until an administrator turns it on in
**Administration › Applications** and chooses who can use it. Updating from an older version straight to 1.4.0 works the
same way and includes the steps below.

## Updating from 1.3.0 to 1.3.2

The commands above with `v=1.3.2`. A security correction and web corrections: no database change and
nothing new in `.env`. Updating from an older version straight to 1.3.2 works the same way and includes the steps below.

There is no 1.3.1 package: 1.3.1 exists only as a source tag, and 1.3.2 contains everything in it. An installation
built from the 1.3.1 source updates to 1.3.2 with the same command.

## Updating from 1.2.0 to 1.3.0

`sudo ./cloudy update cloudy-server-v1.3.0.tar.gz`. It downloads the new images (scanner worker and OCR service
1.3.0) and adds four scanner columns. Manual double-sided scanning stays off until an administrator turns it on
for a scanner. Nothing changes in `.env`. Updating from 1.1.0, 0.1.1 or 0.1.0 straight to 1.3.0 works the same way
and includes the steps below.

## Updating from 1.1.0 to 1.2.0

`sudo ./cloudy update cloudy-server-v1.2.0.tar.gz`. It downloads the new images (the `cloudy-scanner` image now
also reads separator sheets) and runs a small migration (one Agenda settings table, one scanner column). Separator
sheets and the Agenda administrators' view stay off until an administrator turns them on. Nothing else changes in
`.env`. Updating from 0.1.0 or 0.1.1 straight to 1.2.0 works the same way and includes the steps below.

## Updating from 0.1.x to 1.1.0

The same command, `sudo ./cloudy update cloudy-server-v1.1.0.tar.gz`, from 0.1.0 or 0.1.1. In addition to the
steps above, it:

- downloads the new `cloudy-scanner` image and creates the scanner services' spool volume
  (`cloudy_scanner-spool`, owned by uid 1000); the scanner services start idle;
- installs the new Basket, Agenda and Tempo apps on your site before the migrations;
- raises the media service's memory limit to 2048m if `.env` still has the old default (1536m);
- creates the empty push notification key folder `$CLOUDY_DATA_DIR/apns` (push stays off).

Plan a little more downtime than usual: the migrations of this release are larger. Your `.env` settings are kept;
new optional settings (scanner memory, for example) use their defaults until you add them from `.env.example`.

Then run `sudo ./cloudy doctor`. Updates can take a few minutes of downtime.

## If something goes wrong

Database migrations cannot be undone by installing an older version: **downgrades are refused**. To go back:

1. extract the previous package (`releases/<old version>/` holds its files, or download it again from GitHub);
2. in that package's directory, with your `.env` and `secrets/`, run `sudo ./cloudy restore <backup made by the update>`.

Report the problem with the output of `./cloudy update` and `./cloudy logs` (see TROUBLESHOOTING.md).

## Version compatibility

- Versions follow [Semantic Versioning](https://semver.org). From 1.0 on, breaking changes need a new major
  version; the release notes always state them. (During the 0.x preview a minor version could break.)
- Each package names the oldest version it can update from (`UPGRADE-FROM`); skip no required intermediate release.
- The API used by the web app and the mobile apps is versioned (`/api/cloudy/v1`); see [MOBILE.md](MOBILE.md).
