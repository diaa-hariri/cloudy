# Architecture

```
 browser / apps ──HTTPS──> caddy (optional) ──> edge (nginx + web app)
                                                 ├─ /api, Desk ──────> web (gunicorn: Cloudy Core, Lens, Drive on Frappe)
                                                 ├─ /socket.io ──────> realtime (Frappe socket.io)
                                                 └─ /transfer ───────> transfer (Go, tus uploads, streamed downloads)
 web, worker, scheduler, realtime ──> db (MariaDB 11.8), valkey-cache, valkey-queue
 transfer, media, office, clip, ocr ──> web (internal API, signed tickets)      storage: ext4 folder
```

| Service | Image | Role |
|---|---|---|
| `edge` | `cloudy-edge` | Serves the web app (Nuxt, static), routes the API, uploads and realtime traffic, sets security headers, rate-limits sign-in. Plain HTTP; the only published port. |
| `web` | `cloudy-server` | Frappe v16 with the Cloudy Core, Lens and Drive apps behind gunicorn. Trusts forwarded headers only from the edge's fixed address. |
| `realtime` | `cloudy-server` | socket.io notifications; checks sessions with `web`. |
| `worker`, `scheduler` | `cloudy-server` | Background jobs (thumbnail queue, indexing, clean-up, retention). |
| `transfer` | `cloudy-transfer` | Resumable uploads (tus) and downloads, authorised by short-lived tickets signed by Core; writes stored files and checks the storage volume before every write. |
| `media`, `office` | `cloudy-media`, `cloudy-office` | Thumbnails, video and document previews, metadata. Read-only access to stored files, write access to `derived/` only. |
| `clip`, `ocr` | `cloudy-ml` | Optional smart search and text recognition. |
| `db`, `valkey-*` | MariaDB, Valkey | Data, cache and queues. |
| `db-backup` | MariaDB | Hourly logical dumps with a read-only account. |
| `caddy` | Caddy | Optional automatic HTTPS. |

## Isolation

Five fixed networks: `egress` (published port, Caddy), `frontend` (edge to web/realtime), `backend` (data tier),
`workers` (processing services to Core) and `transfer` (edge to transfer). All but `egress` are internal: the
application and the workers have no route to the internet, and only `web`, `worker`, `scheduler`, `realtime`
and `db-backup` reach the databases. Every container drops all Linux capabilities, cannot gain privileges, and
most run with a read-only root filesystem and a fixed unprivileged user. Secrets are files (Compose secrets);
the MariaDB root password reaches the one-off setup container on standard input only.

## Data

- Stored files: content-addressed objects in `objects/`, previews in `derived/`, uploads in progress in
  `staging/`; a marker file ties the folder to its filesystem.
- Database: one Frappe site (`cloudy.localhost` internally; the public address comes from `CLOUDY_PUBLIC_URL`).
- Application data: `sites/` (site configuration with its encryption key, logs).

## Source layout

| Path | Content |
|---|---|
| `server/apps/cloudy_core`, `cloudy_lens`, `cloudy_drive` | Frappe apps (Python): API (`/api/cloudy/v1`, OpenAPI in `docs/api/openapi.json`), data model, jobs |
| `web/` | Web app (Nuxt 4, Vue, Nuxt UI) |
| `transfer/` | Transfer service and media worker (Go) |
| `tools/faces/` | ML workers (Python, ONNX Runtime) |
| `deploy/` | Container images, edge configuration, installation package, release tooling |
| `tests/` | Release scenario (`tests/release`) and the server integration suite (`tests/integration`) |
