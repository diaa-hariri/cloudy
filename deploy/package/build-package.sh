#!/usr/bin/env bash
# Assemble the Cloudy Server installation package (run from the repository root).
#
#   deploy/package/build-package.sh VERSION IMAGES_ENV OUTPUT_DIR
#
# IMAGES_ENV lists CLOUDY_IMAGE_SERVER, _EDGE, _TRANSFER, _MEDIA, _OFFICE, _ML, _SCANNER and _TRANSLATE. Releases pin each image by
# digest (ghcr.io/diaa-hariri/cloudy-server:0.1.0@sha256:...); CI uses local tags. The archive is
# reproducible: sorted entries, fixed owner and modification time (the release commit's date).
set -euo pipefail
VERSION="${1:?version}"; IMAGES="${2:?images.env}"; OUT="${3:?output dir}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || { echo "invalid version $VERSION" >&2; exit 1; }
for k in SERVER EDGE TRANSFER MEDIA OFFICE ML SCANNER TRANSLATE; do
	grep -q "^CLOUDY_IMAGE_$k=." "$IMAGES" || { echo "$IMAGES: CLOUDY_IMAGE_$k missing" >&2; exit 1; }
done

stage="$(mktemp -d)"; trap 'rm -rf "$stage"' EXIT
p="$stage/cloudy-server"
install -d "$p/lib"
P="$ROOT/deploy/package"
install -m 0644 "$P/compose.yaml" "$P/compose.push.yaml" "$P/.env.example" "$P/README.md" "$p/"
install -m 0755 "$P/cloudy" "$P/install.sh" "$P/update.sh" "$P/backup.sh" "$P/restore.sh" "$p/"
install -m 0644 "$P/lib/models.lock" "$p/lib/"
install -m 0644 "$ROOT/deploy/backup/db_backup.sh" "$ROOT/tools/geo/build_places.py" "$ROOT/tools/faces/clip_split.py" "$p/lib/"
install -m 0644 "$ROOT/LICENSE" "$ROOT/THIRD-PARTY-NOTICES.md" "$p/"
{ echo "# Container images of Cloudy Server $VERSION (part of the release package; replaced by ./cloudy update)."; grep '^CLOUDY_IMAGE_' "$IMAGES"; } > "$p/images.env"
echo "$VERSION" > "$p/VERSION"
# CLOUDY_UPGRADE_FROM: release tests only (a test package declaring the version under test as its minimum).
echo "${CLOUDY_UPGRADE_FROM:-$(cat "$P/UPGRADE-FROM")}" > "$p/UPGRADE-FROM"

mkdir -p "$OUT"
epoch="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || date +%s)}"
name="cloudy-server-v$VERSION.tar.gz"
tar -C "$stage" --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$epoch" --pax-option=exthdr.name=%d/PaxHeaders/%f,delete=atime,delete=ctime \
	-cf - cloudy-server | gzip -n -9 > "$OUT/$name"
(cd "$OUT" && sha256sum "$name" > "$name.sha256")
echo "$OUT/$name"
