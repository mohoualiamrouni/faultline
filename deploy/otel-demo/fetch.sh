#!/usr/bin/env bash
# Download the pinned OpenTelemetry Demo release into data/otel-demo/<version>/ (gitignored) and
# verify it before extracting. Idempotent: a verified copy is not downloaded again.
# The release is not vendored into git (M0 scope).
#
# Two anchors, both required:
# - SHA256: the checksum of the archive as GitHub served it on 2026-09-25.
# - COMMIT: the commit of tag VERSION. `git archive`, which GitHub uses, embeds it in the tar header
#   (`git get-tar-commit-id`).
# GitHub does not guarantee stable checksums for generated archives: a compressor change in January
# 2023 changed all of them at once. A checksum mismatch whose archive still embeds COMMIT is probably
# such a regeneration. Even then, never update SHA256 before `verify_archive.sh` has compared the
# archive's content with COMMIT, file by file.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${FAULTLINE_DATA_ROOT:-$(cd "$here/../.." && pwd)/data}
version=$(tr -d '[:space:]' < "$here/VERSION")
commit=$(tr -d '[:space:]' < "$here/COMMIT")
expected=$(cut -d' ' -f1 < "$here/SHA256")
url="https://github.com/open-telemetry/opentelemetry-demo/archive/refs/tags/${version}.tar.gz"
dest="$root/otel-demo/$version"

if [[ -f "$dest/.faultline-sha256" && $(< "$dest/.faultline-sha256") == "$expected" ]]; then
  echo "otel-demo $version already fetched and verified: $dest"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
archive="$tmp/opentelemetry-demo-${version}.tar.gz"
curl -fsSL --max-time 300 --retry 2 -o "$archive" "$url"
actual=$(sha256sum "$archive" | cut -d' ' -f1)
embedded=$( (gzip -dc "$archive" 2>/dev/null || true) | git get-tar-commit-id 2>/dev/null || true)

if [[ "$actual" != "$expected" ]]; then
  {
    echo "checksum mismatch for $url"
    echo "  expected $expected (deploy/otel-demo/SHA256)"
    echo "  got      $actual"
    if [[ "$embedded" == "$commit" ]]; then
      echo "The archive still embeds the pinned commit $commit: GitHub may have regenerated it"
      echo "(generated archives have no stable checksum). Do not update SHA256 yet. First compare"
      echo "its content with that commit, file by file:"
      echo "  deploy/otel-demo/verify_archive.sh <archive>"
      echo "and update SHA256 only if it reports identical content."
    else
      echo "The archive embeds commit '${embedded:-none}', not the pinned $commit (deploy/otel-demo/COMMIT)."
      echo "It is not the pinned release. Do not update SHA256."
    fi
  } >&2
  exit 1
fi
if [[ "$embedded" != "$commit" ]]; then
  echo "checksum matches but the archive embeds commit '${embedded:-none}', not $commit" >&2
  exit 1
fi

mkdir -p "$tmp/extract"
tar -xzf "$archive" --strip-components=1 -C "$tmp/extract"
mkdir -p "$(dirname "$dest")"
rm -rf "$dest"
mv "$tmp/extract" "$dest"
echo "$expected" > "$dest/.faultline-sha256"
echo "otel-demo $version fetched and verified (sha256 and commit $commit): $dest"
