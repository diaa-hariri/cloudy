#!/usr/bin/env bash
# Builds the eight Cloudy images (seven before 1.5.0) from the source tree in the current directory (a git checkout); nothing is pushed.
#
#   tests/release/build-images.sh VERSION PREFIX      -> PREFIX/cloudy-<name>:VERSION
#
# The release checks also run it inside a checkout of an earlier tag, to test updating from that version.
set -euo pipefail
VERSION="${1:?version}"; PREFIX="${2:?image name prefix}"
commit="$(git rev-parse HEAD)"
args=(--build-arg "CLOUDY_VERSION=$VERSION" --build-arg "CLOUDY_SOURCE_COMMIT=$commit")
# OCI labels on every image: GHCR links the packages to this repository; anyone can trace an image.
labels=(--label "org.opencontainers.image.source=https://github.com/diaa-hariri/cloudy"
	--label "org.opencontainers.image.version=$VERSION" --label "org.opencontainers.image.revision=$commit"
	--label "org.opencontainers.image.licenses=AGPL-3.0-only" --label "org.opencontainers.image.vendor=Cloudy")
docker build "${args[@]}" "${labels[@]}" -f deploy/images/server/Containerfile -t "$PREFIX/cloudy-server:$VERSION" .
docker build "${args[@]}" "${labels[@]}" -f deploy/images/edge/Containerfile -t "$PREFIX/cloudy-edge:$VERSION" .
docker build "${labels[@]}" -t "$PREFIX/cloudy-transfer:$VERSION" transfer
docker build "${labels[@]}" -f transfer/Dockerfile.media -t "$PREFIX/cloudy-media:$VERSION" transfer
docker build "${labels[@]}" -f transfer/Dockerfile.office -t "$PREFIX/cloudy-office:$VERSION" transfer
docker build "${labels[@]}" -t "$PREFIX/cloudy-ml:$VERSION" tools/faces
docker build "${labels[@]}" -t "$PREFIX/cloudy-scanner:$VERSION" tools/scanner
names=(server edge media office ml scanner)
if [ -d tools/translate ]; then  # since 1.5.0
	docker build "${labels[@]}" -t "$PREFIX/cloudy-translate:$VERSION" tools/translate
	names+=(translate)
fi
# Distribution security updates on top of each image (cloudy-transfer is FROM scratch: nothing to update).
for i in "${names[@]}"; do
	img="$PREFIX/cloudy-$i:$VERSION"; user="$(docker image inspect --format '{{.Config.User}}' "$img")"
	docker build --pull=false --build-arg "BASE=$img" --build-arg "RUNAS=${user:-root}" -t "$img" -f deploy/images/os-updates/Containerfile deploy/images/os-updates
done
[ -d tools/translate ] || exit 0
# The translation worker is optional and its model is not downloaded here: its own tests, and proof that the image starts.
python3 -I -m unittest discover -s tests/translate -p 'test_*.py'
docker run --rm --network none "$PREFIX/cloudy-translate:$VERSION" --version-json
docker run --rm --network none --entrypoint /app/llama-server "$PREFIX/cloudy-translate:$VERSION" --version
