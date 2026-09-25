"""Check every pinned image against the registry (`make check-arch`). Pulls nothing.

For each line of deploy/images.txt: the tag must still resolve to the recorded index digest (a moved
tag breaks reproducibility, CLAUDE.md rule 11), and the index must still carry the recorded
linux/arm64 manifest (the development machine is ARM64, docs/ENVIRONMENT.md). Runs locally only:
it needs the network and Docker buildx.
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

LINE = re.compile(
    r"^(?P<ref>\S+:\S+)\s+index=(?P<index>sha256:[0-9a-f]{64})\s+arm64=(?P<arm64>sha256:[0-9a-f]{64})$"
)
TIMEOUT_SECONDS = 60


def manifest(ref: str) -> dict[str, Any]:
    """The image index as the registry serves it: one request per image (Docker Hub rate-limits
    anonymous manifest requests)."""
    result = subprocess.run(  # noqa: S603 (fixed argv; the ref comes from the pinned list)
        ["docker", "buildx", "imagetools", "inspect", ref, "--format", "{{json .Manifest}}"],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode != 0:
        raise RegistryError(result.stderr.strip().splitlines()[-1] if result.stderr else "failed")
    loaded: dict[str, Any] = json.loads(result.stdout)
    return loaded


class RegistryError(Exception):
    """The registry did not answer (rate limit, network, unknown tag)."""


def check(ref: str, index: str, arm64: str) -> list[str]:
    try:
        served = manifest(ref)
    except RegistryError as error:
        return [f"{ref}: registry error: {error}"]
    problems = []
    if served.get("digest") != index:
        problems.append(f"{ref}: tag moved, index {served.get('digest')} != recorded {index}")
    platforms = {
        entry["digest"]: entry.get("platform", {}) for entry in served.get("manifests", [])
    }
    arm = platforms.get(arm64)
    if arm is None or (arm.get("os"), arm.get("architecture")) != ("linux", "arm64"):
        problems.append(f"{ref}: recorded linux/arm64 manifest {arm64} is missing")
    return problems


def main(paths: list[Path]) -> int:
    problems: list[str] = []
    count = 0
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            match = LINE.match(line)
            if match is None:
                problems.append(f"{path}: malformed line: {line}")
                continue
            count += 1
            problems += check(match["ref"], match["index"], match["arm64"])
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{count} images checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main([Path(arg) for arg in sys.argv[1:]] or [Path("deploy/images.txt")]))
