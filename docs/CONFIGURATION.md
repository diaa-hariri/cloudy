# Configuration

Server settings are in `.env` in the installation directory (template: `.env.example`, documented line by
line). After editing `.env`, apply the change with `sudo ./cloudy install` (it never deletes data).
Application settings (registration policy, quotas, sharing, session lengths, password rules, audit retention,
which apps are available, integrated scanners) are changed by an administrator in the web app under
**Administration**.

## Main settings

| Setting | Default | Purpose |
|---|---|---|
| `CLOUDY_PUBLIC_URL` | asked | Address of the server, used in links and by the apps. No path. |
| `CLOUDY_HTTPS` | `caddy` | `caddy`, `proxy` or `none`: see [HTTPS.md](HTTPS.md). |
| `CLOUDY_DATA_DIR` | `/srv/cloudy` | Database (`database/`), application data (`sites/`), Valkey, models, Caddy, the optional push key (`apns/`). |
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
| Translation in Flow, Basket, Agenda and Tempo | `sudo ./cloudy translate enable` | Downloads a 3.4 GB Apache-2.0 model from its publisher (checksum verified) and starts one worker. Needs 8 GB of memory. `translate disable` stops it; see [Translation](#translation). |
| Smart search and text in photos | `sudo ./cloudy ml enable` | Downloads about 1 GB of Apache-2.0 models from their publishers (checksums verified), starts two workers, indexes in the background. `ml disable` stops them. |
| Offline place names | `sudo ./cloudy places` | GeoNames data (CC BY 4.0), about 30 MB. |
| Detailed world map | manual | Lens shows a basic world map out of the box. Detailed OpenStreetMap tiles (several GB) can be placed in `$CLOUDY_DATA_DIR/maps`; documentation will follow. |
| Integrated network scanners | Administration › Scanners | See below. The services are always installed and idle until enabled. |
| Separator sheets | Administration › Scanners › a scanner | Off by default, per scanner. See below. |
| Manual double-sided scanning | Administration › Scanners › a scanner | Off by default, per scanner. See below. |
| Administrators' view of all appointments | Administration › Agenda | Off by default. Read-only; changes are audited. See below. |
| Push notifications (iPhone) | `sudo ./cloudy apns set ...` | See below. Off by default. |
| Face recognition | not available | No model with redistribution rights is shipped in this release. |
| E-mail | not available | Invitation, activation and recovery links are shown to administrators. |

## Translation

`sudo ./cloudy translate enable` lets each person read what others write in Flow, Basket, Agenda and Tempo in their own
language: English, French or Arabic. Lens and Drive are not translated.

- **Private**: the model (Gemma 4 E2B by Google, Apache-2.0, run by llama.cpp) works on your server's processor. No text is
  sent anywhere. The model is not part of the package: it is downloaded once from Hugging Face and its checksum verified.
- **Originals stay**: what was written is saved at once and never changed. The translation appears by itself, usually
  within 5 to 15 seconds on a small server (longer for the first text after a pause), and a note opens the original.
  Editors show the same language; saving other changes never replaces the original.
  Anyone who may change the text can also word its translation.
- **Resources**: about 1.3 GB of memory while it works (3 GB with the model file the system keeps in its cache), next to
  nothing when idle. `CLOUDY_TRANSLATE_MEMORY` and `CLOUDY_TRANSLATE_CPUS` in `.env` limit it. Older texts wait while files are
  transferred or photos prepared.
- **Settings**: Administration › Translation (for everyone or only those who choose it, pause, daily limit, state of the
  queue). Each person can turn it off for themselves in their account.
- **Backups** contain the translations, not the model: after a restore on a new server, run `translate enable` again.

A small model makes mistakes, above all with single words. Answers that lose a number, an amount or a link are not shown.

## Integrated network scanners

Network scanners and multifunction printers that speak **eSCL** (AirScan) can send their document feeder straight
into a person's Drive as a searchable PDF. Two services do the work: `scanner` (talks to the scanners and to
Cloudy) and `scanner-ocr` (text recognition with OCRmyPDF and Tesseract, with **no network at all**). They are
started with Cloudy and stay idle (a heartbeat every 30 seconds, no network search, about 25 MB of memory) until an
administrator turns the integration on in **Administration › Scanners**, where scanners are found on a network
you name, added, paused and removed. Each scanner gets a credential that can only upload into its destination.

