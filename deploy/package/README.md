# Cloudy Server installation package

    sudo ./cloudy install        first installation (asks a few questions)
    sudo ./cloudy help           all commands

Files: `compose.yaml` (services), `compose.push.yaml` (added while push notifications are set up), `images.env` (images of this release, pinned by digest), `.env.example`
(settings template; your settings go to `.env`), `cloudy` (administration script; `install.sh`, `update.sh`,
`backup.sh`, `restore.sh` are shortcuts), `lib/` (database dump script, model list, helpers), `LICENSE`,
`THIRD-PARTY-NOTICES.md`.

Documentation: https://github.com/diaa-hariri/cloudy/tree/main/docs and https://cloudy.hariri.ch/en/docs/
Security reports: diaa@hariri.ch
