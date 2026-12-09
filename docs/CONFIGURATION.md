# Configuration

Server settings are in `.env` in the installation directory (template: `.env.example`, documented line by
line). After editing `.env`, apply the change with `sudo ./cloudy install` (it never deletes data).
Application settings (registration policy, quotas, sharing, session lengths, password rules, audit retention)
are changed by an administrator in the web app under **Administration → Settings**.

## Main settings

| Setting | Default | Purpose |
|---|---|---|
| `CLOUDY_PUBLIC_URL` | asked | Address of the server, used in links and by the apps. No path. |
| `CLOUDY_HTTPS` | `caddy` | `caddy`, `proxy` or `none`: see [HTTPS.md](HTTPS.md). |
| `CLOUDY_DATA_DIR` | `/srv/cloudy` | Database (`database/`), application data (`sites/`), Valkey, models, Caddy. |
| `CLOUDY_STORAGE_DIR` | `$CLOUDY_DATA_DIR/storage` | Photos and files (ext4). |
| `CLOUDY_BACKUP_DIR` | `$CLOUDY_DATA_DIR/backups` | Database dumps and snapshots. |
| `CLOUDY_TIMEZONE` | asked | Time zone of the server and the application. |
| `CLOUDY_MAX_UPLOAD_BYTES` | 10 GiB | Largest single upload the transfer service accepts. |
| `CLOUDY_HTTP_BIND` | `127.0.0.1:8080` | Where the edge listens (plain HTTP, for a reverse proxy). |
| `CLOUDY_TRUSTED_PROXIES` | set by `./cloudy` | Addresses whose `X-Forwarded-*` headers are believed: the bundled Caddy, or in `proxy` mode the gateway (`<CLOUDY_SUBNET>.1`) unless you set your proxy's address. See [HTTPS](HTTPS.md). |
| `CLOUDY_SUBNET` | `10.247.71` | Private /24 for Cloudy's containers. |

Resource settings (`CLOUDY_WEB_WORKERS`, `CLOUDY_WORKER_REPLICAS`, `CLOUDY_MEDIA_CPUS`, memory limits...) are
listed in `.env.example`; [REQUIREMENTS.md](REQUIREMENTS.md) explains when to raise them.

## Moving the storage

Stop Cloudy, copy the storage folder with its owner and permissions (`rsync -aHAX`), set `CLOUDY_STORAGE_DIR`,
run `sudo ./cloudy install`. The storage marker is updated for the new filesystem; files keep their identity.

## Optional features

| Feature | Enable | Notes |
|---|---|---|
| Smart search and text in photos | `sudo ./cloudy ml enable` | Downloads about 1 GB of Apache-2.0 models from their publishers (checksums verified), starts two workers, indexes in the background. `ml disable` stops them. |
| Offline place names | `sudo ./cloudy places` | GeoNames data (CC BY 4.0), about 30 MB. |
| Detailed world map | manual | Lens shows a basic world map out of the box. Detailed OpenStreetMap tiles (several GB) can be placed in `$CLOUDY_DATA_DIR/maps`; documentation will follow. |
| Face recognition | not available | No model with redistribution rights is shipped in this release. |
| E-mail | not available | Invitation, activation and recovery links are shown to administrators. |

## Accounts and registration

The default registration policy is **invitation**: administrators invite people. It can be changed to
**admin** (administrators create accounts) or **open** (anyone can register; this needs e-mail verification,
which is not available yet, so keep it closed). Administrators must use two-factor authentication.

Forgotten password: an administrator issues a new activation link (Administration → Users → the account →
Activation link). Lost administrator access: `sudo ./cloudy invite you@example.org --admin` creates a new
administrator invitation.
