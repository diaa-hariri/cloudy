# Tests

| Path | What | How it runs |
|---|---|---|
| `tests/release/` | Release scenario on a clean machine: install from the package, first administrator, functional and security suite, recreation, backup and restore after a complete loss, update (`install-scenario.sh`), and the publication guard | GitHub Actions (`ci.yml`, `release.yml`), or as root on a disposable Linux VM: `sudo tests/release/install-scenario.sh images.env 0.0.0` |
| `tests/integration/` | Server integration suite (accounts, Lens, Drive, transfer, HTTP API) | Inside the bench container of a development environment (Frappe developer setup with e-mail capture); not part of the production package |
