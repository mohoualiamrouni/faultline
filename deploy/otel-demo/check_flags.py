"""Check that every demo flag is at its release default (the M1 acceptance run's preflight).

A case must change one variable only (owner, 2026-10-17): before T0, every flag that flagd serves
has the default variant and targeting of the pinned release. The reference, `flag-defaults.json`,
is extracted from the release's `src/flagd/demo.flagd.json` at deploy/otel-demo/COMMIT, so a flag
left on by an earlier session (as `emitRawPii` was from 2026-10-10 to 2026-10-17) stops the run.

    python3 deploy/otel-demo/check_flags.py <served demo.flagd.json>
    python3 deploy/otel-demo/check_flags.py --extract <release demo.flagd.json> <commit>

Pure functions (`defaults`, `differences`) are unit-tested; `main` only reads files and prints.
"""

import json
import sys
from pathlib import Path
from typing import Any

REFERENCE = Path(__file__).resolve().parent / "flag-defaults.json"
FIELDS = ("defaultVariant", "targeting")


def defaults(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each flag's default variant and targeting, the fields the flag UI edits. Pure."""
    return {
        key: {field: flag[field] for field in FIELDS if field in flag}
        for key, flag in sorted(document["flags"].items())
    }


def differences(reference: dict[str, dict[str, Any]], served: dict[str, Any]) -> list[str]:
    """One line per flag whose served state is not the release default. Pure."""
    current = defaults(served)
    found = [f"{key}: not in the release" for key in sorted(set(current) - set(reference))]
    found += [f"{key}: missing" for key in sorted(set(reference) - set(current))]
    for key in sorted(set(reference) & set(current)):
        for field in FIELDS:
            expected, actual = reference[key].get(field), current[key].get(field)
            if expected != actual:
                found.append(
                    f"{key}: {field} {json.dumps(actual)}, release default {json.dumps(expected)}"
                )
    return found


def main(argv: list[str]) -> None:
    if argv[:1] == ["--extract"] and len(argv) == 3:
        document = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        source = f"open-telemetry/opentelemetry-demo@{argv[2]} src/flagd/demo.flagd.json"
        reference = {"source": source, "flags": defaults(document)}
        print(json.dumps(reference, indent=2))
        return
    if len(argv) != 1:
        sys.exit(__doc__)
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))["flags"]
    found = differences(reference, json.loads(Path(argv[0]).read_text(encoding="utf-8")))
    if found:
        print("flags not at their release default:", file=sys.stderr)
        print("\n".join(f"  {line}" for line in found), file=sys.stderr)
        sys.exit(1)
    print(f"every flag is at its release default ({len(reference)} flags)")


if __name__ == "__main__":
    main(sys.argv[1:])
