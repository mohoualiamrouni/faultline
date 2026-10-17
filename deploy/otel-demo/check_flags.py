"""Check that every demo flag is as the pinned release defines it (the M1 acceptance preflight).

A case must change one variable only (owner, 2026-10-17): before T0, every flag that flagd serves
is exactly as the pinned release defines it, whole: variants, default variant, targeting, state.
The flag UI's JSON editor can rewrite any of it, a variant's value included (security review,
2026-10-17). The reference, `flag-defaults.json`, is extracted from the release's
`src/flagd/demo.flagd.json` at deploy/otel-demo/COMMIT, so a flag left on by an earlier session
(as `emitRawPii` was from 2026-10-10 to 2026-10-17) stops the run.

    python3 deploy/otel-demo/check_flags.py <served demo.flagd.json>
    python3 deploy/otel-demo/check_flags.py --extract <release demo.flagd.json> <commit>

Pure functions (`defaults`, `differences`) are unit-tested; `main` only reads files and prints.
"""

import json
import sys
from pathlib import Path
from typing import Any

REFERENCE = Path(__file__).resolve().parent / "flag-defaults.json"


def defaults(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every flag, whole, by key. Pure."""
    return dict(sorted(document["flags"].items()))


def differences(reference: dict[str, dict[str, Any]], served: dict[str, Any]) -> list[str]:
    """One line per field of a flag that differs from the release. Keys and values are printed
    as JSON, so none can start a line of its own. Pure."""
    current = defaults(served)
    found = [f"{json.dumps(k)}: not in the release" for k in sorted(set(current) - set(reference))]
    found += [f"{json.dumps(k)}: missing" for k in sorted(set(reference) - set(current))]
    for key in sorted(set(reference) & set(current)):
        expected, actual = reference[key], current[key]
        for field in sorted(set(expected) | set(actual)):
            if _canonical(expected.get(field)) != _canonical(actual.get(field)):
                found.append(
                    f"{json.dumps(key)}: {json.dumps(field)} {_canonical(actual.get(field))},"
                    f" release {_canonical(expected.get(field))}"
                )
    return found


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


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
        print("flags that differ from the release:", file=sys.stderr)
        print("\n".join(f"  {line}" for line in found), file=sys.stderr)
        sys.exit(1)
    print(f"every flag is as the release defines it ({len(reference)} flags)")


if __name__ == "__main__":
    main(sys.argv[1:])
