#!/usr/bin/env bash
# Set every container of a Compose project to `restart: no`, then check it. `make demo-up` runs
# it once `make demo-check` has passed (owner's decision of 2026-10-17, docs/ENVIRONMENT.md,
# "Docker under WSL").
#
# The overlay starts every demo service with `on-failure`, so the demo survives its own start-up
# races. After a good start nothing may restart by itself: Docker 29.8.1 restarts an `on-failure`
# container whenever dockerd starts after an abrupt end (exit code 255, moby#47846), and dockerd
# never stops cleanly under this WSL. A `no` container stays down. It does not come back after a
# power cut, and one that dies during a session stays dead (the M1 acceptance run then stops).
set -euo pipefail

project=${1:?usage: restart_no.sh <compose project>}
mapfile -t ids < <(docker ps -aq --filter "label=com.docker.compose.project=${project}")
if (( ${#ids[@]} == 0 )); then
  echo "restart_no: no container in project ${project}" >&2
  exit 1
fi
docker update --restart=no "${ids[@]}" >/dev/null
# Check a fresh list: a container created after the first one would have been missed.
mapfile -t ids < <(docker ps -aq --filter "label=com.docker.compose.project=${project}")
left=$(docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' "${ids[@]}" | awk '$2 != "no"')
if [[ -n $left ]]; then
  echo "restart_no: these containers still have another restart policy:" >&2
  echo "$left" >&2
  exit 1
fi
echo "restart policy no on ${#ids[@]} containers of ${project}"
