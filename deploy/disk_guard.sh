#!/usr/bin/env bash
# Refuse to start containers when the Windows disk that backs WSL has less than $1 GB free
# (docs/ENVIRONMENT.md: the distro disk grows on C: and does not shrink by itself).
# Outside WSL (CI, other machines) there is no /mnt/c and the guard passes.
set -euo pipefail
minimum_gb=${1:?usage: disk_guard.sh <minimum free GB>}
if [[ ! -d /mnt/c ]]; then
  exit 0
fi
free_gb=$(df --output=avail -BG /mnt/c | tail -1 | tr -dc '0-9')
if (( free_gb < minimum_gb )); then
  echo "refusing to start: ${free_gb} GB free on C:, at least ${minimum_gb} GB required (docs/ENVIRONMENT.md)" >&2
  exit 1
fi
echo "disk guard: ${free_gb} GB free on C: (minimum ${minimum_gb} GB)"
