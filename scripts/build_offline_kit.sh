#!/bin/sh
# Build the files a client needs in a network without internet access.
# Everything comes from the current commit, never from uncommitted files.
# Usage: scripts/build_offline_kit.sh OUTPUT_DIRECTORY [amd64 arm64]
set -eu

[ $# -ge 1 ] || { echo "usage: $0 OUTPUT_DIRECTORY [amd64 arm64]" >&2; exit 2; }
out=$1; shift
[ $# -gt 0 ] || set -- amd64 arm64
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
[ -z "$(git status --porcelain)" ] || { echo "commit or stash your changes first" >&2; exit 1; }
[ ! -e "$out" ] || { echo "$out already exists" >&2; exit 1; }
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
commit=$(git rev-parse HEAD)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$out" "$work/source"
out=$(cd "$out" && pwd)

# The AGPL requires the source of the delivered version.
git archive --format=tar --prefix="dpm-$version/" HEAD | gzip -n > "$out/dpm-$version-source.tar.gz"
git archive --format=tar HEAD | tar -xf - -C "$work/source"
for arch in "$@"; do
  tag="dpm:$version-$arch"
  docker buildx build --platform "linux/$arch" --provenance=false --load -t "$tag" \
    --label "org.opencontainers.image.version=$version" \
    --label "org.opencontainers.image.revision=$commit" \
    --label "org.opencontainers.image.licenses=AGPL-3.0-or-later" "$work/source"
  docker run --rm --network none --platform "linux/$arch" "$tag" dpm --help > /dev/null
  docker save "$tag" | gzip -n > "$out/dpm-$version-image-$arch.tar.gz"
done
cp ci/gitlab/docker.yml "$out/dpm.yml"
cp LICENSE NOTICE docs/install.md "$out/"
cp docs/ru/install.md "$out/install.ru.md"
printf 'DPM %s\ncommit %s\n' "$version" "$commit" > "$out/VERSION"
cd "$out"
sha256sum -- * > "$work/SHA256SUMS" 2>/dev/null || shasum -a 256 -- * > "$work/SHA256SUMS"
mv "$work/SHA256SUMS" SHA256SUMS
echo "DPM $version kit: $out"
