#!/usr/bin/env python3
"""PreToolUse hook: block any agent edit to the frozen evaluation data.

Defense in depth with the deny rule in settings.json and `make verify-frozen` in CI.
Exit code 2 blocks the tool call and sends stderr back to Claude.
"""

import json
import sys

PROTECTED_PREFIXES = ("evals/datasets/frozen/",)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    tool_input = payload.get("tool_input") or {}
    raw_path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    path = raw_path.replace("\\", "/")
    if any(prefix in path for prefix in PROTECTED_PREFIXES):
        print(
            "Blocked: evals/datasets/frozen/ holds the frozen test splits and must never be edited "
            "by an agent. If a label looks wrong, stop and tell the user instead.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
