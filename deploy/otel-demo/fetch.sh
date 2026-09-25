#!/usr/bin/env bash
# Download the pinned OpenTelemetry Demo release into data/otel-demo/<version>/ (gitignored) and
# verify its SHA-256 before extracting. Idempotent: a verified copy is not downloaded again.
# The release is not vendored into git (M0 scope).
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${FAULTLINE_DATA_ROOT:-$(cd "$here/../.." && pwd)/data}
version=$(tr -d '[:space:]' < "$here/VERSION")
expected=$(cut -d' ' -f1 < "$here/SHA256")
url="https://github.com/open-telemetry/opentelemetry-demo/archive/refs/tags/${version}.tar.gz"
dest="$root/otel-demo/$version"

if [[ -f "$dest/.faultline-sha256" && $(< "$dest/.faultline-sha256") == "$expected" ]]; then
  echo "otel-demo $version already fetched and verified: $dest"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --max-time 300 --retry 2 -o "$tmp/demo.tar.gz" "$url"
actual=$(sha256sum "$tmp/demo.tar.gz" | cut -d' ' -f1)
if [[ "$actual" != "$expected" ]]; then
  echo "checksum mismatch for $url: expected $expected, got $actual" >&2
  exit 1
fi

mkdir -p "$tmp/extract"
tar -xzf "$tmp/demo.tar.gz" --strip-components=1 -C "$tmp/extract"
mkdir -p "$(dirname "$dest")"
rm -rf "$dest"
mv "$tmp/extract" "$dest"
echo "$expected" > "$dest/.faultline-sha256"
echo "otel-demo $version fetched and verified: $dest"
