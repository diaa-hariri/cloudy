# Security policy

## Reporting a vulnerability

Please report security problems **privately** by e-mail to **diaa@hariri.ch**, not in public issues or
discussions. Include the affected version (`./cloudy version`), a description, steps to reproduce and the
impact you expect. Do not access other people's data and do not test against servers you do not own, including
the public demonstration server, beyond what is needed to show the problem.

Cloudy is maintained by one person. You will get an acknowledgement as soon as possible; we then agree on a fix
and a disclosure date together. Fixes are published as a new patch release, with a security note in the release notes,
the changelog and a GitHub Security Advisory (process: [docs/SECURITY-RELEASES.md](docs/SECURITY-RELEASES.md)). Reporters are credited if they wish.

## Supported versions

| Version | Security fixes |
|---|---|
| latest 0.x release | yes |
| older releases | no: update to the latest release |

## Security of an installation

Cloudy is designed to run on your own server: keep the operating system and Docker updated, use HTTPS, keep
`secrets/` and `.env` private, require two-factor authentication for administrators (the default), and keep
off-site backups. `sudo ./cloudy doctor` checks the main points. Architecture and isolation:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
