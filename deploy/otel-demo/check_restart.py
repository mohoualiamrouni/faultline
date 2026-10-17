"""Check the restart policy of every service in the demo's merged Compose configuration
(`make demo-config` pipes `docker compose config --format json` in).

Every long-running service starts with `restart: on-failure` and one-shot services never restart
(overlays/compose.faultline.yaml, item 8, owner's decision of 2026-10-17); `make demo-up` sets
every container to `no` once `make demo-check` passes (restart_no.sh). A service a new demo release
adds keeps upstream's policy (`unless-stopped`, which brings it back after every machine restart)
until the overlay names it; this check makes that a failure.

Pure function (`violations`) unit-tested; `main` only reads stdin and prints.
"""

import json
import sys
from typing import Any

ONE_SHOT = frozenset({"opensearch-template"})
LONG_RUNNING = "on-failure"


def violations(config: dict[str, Any]) -> list[str]:
    """One line per service whose restart policy is not the overlay's. Pure."""
    found = []
    for name, service in sorted(config["services"].items()):
        expected = "no" if name in ONE_SHOT else LONG_RUNNING
        policy = service.get("restart", "no")  # Docker's default when Compose sets none
        if policy != expected:
            found.append(f"{name}: restart {policy!r}, expected {expected!r}")
        if (service.get("deploy") or {}).get("restart_policy") is not None:
            found.append(f"{name}: deploy.restart_policy is set; the overlay uses `restart` only")
    return found


def main() -> None:
    found = violations(json.load(sys.stdin))
    if found:
        print("restart policies that differ from the overlay's:", file=sys.stderr)
        print("\n".join(f"  {line}" for line in found), file=sys.stderr)
        sys.exit(1)
    print("every demo service restarts on failure only, one-shot services never")


if __name__ == "__main__":
    main()
