#!/usr/bin/env bash
# Compare a release archive with the pinned commit, file by file (see fetch.sh). Run it when the
# archive's checksum no longer matches SHA256; update SHA256 only if it reports identical content.
#
#   deploy/otel-demo/verify_archive.sh <archive.tar.gz> [commit]
#
# The commit defaults to deploy/otel-demo/COMMIT. It is fetched alone (depth 1) from
# FAULTLINE_DEMO_REPO (default: the upstream GitHub repository) and exported with `git archive`, as
# GitHub does, so export-ignore and export-subst attributes apply to both sides.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
archive=$(realpath "${1:?usage: verify_archive.sh <archive.tar.gz> [commit]}")
commit=${2:-$(tr -d '[:space:]' < "$here/COMMIT")}
repo=${FAULTLINE_DEMO_REPO:-https://github.com/open-telemetry/opentelemetry-demo.git}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/archive" "$tmp/commit"
tar -xzf "$archive" --strip-components=1 -C "$tmp/archive"
git init -q "$tmp/repo"
git -C "$tmp/repo" fetch -q --depth 1 "$repo" "$commit"
git -C "$tmp/repo" archive --format=tar "$commit" | tar -x -C "$tmp/commit"

if diff -r --no-dereference "$tmp/archive" "$tmp/commit" > "$tmp/diff"; then
  echo "identical content: the archive is commit $commit"
  echo "archive sha256: $(sha256sum "$archive" | cut -d' ' -f1)"
  echo "If this is a regeneration, record that value in deploy/otel-demo/SHA256 in a reviewed commit."
else
  head -40 "$tmp/diff" >&2
  echo "content differs from commit $commit: do not update SHA256" >&2
  exit 1
fi
