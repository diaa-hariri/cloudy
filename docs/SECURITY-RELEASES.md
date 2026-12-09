# Security releases (maintainer process)

How a confirmed vulnerability in Cloudy Server becomes a corrected release. It complements
[SECURITY.md](../SECURITY.md) (how to report) and [RELEASING.md](RELEASING.md) (the release pipeline). A security
release follows the same publication rules as any release: published only by the maintainer, only from a commit
whose CI is green, and only if every mandatory check of the release workflow passes.

## 1. Validate the finding
- Reproduce it on a test installation (never on someone else's server or the public demo's real data).
- Write down: affected component and versions, preconditions (for example "code execution in a container"),
  impact, severity (CVSS 3.1 vector), whether it is already public.
- Not reproducible or not a vulnerability: answer the reporter with the reasoning; nothing is published.
- Reports and drafts stay private (e-mail or a draft GitHub Security Advisory) until the fixed release is out.

## 2. Focused correction
- Smallest change that removes the cause, on a branch; no unrelated features or refactors in the same release.
- Look for the same pattern elsewhere (one finding is often a class: for example every root file operation in
  a folder a container can write must use `safe_dir` / `O_NOFOLLOW`, never `install -d`, `chown`, `cp` on a path).

## 3. Regression tests
- One test per fixed issue that fails on the vulnerable version and passes on the fix; package-level issues go in
  `tests/release/security-regressions.sh` (run in CI and by the release workflow), application issues in the
  functional suite or the server's tests.

## 4. Verify the release candidate
- Bump the patch version (`VERSION`, the three `__init__.py`, documentation), `CHANGELOG.md` with a Security
  section, `docs/releases/vX.Y.Z.md` with impact, affected versions and update instructions.
- CI green on `main`: secret scan, publication guard, CodeQL, the real upgrade from the newest published release
  (published package and images), the full fresh-installation scenario and the security regression tests.

## 5. Publish the corrected patch release
- Tag `vX.Y.Z`; the release workflow repeats every check with the images it then publishes and drafts the release.
- Review the draft (assets, checksums, scans, anonymous pull of the images), publish it, mark it as latest.
- Never replace an existing version's assets or image tags: a fix is always a new version.

## 6. Advisories and documentation
- GitHub Security Advisory: affected versions, impact, preconditions, patched version, update instructions,
  credit. Request a CVE through GitHub only if appropriate; never invent identifiers.
- Add a security notice at the top of each affected release's notes and in `CHANGELOG.md`.
- Update the website's download and installation pages to the corrected version.

## 7. Recommend the upgrade
- The release notes and the advisory say clearly who must update and how; the website tells 0.x users to update.
- Update the operator's own installations (for example the demonstration server) through the normal, approved
  procedure, with a backup and a rollback plan.

## 8. Coordinate with the development project
- The public repository is generated from the private development project. Every security fix made here is handed
  to the development project (a handoff note listing the files and patterns), so the next release built from it
  keeps the fix; the release checklist verifies that the regression tests are still present and passing.
