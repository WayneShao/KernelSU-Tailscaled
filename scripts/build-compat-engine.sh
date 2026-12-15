#!/usr/bin/env bash
# Rebuild patched binaries from a pinned upstream archive; no host installation.
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: GO=/path/to/go $0 SOURCE_TARBALL OUTPUT_DIRECTORY"; exit 2; }
root=$(cd "$(dirname "$0")/.." && pwd)
archive=$(realpath "$1")
mkdir -p "$2"
output=$(realpath "$2")
[[ $output != "$root/files" ]] || { echo 'Build to a staging directory, not files/'; exit 2; }
go=${GO:-go}
[[ $("$go" version) == 'go version go1.27.5 '* ]] || { echo 'Go 1.27.5 required'; exit 2; }
[[ $(sha256sum "$archive" | cut -d ' ' -f 1) == bd66c6e2f1ab47b34c648d701ec3c3e0c47ac18dbaf2d49182328c7bee08f450 ]] || { echo 'Source checksum mismatch'; exit 2; }
work=$(mktemp -d "$output/build.XXXXXX")
tar -xzf "$archive" -C "$work"
cd "$work/tailscale-1.106.5"
patch --batch --fuzz=0 -p1 < "$root/engine/compat/android-legacy.patch"
patch --batch --fuzz=0 -p1 < "$root/engine/compat/local-lan.patch"
cp "$root/engine/compat/kst_lan_linux.go" ipn/ipnlocal/
cp "$root/engine/compat/kst_probe_linux.go" wgengine/magicsock/
flags='-s -w -buildid= -X tailscale.com/version.shortStamp=1.106.5-kst2 -X tailscale.com/version.longStamp=1.106.5-kst2 -X tailscale.com/version.gitCommitStamp=9427c4b5d01e9f0374794cfa58dd3afd987f617a'
for arch in arm arm64; do
  for name in tailscale tailscaled; do
    CGO_ENABLED=0 GOOS=linux GOARCH="$arch" GOARM=7 "$go" build -trimpath -buildvcs=false -ldflags="$flags" -o "$output/$name-$arch" "./cmd/$name"
  done
done
cp LICENSE "$output/Tailscale-LICENSE.txt"
printf 'v1.106.5\n' > "$output/VERSION.txt"
printf 'Built compatibility engine in %s\n' "$output"
