"""Render the Faultline files the demo overlay mounts, into <demo dir>/faultline/ (`make demo-up`).

- prometheus-config.yaml: the demo's own src/prometheus/prometheus-config.yaml plus
  overlays/prometheus-additions.yaml. A key the additions set must be absent upstream (or, for
  `global`, a sub-key): rendering fails instead of silently overwriting the demo's configuration.
- otelcol-config-extras.yml: copied from overlays/, mounted over upstream's extras layer, which
  upstream ships empty for forks. Rendering fails if upstream's file gains any setting, rather
  than hiding it.
- opensearch/: the `otel-logs-*` index template, copied from overlays/ and installed by the
  overlay's one-shot `opensearch-template` service before the collector starts.
- alertmanager.yml and rules/: copied from overlays/.

Pure functions (`merge_prometheus_config`) are unit-tested; `main` only reads and writes files.
"""

import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
OVERLAYS = HERE / "overlays"
UPSTREAM_PROMETHEUS = Path("src/prometheus/prometheus-config.yaml")
UPSTREAM_COLLECTOR_EXTRAS = Path("src/otel-collector/otelcol-config-extras.yml")
MERGED_SECTIONS = ("global",)


class RenderError(Exception):
    """The upstream configuration conflicts with Faultline's additions."""


def merge_prometheus_config(upstream: dict[str, Any], additions: dict[str, Any]) -> dict[str, Any]:
    """Upstream plus additions, refusing to overwrite anything upstream sets. Pure."""
    merged = dict(upstream)
    for key, value in additions.items():
        if key in MERGED_SECTIONS:
            section = dict(merged.get(key) or {})
            if clash := sorted(set(section) & set(value)):
                raise RenderError(f"upstream already sets {key}.{clash}; review the additions")
            merged[key] = section | value
        elif key in merged:
            raise RenderError(f"upstream already sets {key!r}; review the additions")
        else:
            merged[key] = value
    return merged


def check_upstream_extras_empty(text: str) -> None:
    """Upstream's collector extras layer must hold only comments: ours replaces it. Pure."""
    if yaml.safe_load(text) is not None:
        raise RenderError(f"upstream {UPSTREAM_COLLECTOR_EXTRAS} is not empty; merge it by hand")


def main(demo_dir: Path) -> None:
    upstream = yaml.safe_load((demo_dir / UPSTREAM_PROMETHEUS).read_text(encoding="utf-8"))
    additions = yaml.safe_load((OVERLAYS / "prometheus-additions.yaml").read_text(encoding="utf-8"))
    out = demo_dir / "faultline"
    if out.exists():
        shutil.rmtree(out)
    (out / "rules").mkdir(parents=True)
    (out / "prometheus-config.yaml").write_text(
        "# Rendered by deploy/otel-demo/render.py. Do not edit.\n"
        + yaml.safe_dump(merge_prometheus_config(upstream, additions), sort_keys=False),
        encoding="utf-8",
    )
    check_upstream_extras_empty((demo_dir / UPSTREAM_COLLECTOR_EXTRAS).read_text(encoding="utf-8"))
    shutil.copyfile(OVERLAYS / "otelcol-config-extras.yml", out / "otelcol-config-extras.yml")
    shutil.copytree(OVERLAYS / "opensearch", out / "opensearch")
    shutil.copyfile(OVERLAYS / "alertmanager.yml", out / "alertmanager.yml")
    for rule_file in sorted((OVERLAYS / "rules").glob("*.yml")):
        shutil.copyfile(rule_file, out / "rules" / rule_file.name)
    print(f"rendered {out}")


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except RenderError as error:
        print(f"render failed: {error}", file=sys.stderr)
        sys.exit(1)