- A scan starts only when paper is put into a feeder that was seen empty; copying, printing, faxing and the glass
  are never touched.
- The `scanner` service reaches your local network through Docker's outbound NAT (network `scanner`); nothing is
  published and no host network or Docker socket is used. If your scanners are on a network the Docker host cannot
  reach, the integration cannot see them.
- Pages wait in the `cloudy_scanner-spool` volume until the PDF is verified in Drive. While scanning, text
  recognition uses up to `CLOUDY_SCANNER_OCR_MEMORY` (1536m) and `CLOUDY_SCANNER_OCR_CPUS` (2).
- Nothing is sent to an external service: recognition runs in `scanner-ocr` on your server.

### Separator sheets

With **Separate documents with separator sheets** on for a scanner, one feed can hold several documents: put a
separator sheet between them and each becomes its own PDF, named like any scan. Download the sheet (A4 PDF, in the
interface's language) next to the setting, print it at 100 % on plain white paper and reuse it; print a new one if
it is torn or written on. The sheets are recognised by their QR codes in `scanner-ocr`, without network. When a
page cannot be classified with certainty, the whole feed is filed as one PDF, as without the setting.

### Manual double-sided scanning

For feeders that scan one side at a time. With **Manual double-sided scanning** on for a scanner, download the
duplex sheet next to the setting (one A4 page in French, English and Arabic), print it at 100 % and reuse it.
1. Put the duplex sheet on top of the document, face up, and scan as usual.
2. When the feeder is empty, take the pages, keep them in order, turn the whole stack over and set the sheet aside.
3. Put the turned stack back within the waiting time (120 s by default, 30–600 per scanner).

The two passes become one PDF in reading order; separator sheets are ignored for that document. When the page
counts differ, a control sheet appears in the second pass, the scanner settings changed, the same sides seem to
have been scanned twice or the second pass does not come in time, nothing is filed and every page is kept:
Administration › Scanners offers to file each pass separately, to assemble anyway where it is safe, or to discard.
Blank backs are kept. Scanners differ in how they return the backs: the default is "last sheet first, upright"; the
optional calibration pages (print double-sided, scan with the duplex sheet, turn over, scan again) measure it and
offer to apply the result. A different document with the same number of pages inserted within the waiting time
would be joined: keep the waiting time short if several people use the scanner. Automatic duplex of scanners that
offer it is shown but not used yet.

## Agenda: administrators' view

**Administration › Agenda › Allow administrators to view all appointments** (off by default). While it is on,
administrators who can use Agenda and meet the administrators' two-factor requirement also see every other
person's appointments (not their drafts), read-only and with the owner's name. They cannot change, delete or leave
them; no share is created, so reminders, notifications and the people concerned are unchanged. The server checks
the setting on every request: turning it off restores the usual rules at once. Each change is recorded in the
audit log.

## Push notifications (iPhone)

Cloudy can send lock-screen notifications to the iPhone app directly to Apple's push service (APNs), without any
relay. Apple delivers them only when they are signed with a key of the app's publisher for the app's bundle
identifier, so **only installations that hold the publisher's key can use them**; every other installation keeps
the notifications inside the app, which work as before. Notifications name the kind of event only (no names, file
names or pictures leave the server).

```bash
sudo ./cloudy apns set AuthKey_ABCDE12345.p8 ABCDE12345 TEAMID1234 production   # key file, key id, team id
sudo ./cloudy apns status
sudo ./cloudy apns off        # removes the setting and the key
```

The key is copied to `$CLOUDY_DATA_DIR/apns` (readable only by the server containers' user, mounted read-only,
never printed, not part of backups: run `apns set` again after a restore on a new machine). The topic is the App
Store app's bundle identifier `hariri.ch.cloudy`; set `CLOUDY_APNS_TOPIC` in the environment of `./cloudy apns
set` for another build of the app. While push is on, `compose.push.yaml` gives the background worker an outbound
route to Apple; otherwise the application has no route to the internet. No key is shipped with Cloudy.

## Accounts and registration

The default registration policy is **invitation**: administrators invite people. It can be changed to
**admin** (administrators create accounts) or **open** (anyone can register; this needs e-mail verification,
which is not available yet, so keep it closed). Administrators must use two-factor authentication.

Forgotten password: an administrator issues a new activation link (Administration → Users → the account →
Activation link). Lost administrator access: `sudo ./cloudy invite you@example.org --admin` creates a new
administrator invitation.
