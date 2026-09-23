#!/usr/bin/env python3
"""PostToolUse hook: format and autofix the Python file Claude just edited.

Never blocks: failures (for example before `make setup` has run) are ignored.
"""

import json
import subprocess
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    if not path.endswith(".py"):
        return 0
    commands = (
        ["uv", "run", "ruff", "format", "--quiet", path],
        ["uv", "run", "ruff", "check", "--fix", "--quiet", path],
    )
    for command in commands:
        try:
            subprocess.run(command, check=False, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
