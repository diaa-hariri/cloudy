# Troubleshooting

Start with:

```bash
sudo ./cloudy status        # services and health
sudo ./cloudy doctor        # what is wrong
sudo ./cloudy logs web      # or: edge, worker, transfer, media, office, db, caddy
```

| Symptom | Cause and fix |
|---|---|
| `storage must be on an ext4 filesystem` | The storage folder is on another filesystem. Use an ext4 disk or partition for `CLOUDY_STORAGE_DIR`. |
| `uploads need more than 21 GiB free` / uploads refused with "insufficient storage" | Less than max(20 GiB, 5 %) would remain free. Free space or move the storage to a larger disk ([CONFIGURATION.md](CONFIGURATION.md#moving-the-storage)). |
| Photos stay without thumbnails | `./cloudy logs media`; check free space (processing also stops below the reserve) and memory (`CLOUDY_MEDIA_MEMORY`). |
| `CLOUDY_SUBNET ... overlaps` | Another network uses `10.247.71.0/24`. Set `CLOUDY_SUBNET` to an unused /24 prefix in `.env` and run install again. |
| Certificate not issued (Caddy) | DNS must point to this server and ports 80/443 must be reachable from the internet: `./cloudy logs caddy`. |
| Signed out at every page / "CSRF" errors behind your own proxy | The proxy must send `X-Forwarded-Proto: https` and run on the same host ([HTTPS.md](HTTPS.md)). |
| `Cloudy is not ready after 600 s` | `./cloudy logs web` and `./cloudy logs db`; a first start on slow disks can take longer: run `./cloudy start` again. |
| `waiting for setup` in logs | The site was never created: run `sudo ./cloudy install`. |
| Lost administrator access | `sudo ./cloudy invite you@example.org --admin`. |
| Large uploads fail through a proxy | Remove body size limits and request buffering in the proxy; raise timeouts ([HTTPS.md](HTTPS.md)). |

## Reporting a problem

Open an issue with the bug template: Cloudy version (`./cloudy version`), operating system, what you did, what
happened, and the relevant log lines. **Remove** addresses, e-mail addresses, tokens and anything personal from
logs before posting. Security problems go to diaa@hariri.ch, not to issues ([SECURITY.md](../SECURITY.md)).
