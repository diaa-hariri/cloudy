# Releasing (maintainer)

1. Update `VERSION`, `CHANGELOG.md`, `docs/releases/vX.Y.Z.md`, `deploy/package/UPGRADE-FROM` if older versions
   can no longer update directly, and the version in the documentation.
2. Merge to `main` with CI green (secret scan, publication guard, full installation scenario).
   Before the tag, run the *Release checks (nothing published)* workflow on the candidate commit: fresh installation
   with backup and restore, update from the published release, and update from a tag that has no package.
3. Tag and push: `git tag -s vX.Y.Z -m "Cloudy Server X.Y.Z" && git push origin vX.Y.Z`.
4. The Release workflow builds the images, runs the full scenario with them, publishes them to
   `ghcr.io/diaa-hariri/cloudy-*` only if it passes, and creates a **draft** release with the package, source
   archive, SBOMs, vulnerability reports, manifest and `SHA256SUMS`.
5. Review the draft (assets, notes, scan reports), check that the images can be pulled anonymously, publish it.
   The workflow drafts 0.x versions as pre-releases; GitHub's "Latest" badge and `/releases/latest` ignore
   pre-releases, so publish the recommended version as a regular release marked latest
   (`gh release edit vX.Y.Z --draft=false --prerelease=false --latest`). Older releases keep their assets.
6. Update the website's download page and the installed demonstration server separately (never automatic).

Every image except `cloudy-transfer` (built from scratch) gets its distribution's security updates in a final layer
(`deploy/images/os-updates`), so a new release also picks up base-image fixes.

Images are never rebuilt for an existing tag. A fix is a new version. Security fixes: [SECURITY-RELEASES.md](SECURITY-RELEASES.md).

A version tag always means a packaged release: the installation instructions name the package of that version.

Before the fresh-installation scenario, CI and the release workflow install the newest older release that has an
installation package (its real package and GHCR images) and update it to the candidate. If no release has one, the
run fails: the upgrade test is never skipped. The vulnerability scan only reports; a green run is not a security
clearance, read the reports. After the update
`tests/release/security-regressions.sh` runs.
