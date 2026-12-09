# Contributing

Thank you for your interest in Cloudy. It is a personal, non-commercial project maintained by one person, so
response times vary.

- **Bugs and ideas**: open an issue with the templates. Search existing issues first.
- **Security problems**: never in issues; see [SECURITY.md](SECURITY.md).
- **Pull requests**: please open an issue first for anything beyond a small fix, so we can agree on the
  approach. Keep changes focused, explain why, and include tests where they apply.

## Developer Certificate of Origin

By contributing you certify that you wrote the change or otherwise have the right to submit it under the
project's licence, as described by the [Developer Certificate of Origin 1.1](https://developercertificate.org/).
Sign off each commit (`git commit -s`), which adds `Signed-off-by: Your Name <email>`. Contributions are
accepted under the AGPL-3.0-only licence of the repository.

## Working on the code

- Server apps: `server/apps/*` (Frappe v16, Python; style: tabs, `tests/ruff.toml`).
- Web app: `web/` (`npm ci`, `npm run typecheck`, `npm run build`).
- Transfer and media services: `transfer/` (Go 1.27; `go test ./...`).
- Packaging: `deploy/`; the full release scenario runs in CI (`.github/workflows/ci.yml`) on every pull request.

Never commit secrets, personal data, real photos or database dumps; CI runs a secret scan and a publication guard.
