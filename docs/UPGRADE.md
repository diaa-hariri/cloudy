# Updating Cloudy

Cloudy never updates itself. Releases are published on
[GitHub Releases](https://github.com/diaa-hariri/cloudy/releases) with release notes, a package, checksums and
container images pinned by digest.

## Is there a new release?

```bash
sudo ./cloudy update --check
```

It asks GitHub for the latest release and compares it with yours; nothing is downloaded or installed. (In 0.1.0
this command answers "could not reach GitHub", because it asks for GitHub's "latest" release, which ignores the
pre-releases of the 0.x series; fixed in the next release. Check the Releases page instead.) You can
also watch the repository on GitHub (Watch → Custom → Releases).

## Updating

Read the release notes first (breaking changes, minimum version to update from). Then, in the installation
directory:

```bash
v=X.Y.Z
curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v$v/cloudy-server-v$v.tar.gz
curl -fsSLO https://github.com/diaa-hariri/cloudy/releases/download/v$v/cloudy-server-v$v.tar.gz.sha256
sudo ./cloudy update cloudy-server-v$v.tar.gz
```

The update:

1. checks the package checksum, the version order (no downgrade) and the minimum version it can update from;
2. makes a backup (database dump, settings and secrets) in `$CLOUDY_BACKUP_DIR/snapshots`;
3. keeps the previous package files in `releases/<old version>/`;
4. installs the new package files (your `.env`, `secrets/` and data are untouched);
5. downloads the new images, stops the application (the database keeps running), runs the database migrations,
   starts everything and waits until Cloudy answers.

Then run `sudo ./cloudy doctor`. Updates can take a few minutes of downtime.

## If something goes wrong

Database migrations cannot be undone by installing an older version: **downgrades are refused**. To go back:

1. extract the previous package (`releases/<old version>/` holds its files, or download it again from GitHub);
2. in that package's directory, with your `.env` and `secrets/`, run `sudo ./cloudy restore <backup made by the update>`.

Report the problem with the output of `./cloudy update` and `./cloudy logs` (see TROUBLESHOOTING.md).

## Version compatibility

- Versions follow [Semantic Versioning](https://semver.org). During the 0.x preview, a minor version (0.2, 0.3)
  may contain breaking changes; the release notes say so.
- Each package names the oldest version it can update from (`UPGRADE-FROM`); skip no required intermediate release.
- The API used by the web app and the mobile apps is versioned (`/api/cloudy/v1`); see [MOBILE.md](MOBILE.md).
