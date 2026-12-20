# Backup and restore

A Cloudy installation has three parts to protect:

| Part | Where | Protected by |
|---|---|---|
| Database (accounts, albums, folders, metadata, shares) | MariaDB in `$CLOUDY_DATA_DIR/database` | automatic hourly dumps in `$CLOUDY_BACKUP_DIR/db` (48 hourly, 14 daily kept), and `./cloudy backup` |
| Settings and secrets (`.env`, `secrets/`, site configuration with its encryption key) | installation directory, `$CLOUDY_DATA_DIR/sites` | `./cloudy backup` |
| Photos and files | `$CLOUDY_STORAGE_DIR` | `./cloudy backup --storage`, or your own file backup tool |

**A backup on the same disk is not a backup against disk loss, theft, fire or ransomware.** Copy the backup
folder to another machine or an external disk regularly, and keep at least one copy offline.

## Making a backup

```bash
sudo ./cloudy backup              # database dump + settings and secrets
sudo ./cloudy backup --storage    # the same + all stored files (needs space for a full copy)
```

Each run creates `$CLOUDY_BACKUP_DIR/snapshots/cloudy-<UTC time>/` with `database.sql.gz`, `config.tar`
(contains secrets: keep it private), `storage.tar` (with `--storage`) and `manifest.json` (version and SHA-256 of
every file). `./cloudy update` makes one automatically before updating.

For large libraries, back up `$CLOUDY_STORAGE_DIR` with an incremental tool instead of `--storage`
(restic, Borg, rsync to another machine), after the database dump: stored files never change once written, so a
file backup taken after the dump contains every file the dump refers to. Exclude `tmp/`, `staging/` and
`derived/.work/`.

## Restoring

Restore needs the **same Cloudy version** that made the backup (`manifest.json` says which); update afterwards.

```bash
sudo ./cloudy restore /path/to/cloudy-20261209T120000Z
```

It verifies the checksums, asks for confirmation, stops Cloudy, restores the site configuration and transfer
keys, recreates the database from the dump, restores stored files if the backup has them, runs the
migrations and starts Cloudy. Your current `.env` is kept (paths and address of this machine).

**On a new machine** (disaster recovery): install the same Cloudy version normally (`./cloudy install`, no
administrator invitation needed), copy your storage files back (or use a `--storage` backup), then run
`./cloudy restore`. This exact sequence (complete loss, fresh installation, restore) is part of every release's
automated test.

Not in backups: the push notification key (`$CLOUDY_DATA_DIR/apns`; keep your own copy of the `.p8` file safe,
and run `sudo ./cloudy apns set ...` again on a new machine) and pages still waiting in the scanner spool volume
(a scan is in Drive once it is verified there).

## Test your backups

Restore to a spare machine or virtual machine from time to time. The hourly dumps are checked for completeness
when they are written (`$CLOUDY_BACKUP_DIR/db/status/`), and `./cloudy doctor` warns when the newest dump is
older than two hours.
