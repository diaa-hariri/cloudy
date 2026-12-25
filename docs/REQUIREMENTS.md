# System requirements

Figures come from Cloudy's architecture, its configured container limits and measurements on running
installations (the public demonstration server and the release test machines). They are starting points:
your library size, video share and number of users matter more than anything else.

## Platform

| | Supported |
|---|---|
| Operating system | 64-bit Linux. Tested: Ubuntu 24.04 LTS (release CI). Debian 12/13 expected to work. |
| CPU architecture | **x86_64 (amd64)** only. ARM64 builds are evaluated but not published until they pass the full test scenario. |
| Container runtime | Docker Engine 24 or newer with Docker Compose 2.24 or newer. Podman, Kubernetes, Docker Desktop and Windows/macOS hosts are not supported. |
| Browsers | Current Safari, Chrome, Edge and Firefox (desktop and mobile). |

## Deployment profiles

| Profile | Use | CPU | Memory | Notes |
|---|---|---|---|---|
| **Basic** | Lens, Drive, Basket, Agenda, Tempo and Flow for a household, photo and document previews | 2 cores | 4 GB (minimum), 8 GB comfortable | All services together use about 650 MB at rest (the idle scanner services about 25 MB of it); uploads, thumbnails and previews add up to about 2.5 GB while working (media is limited to 2 GB). |
| **Network scanners** | Integrated scanners (Administration › Scanners) | +1 core while scanning | up to +1.5 GB while scanning | Text recognition of scanned pages runs only during a scan (limit `CLOUDY_SCANNER_OCR_MEMORY`, 2 CPUs); idle otherwise. |
| **Media-intensive** | Large libraries (100,000+ items), many videos, several users | 4+ cores | 8–16 GB | Raise `CLOUDY_MEDIA_CPUS`/`_MEMORY`, `CLOUDY_WORKER_REPLICAS` and the MariaDB buffer pool (`CLOUDY_DB_BUFFER_POOL`, `CLOUDY_DB_MEMORY`). Video previews are CPU-bound. |
| **Intelligent features** | Smart search and text recognition (`./cloudy ml enable`) | 4+ cores | +3 GB (12 GB total recommended) | The two workers are limited to 2 GB and 1.5 GB by default. Indexing an existing library takes hours on CPU; new photos are indexed as they arrive. About 1 GB of models. |
| **Translation** | Tasks, lists, appointments and reminders in each reader's language (`./cloudy translate enable`) | 4+ cores with AVX2 | 8 GB total | Uses about 1.3 GB of its own memory while it works, up to 3 GB with the cached model file; next to nothing when idle. 4 GB of disk. |

Face recognition is not available in this release (no redistributable model; see THIRD-PARTY-NOTICES.md).

## Storage

- **Photos and files** (`CLOUDY_STORAGE_DIR`) must be on an **ext4** filesystem. Cloudy's storage guard checks
  the filesystem identity before every write, so files can never land on the wrong disk; other filesystems
  (XFS, Btrfs, ZFS, NFS, SMB) are refused in this release. A dedicated ext4 partition or disk is best.
- Cloudy **keeps max(20 GiB, 5 % of the filesystem) free** on that filesystem: uploads stop below that reserve
  (thumbnail and preview generation too). The reserve is fixed in this release (`CLOUDY_STORAGE_FLOOR_BYTES` can
  only raise the upload threshold). So the smallest useful storage disk is about **32 GB**; size it for your
  library plus about 20 % for previews, plus the reserve.
- **Application data** (`CLOUDY_DATA_DIR`): container images (about 7 GB, in Docker's directory), the database
  (a few hundred MB for tens of thousands of items) and, if enabled, models (1 GB) and map tiles.
- **Backups** (`CLOUDY_BACKUP_DIR`): hourly database dumps (compressed, kept 48 hours) and daily ones (14 days),
  plus any snapshots you make. Put it on a different disk, and copy it to another machine.
- SSD storage is recommended for `CLOUDY_DATA_DIR` (database). Photos and files can live on a hard disk.

## Network

- A public address with HTTPS for access from outside your home (Let's Encrypt via the bundled Caddy, or your own
  reverse proxy). The mobile apps will require HTTPS.
- Cloudy's containers use a private `/24` (default `10.247.71.0/24`, `CLOUDY_SUBNET`); choose another if that
  range is used on your network.
- Outgoing internet access is needed only to download images, optional models and place names, and, if you set
  up push notifications, by the background worker to reach Apple's push service. Cloudy sends no telemetry.
- Integrated scanners: the `scanner` service reaches scanners on your local network through Docker's outbound
  NAT (the scanners must be reachable from the Docker host); nothing is published.
