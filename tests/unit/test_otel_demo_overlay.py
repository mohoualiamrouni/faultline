"""The OpenTelemetry Demo files (M0 slice 9), checked without the network, the release or Docker."""

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from faultline.telemetry.metric_catalog import SPAN_METRICS_FLUSH_INTERVAL, template
from faultline.telemetry.reference import INCIDENT_ALERTS, METRICS_LEAD, WATCHDOG_ALERTS
from faultline.telemetry.snapshot.host import COLUMNS
from tests.unit.conftest import REPO_ROOT

DEMO = REPO_ROOT / "deploy" / "otel-demo"
OVERLAYS = DEMO / "overlays"
VERSION = (DEMO / "VERSION").read_text(encoding="utf-8").strip()
PIN = re.compile(r"^(?P<ref>\S+:\S+)\s+index=sha256:[0-9a-f]{64}\s+arm64=sha256:[0-9a-f]{64}$")


def load_module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, DEMO / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ComposeLoader(yaml.SafeLoader):
    """Safe loader that also reads Compose's `!override` and `!reset` merge tags."""


def _tagged(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


ComposeLoader.add_constructor("!override", _tagged)
ComposeLoader.add_constructor("!reset", _tagged)


def overlay() -> dict[str, Any]:
    text = (OVERLAYS / "compose.faultline.yaml").read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.load(text, Loader=ComposeLoader)  # noqa: S506 (SafeLoader subclass)
    return loaded


def env_file(path: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    return {
        key: value for key, value in (p for p in pairs if len(p) == 2) if not key.startswith("#")
    }


def demo_pins() -> list[str]:
    lines = (DEMO / "images.txt").read_text(encoding="utf-8").splitlines()
    entries = [line for line in lines if line.strip() and not line.startswith("#")]
    assert all(PIN.match(line) for line in entries), entries
    return [line.split()[0] for line in entries]


# Version pinning (docs/ENVIRONMENT.md, traps 1 and 2)


def test_version_is_a_release_tag() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)


def test_demo_env_pins_the_release_everywhere() -> None:
    values = env_file(DEMO / "demo.env")
    assert values["DEMO_VERSION"] == VERSION
    assert values["IMAGE_VERSION"] == VERSION
    assert int(values["LOCUST_USERS"]) <= 5


def test_checksum_file_names_the_release() -> None:
    digest, name = (DEMO / "SHA256").read_text(encoding="utf-8").split()
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert name == f"opentelemetry-demo-{VERSION}.tar.gz"


def test_every_demo_image_is_pinned_to_the_release_or_a_version() -> None:
    refs = demo_pins()
    assert len(refs) == len(set(refs))
    demo_images = [ref for ref in refs if ref.startswith("ghcr.io/open-telemetry/demo:")]
    assert len(demo_images) == 21
    assert all(ref.split(":")[1].startswith(f"{VERSION}-") for ref in demo_images)
    assert not [ref for ref in refs if ref.split(":")[1].startswith("latest")]


# Overlay


def test_overlay_publishes_only_loopback_ports() -> None:
    published = {
        name: service["ports"]
        for name, service in overlay()["services"].items()
        if service.get("ports")
    }
    assert set(published) == {
        "alertmanager",
        "prometheus",
        "jaeger",
        "opensearch",
        "flagd",
        "frontend-proxy",
    }
    for ports in published.values():
        assert all(str(port).startswith("127.0.0.1:") for port in ports)


def test_flagd_sync_service_is_published_on_loopback() -> None:
    """The flag watcher reads definitions from flagd's sync service (ADR 0009)."""
    assert overlay()["services"]["flagd"]["ports"] == ["127.0.0.1:8013:8013", "127.0.0.1:8015:8015"]


def test_jaeger_receiver_listens_on_every_network() -> None:
    """Jaeger joins two networks; a hostname bind would reach one only (demo session, 2026-10-10:
    the collector was refused and Jaeger stored no trace)."""
    assert "JAEGER_HOST=0.0.0.0" in overlay()["services"]["jaeger"]["environment"]
    # With every interface bound, only `!override` keeps 4317 off the host: upstream publishes
    # it on all interfaces (security review of the demo session, finding 4).
    assert overlay()["services"]["jaeger"]["ports"] == ["127.0.0.1:16686:16686"]
    text = (OVERLAYS / "compose.faultline.yaml").read_text(encoding="utf-8")
    assert re.search(r"^  jaeger:\n    ports: !override$", text, re.MULTILINE)


def test_jaeger_holds_a_whole_snapshot_window() -> None:
    """A default snapshot needs 42 minutes of traces; upstream keeps about 37 (M1 slice 7)."""
    jaeger = overlay()["services"]["jaeger"]
    assert "MEMORY_MAX_TRACES=60000" in jaeger["environment"]
    assert jaeger["deploy"]["resources"]["limits"]["memory"] == "1600M"


def test_overlay_resets_every_other_upstream_publication() -> None:
    services = overlay()["services"]
    reset = {name for name, service in services.items() if service.get("ports") == []}
    assert {"ad", "cart", "load-generator", "otel-collector", "astronomy-db", "grafana"} <= reset


def test_alertmanager_is_pinned_healthchecked_and_limited() -> None:
    alertmanager = overlay()["services"]["alertmanager"]
    assert alertmanager["image"] in demo_pins()
    assert "healthcheck" in alertmanager
    assert alertmanager["deploy"]["resources"]["limits"]["memory"]


def test_opensearch_start_period_covers_the_measured_start() -> None:
    healthcheck = overlay()["services"]["opensearch"]["healthcheck"]
    # Only the start period is overridden, so upstream's test still applies.
    assert set(healthcheck) == {"start_period"}
    assert int(healthcheck["start_period"].removesuffix("s")) >= 92


def test_queried_services_join_the_faultline_network() -> None:
    document = overlay()
    for name in ("prometheus", "jaeger", "opensearch", "flagd", "alertmanager"):
        assert document["services"][name]["networks"] == ["default", "faultline"]
    assert document["networks"]["faultline"] == {"external": True, "name": "faultline"}


def test_prometheus_mounts_what_the_additions_reference() -> None:
    additions = yaml.safe_load((OVERLAYS / "prometheus-additions.yaml").read_text())
    mounts = overlay()["services"]["prometheus"]["volumes"]
    [rules_glob] = additions["rule_files"]
    assert any(mount.endswith(f":{Path(rules_glob).parent}:ro") for mount in mounts)
    assert any(":/etc/prometheus/prometheus-config.yaml:" in mount for mount in mounts)
    targets = additions["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"]
    assert targets == ["alertmanager:9093"]


def test_collector_flushes_span_metrics_at_the_interval_snapshots_record() -> None:
    """The overlay's interval and the one written into meta.json are the same number."""
    extras = yaml.safe_load((OVERLAYS / "otelcol-config-extras.yml").read_text(encoding="utf-8"))
    interval = extras["connectors"]["span_metrics"]["metrics_flush_interval"]
    assert interval == f"{int(SPAN_METRICS_FLUSH_INTERVAL.total_seconds())}s"
    mounts = overlay()["services"]["otel-collector"]["volumes"]
    assert mounts == ["./faultline/otelcol-config-extras.yml:/etc/otelcol-config-extras.yml:ro"]


def test_render_accepts_upstream_extras_with_comments_only() -> None:
    load_module("render").check_upstream_extras_empty("# empty for forks\n#  connectors: {}\n")


def test_render_refuses_upstream_extras_with_settings() -> None:
    render = load_module("render")
    with pytest.raises(render.RenderError, match="not empty"):
        render.check_upstream_extras_empty("exporters:\n  debug: {}\n")


def log_template() -> dict[str, Any]:
    text = (OVERLAYS / "opensearch" / "otel-logs-template.json").read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def test_log_template_makes_attribute_maps_conflict_free() -> None:
    """Attribute maps take any keys and value types; only `resource."service.name"` is mapped in
    `resource` (slice 6 decision 2: about 20 percent of the logs were refused)."""
    template = log_template()
    assert template["index_patterns"] == ["otel-logs-*"]
    properties = template["template"]["mappings"]["properties"]
    assert properties["attributes"] == {"type": "flat_object"}
    assert properties["instrumentationScope"]["properties"]["attributes"] == {"type": "flat_object"}
    assert properties["resource"]["dynamic"] is False
    assert list(properties["resource"]["properties"]) == ["service.name"]


def test_log_template_keeps_the_fields_faultline_and_the_dashboards_query() -> None:
    """The client filters on these (live/opensearch.py) and the demo's Grafana on the keywords."""
    properties = log_template()["template"]["mappings"]["properties"]
    keyword = {"keyword": {"type": "keyword", "ignore_above": 256}}
    assert properties["@timestamp"] == {"type": "date"}
    assert properties["severity"]["properties"]["number"] == {"type": "long"}
    assert properties["resource"]["properties"]["service.name"]["fields"] == keyword
    assert properties["severity"]["properties"]["text"]["fields"] == keyword
    assert properties["eventName"]["fields"] == keyword


def test_log_template_is_installed_before_the_collector_starts() -> None:
    services = overlay()["services"]
    installer = services["opensearch-template"]
    assert installer["image"] == "${IMAGE_NAME}:${DEMO_VERSION}-opensearch"  # the demo's own image
    assert installer["depends_on"] == {"opensearch": {"condition": "service_healthy"}}
    assert installer["restart"] == "no"
    assert installer["read_only"] is True
    assert installer["cap_drop"] == ["ALL"]
    assert installer["security_opt"] == ["no-new-privileges:true"]
    assert "--fail-with-body" in installer["entrypoint"]
    assert (
        installer["entrypoint"][-1] == "http://opensearch:9200/_index_template/faultline-otel-logs"
    )
    assert installer["volumes"] == ["./faultline/opensearch:/template:ro"]
    assert services["otel-collector"]["depends_on"] == {
        "opensearch-template": {"condition": "service_completed_successfully"}
    }


# Inside the watcher's container: a private tmpfs on a read-only root, not the host's /tmp.
CONTAINER_TMP = "/tmp"  # noqa: S108
HEARTBEAT = f"{CONTAINER_TMP}/heartbeat"


def test_flag_watcher_is_a_supervised_hardened_service() -> None:
    """Unhealthy once no flagd message was handled for 90 s; `on-failure` until `make demo-check`
    passes, then `no` (overlay item 8)."""
    watcher = overlay()["services"]["flag-watcher"]
    assert watcher["image"] == "faultline:dev"
    assert watcher["pull_policy"] == "never"  # built by `make faultline-image`, never pulled
    assert watcher["restart"] == "on-failure"
    assert watcher["command"] == ["changes", "watch", "--heartbeat", HEARTBEAT]
    assert HEARTBEAT in watcher["healthcheck"]["test"][-1]
    assert "> 90" in watcher["healthcheck"]["test"][-1]
    assert watcher["environment"]["FLAGD_URL"] == "http://flagd:8013"
    assert watcher["environment"]["FLAGD_SYNC_ADDRESS"] == "flagd:8015"
    assert watcher["read_only"] is True
    assert watcher["tmpfs"] == [CONTAINER_TMP]
    assert watcher["cap_drop"] == ["ALL"]
    assert watcher["security_opt"] == ["no-new-privileges:true"]
    assert watcher["deploy"]["resources"]["limits"] == {"memory": "160M", "pids": 64}
    assert "ports" not in watcher
    assert watcher["networks"] == ["default", "faultline"]


def test_flag_watcher_carries_no_secret_but_the_development_default() -> None:
    url = overlay()["services"]["flag-watcher"]["environment"]["FAULTLINE_DATABASE_URL"]
    assert url == (
        "postgresql://faultline_app:${FAULTLINE_APP_POSTGRES_PASSWORD:-faultline_app}"
        "@postgres:5432/faultline"
    )


# Restart policy (overlay item 8, owner's decision of 2026-10-17)

# Every service of the merged 3.1.0 configuration, by the overlay file that sets its policy.
MAIN_OVERLAY_SERVICES = set(
    [
        "ad",
        "alertmanager",
        "astronomy-db",
        "cart",
        "checkout",
        "currency",
        "email",
        "flag-watcher",
        "flagd",
        "flagd-ui",
        "frontend",
        "frontend-proxy",
        "grafana",
        "image-provider",
        "jaeger",
        "load-generator",
        "opamp-server",
        "opensearch",
        "otel-collector",
        "payment",
        "product-catalog",
        "prometheus",
        "quote",
        "recommendation",
        "shipping",
        "telemetry-docs",
        "valkey-cart",
    ]
)
FULL_OVERLAY_SERVICES = {"accounting", "fraud-detection", "kafka"}  # upstream compose.full.yaml


def full_overlay() -> dict[str, Any]:
    text = (OVERLAYS / "compose.faultline.full.yaml").read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def test_every_long_running_service_restarts_on_failure_only() -> None:
    """`on-failure` until `make demo-check` passes, so the demo survives its start-up races;
    restart_no.sh then sets `no` (ENVIRONMENT.md, "Docker under WSL")."""
    policies = {name: service.get("restart") for name, service in overlay()["services"].items()}
    assert policies.pop("opensearch-template") == "no"  # one-shot
    assert policies == dict.fromkeys(MAIN_OVERLAY_SERVICES, "on-failure")
    assert full_overlay()["services"] == {
        name: {"restart": "on-failure"} for name in FULL_OVERLAY_SERVICES
    }


@pytest.mark.parametrize("lite", [False, True])
def test_the_full_overlay_comes_and_goes_with_compose_full(lite: bool) -> None:
    """Compose refuses an overlay service that no loaded file defines ("service "kafka" has
    neither an image nor a build context", checked on 2026-10-17), so DEMO_LITE drops both."""
    result = subprocess.run(  # noqa: S603
        ["make", "-n", "demo-down", *(["DEMO_LITE=1"] if lite else [])],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert ("/compose.full.yaml " in result.stdout) is not lite
    assert ("overlays/compose.faultline.full.yaml " in result.stdout) is not lite


def test_restart_check_accepts_the_overlay_policies() -> None:
    check = load_module("check_restart")
    services = {"payment": {"restart": "on-failure"}, "opensearch-template": {"restart": "no"}}
    assert check.violations({"services": services}) == []


@pytest.mark.parametrize(
    ("name", "service", "expected"),
    [
        ("payment", {"restart": "unless-stopped"}, "payment: restart 'unless-stopped', expected"),
        ("flagd-ui", {"restart": "always"}, "flagd-ui: restart 'always', expected 'on-failure'"),
        ("new-service", {}, "new-service: restart 'no', expected 'on-failure'"),
        ("payment", {"restart": "on-failure:3"}, "payment: restart 'on-failure:3', expected"),
        ("opensearch-template", {"restart": "on-failure"}, "restart 'on-failure', expected 'no'"),
        (
            "payment",
            {"restart": "on-failure", "deploy": {"restart_policy": {"condition": "any"}}},
            "payment: deploy.restart_policy is set",
        ),
    ],
)
def test_restart_check_reports_any_other_policy(
    name: str, service: dict[str, Any], expected: str
) -> None:
    [found] = load_module("check_restart").violations({"services": {name: service}})
    assert expected in found


FAKE_DOCKER = """#!/usr/bin/env bash
# Records every call; `ps` prints $FAKE_IDS, `inspect` one "/name policy" line per id.
echo "$*" >>"$FAKE_LOG"
case $1 in
  ps) for id in $FAKE_IDS; do echo "$id"; done ;;
  inspect) shift 3; for id in "$@"; do echo "/$id $FAKE_POLICY"; done ;;
esac
"""


def run_restart_no(tmp_path: Path, ids: str, policy: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_IDS": ids,
        "FAKE_POLICY": policy,
        "FAKE_LOG": str(tmp_path / "calls"),
    }
    return subprocess.run(  # noqa: S603
        [str(DEMO / "restart_no.sh"), "otel-demo"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_restart_no_sets_every_container_of_the_project(tmp_path: Path) -> None:
    result = run_restart_no(tmp_path, "a1 b2 c3", "no")
    assert result.returncode == 0, result.stderr
    assert "restart policy no on 3 containers of otel-demo" in result.stdout
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    listing = "ps -aq --filter label=com.docker.compose.project=otel-demo"
    assert calls[:3] == [listing, "update --restart=no a1 b2 c3", listing]  # checked afresh


def test_restart_no_fails_when_a_container_keeps_another_policy(tmp_path: Path) -> None:
    result = run_restart_no(tmp_path, "a1 b2", "on-failure")
    assert result.returncode == 1
    assert "/a1 on-failure" in result.stderr


def test_restart_no_fails_without_a_container(tmp_path: Path) -> None:
    result = run_restart_no(tmp_path, "", "no")
    assert result.returncode == 1
    assert "no container in project otel-demo" in result.stderr


def test_demo_up_sets_restart_no_once_demo_check_passes() -> None:
    result = subprocess.run(
        ["make", "-n", "demo-up"],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    check = max(i for i, line in enumerate(lines) if line.endswith(" faultline backends check"))
    assert lines[-1] == "deploy/otel-demo/restart_no.sh otel-demo"
    assert check < len(lines) - 1


@pytest.mark.parametrize("script", ["m1_acceptance.sh", "restart_no.sh"])
def test_deploy_scripts_parse(script: str) -> None:
    result = subprocess.run(  # noqa: S603
        ["bash", "-n", str(DEMO / script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def script_settings() -> dict[str, str]:
    text = (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")
    found = re.findall(r"^([A-Z_]+)=(?:\$\{[A-Z_]+:-)?([^}\s]+)\}?", text, flags=re.MULTILINE)
    return dict(found)


def test_the_acceptance_run_waits_for_the_series_the_snapshot_holds() -> None:
    """The snapshot's series start 2 h 15 min before the case's alert, which starts at or after
    T0 (ADR 0010): the history wait covers them, and continuity is checked from there."""
    settings = script_settings()
    lead = int(METRICS_LEAD.total_seconds())
    assert int(settings["HISTORY_SECONDS"]) == lead
    assert int(settings["HISTORY_WAIT_SECONDS"]) >= lead + 300
    assert settings["INCIDENT_RULE"] in INCIDENT_ALERTS


def rules_payload(
    health: str, *alerts: dict[str, Any], name: str = "FaultlineErrorRatioHigh"
) -> str:
    rule = {"name": name, "type": "alerting", "health": health, "alerts": list(alerts)}
    return json.dumps({"status": "success", "data": {"groups": [{"name": "g", "rules": [rule]}]}})


FIRING = {"state": "firing", "labels": {"service_name": "x\nRESULT: PASS"},
          "activeAt": "2026-10-20T10:00:00Z"}  # fmt: skip


def incident_rule(payload: str, mode: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """The script's `incident_rule` function, run against a canned rules API answer."""
    text = (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")
    function = re.search(r"^incident_rule\(\) \{.*?^\}$", text, flags=re.MULTILINE | re.DOTALL)
    assert function is not None
    (tmp_path / "rules.json").write_text(payload, encoding="utf-8")
    harness = "\n".join(
        [
            "set -Eeuo pipefail",
            "log() { printf '%s\\n' \"$*\"; }",
            f"curl() {{ cat {tmp_path / 'rules.json'}; }}",
            "PROMETHEUS=http://127.0.0.1:9090 INCIDENT_RULE=FaultlineErrorRatioHigh",
            function.group(0),
            f"incident_rule {mode}",
        ]
    )
    return subprocess.run(  # noqa: S603
        ["bash", "-c", harness],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize(
    ("payload", "mode", "passes"),
    [
        (rules_payload("ok"), "loaded", True),
        (rules_payload("unknown"), "loaded", True),  # loaded, not evaluated yet
        (rules_payload("err"), "loaded", False),
        (rules_payload("ok", name="Other"), "loaded", False),  # the rule is missing
        (rules_payload("ok"), "quiet", True),
        (rules_payload("unknown"), "quiet", False),
        (rules_payload("ok", FIRING), "quiet", False),  # an incident alert before T0
        (rules_payload("ok", {**FIRING, "state": "pending"}), "quiet", False),
    ],
)
def test_the_incident_rule_check(payload: str, mode: str, passes: bool, tmp_path: Path) -> None:
    result = incident_rule(payload, mode, tmp_path)
    assert (result.returncode == 0) == passes, result.stdout + result.stderr


def test_the_incident_rule_check_prints_an_alert_on_one_line(tmp_path: Path) -> None:
    result = incident_rule(rules_payload("ok", FIRING), "quiet", tmp_path)
    assert result.stdout.splitlines() == [
        'FaultlineErrorRatioHigh before T0: health "ok", 1 active:'
        ' ["firing", "x\\nRESULT: PASS", "2026-10-20T10:00:00Z"]'
    ]


def script_function(name: str) -> str:
    """The source of one function of the acceptance script."""
    text = (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")
    found = re.search(
        rf"^{name}\(\) \{{.*?^\}}$|^{name}\(\) \{{[^\n]*\}}$", text, flags=re.MULTILINE | re.DOTALL
    )
    assert found is not None, name
    return found.group(0)


def run_bash(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", "-c", script],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_power_source_is_the_ac_line_first_and_the_battery_status_second() -> None:
    """Windows' AC line status decides (0 offline, 1 online); Win32_Battery.BatteryStatus, which
    mixes the battery's state with the line's, decides only when the line is unknown (255):
    1, 4, 5 battery; 2, 3, 6 to 9 mains; 10 and 11 neither (owner, 2026-10-18)."""
    harness = "\n".join(
        [
            script_function("on_battery"),
            script_function("on_mains"),
            script_function("power_source"),
            "for ac in 0 1 255; do for s in 1 2 3 4 5 6 7 8 9 10 11; do"
            ' printf "%s/%s:%s\\n" $ac $s "$(power_source $ac $s)"; done; done',
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stderr
    seen = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(":")
        ac, status = key.split("/")
        seen[int(ac), int(status)] = value
    second = {1: "battery", 4: "battery", 5: "battery", 10: "unknown", 11: "unknown"}
    expected = {(0, s): "battery" for s in range(1, 12)}
    expected |= {(1, s): "mains" for s in range(1, 12)}
    expected |= {(255, s): second.get(s, "mains") for s in range(1, 12)}
    assert seen == expected


def power_guard(readings: list[str], tmp_path: Path) -> tuple[str, int]:
    """The script's guard on canned readings ("<AC line> <percent> <BatteryStatus>", one a
    call), without PowerShell, sleeps or signals: the stop reason and how many readings it
    took. Once the readings run out, five failed reads stop it, so a run that reaches
    "unreadable" accepted every reading."""
    (tmp_path / "readings").write_text("".join(f"{r}\n" for r in readings), encoding="utf-8")
    harness = "\n".join(
        [
            "set -u",
            f"exec 3<{tmp_path}/readings",
            "power_read() { local line; IFS= read -r line <&3 || return 1;"
            " printf '%s\\n' \"$line\"; }",
            "sleep() { :; }",
            "kill() { :; }",
            "log() { :; }",
            "now() { echo T; }",
            f"STOP_REASON={tmp_path}/stop; POWER_CSV={tmp_path}/power.csv",
            "BATTERY_MIN=20; MAIN_PID=$$",
            script_function("on_battery"),
            script_function("on_mains"),
            script_function("power_source"),
            script_function("power_guard"),
            "power_guard",
            'cat "$STOP_REASON"',
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stderr
    rows = (tmp_path / "power.csv").read_text(encoding="utf-8").splitlines()
    return result.stdout.strip(), len(rows) - 1


UNREADABLE = "power unreadable 5 times in a row at T"


def unknown_fall(readings: int, first: int, last: int) -> str:
    return (
        f"power source unknown for {readings} readings in a row with the level falling"
        f" from {first}% to {last}% at T"
    )


@pytest.mark.parametrize(
    ("readings", "reason", "taken"),
    [
        (["1 100 2"] * 3, UNREADABLE, 3),  # mains: every reading accepted
        (["255 80 10"] * 7, UNREADABLE, 7),  # unknown, the level stable: the run goes on
        (["255 50 11"] * 5 + ["255 55 11"] * 2, UNREADABLE, 7),  # unknown, the level rising
        (  # unknown five times in a row with the level below the streak's first reading
            ["255 80 10", "255 79 10", "255 79 10", "255 78 10", "255 78 10"],
            unknown_fall(5, 80, 78),
            5,
        ),
        (  # the fall may come later in a longer streak
            ["255 80 10"] * 6 + ["255 79 10"],
            unknown_fall(7, 80, 79),
            7,
        ),
        (  # a mains reading ends the streak; the next one starts from its own level
            ["255 80 10", "255 79 10", "255 78 10", "255 77 10", "1 77 2"] + ["255 76 10"] * 4,
            UNREADABLE,
            9,
        ),
        (
            [
                "1 90 2",
                "0 90 1",
                "255 89 10",
                "0 88 1",
            ],  # unknown leaves the battery count as it is
            "on battery power (AC line 0, status 1) for 2 readings in a row at T, 88%",
            4,
        ),
        (["0 90 1", "1 90 2", "0 89 1", "1 89 2"], UNREADABLE, 4),  # never twice in a row
        (["1 19 2"], "battery at 19% at T, under 20%", 1),  # the floor, whatever the source
        (["255 19 10"], "battery at 19% at T, under 20%", 1),
    ],
)
def test_the_power_guard_rules(
    readings: list[str], reason: str, taken: int, tmp_path: Path
) -> None:
    """Two readings in a row on battery stop the run; an unknown source is tolerated while the
    level does not fall, and five unknown readings in a row with a falling level stop it; the
    20 % floor applies whatever the source says (owner, 2026-10-18)."""
    assert power_guard(readings, tmp_path) == (reason, taken)


def test_the_power_reader_prints_the_ac_line_status_first() -> None:
    text = (DEMO / "power_status.ps1").read_text(encoding="utf-8")
    assert "[int][System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus" in text
    assert "[int]$battery.EstimatedChargeRemaining, [int]$battery.BatteryStatus" in text
    assert "Set-StrictMode -Version Latest" in text
    assert "BatteryLifePercent" not in text.split("Set-StrictMode")[1]  # the locale trap
    settings = script_settings()
    assert settings["POWER_SCRIPT"].endswith("power_status.ps1")
    assert settings["MEMORY_SCRIPT"].endswith("windows_memory.ps1")


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows interop")
def test_the_power_and_memory_readers_answer_on_this_machine() -> None:
    harness = "\n".join(
        [
            "set -Eeuo pipefail",
            f"POWER_SCRIPT={DEMO}/power_status.ps1; MEMORY_SCRIPT={DEMO}/windows_memory.ps1",
            script_function("power_read"),
            script_function("windows_memory"),
            "power_read; windows_memory",
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    power, memory = result.stdout.splitlines()
    assert re.fullmatch(r"(0|1|255) \d{1,3} \d{1,2}", power), power
    assert re.fullmatch(r"\d+ \d+ \d+", memory), memory


def test_container_memory_reads_each_running_containers_cgroup(tmp_path: Path) -> None:
    """Current and peak since start, in MiB, for every container docker lists that has a cgroup
    (run 1 sampled the VM and Jaeger only; owner, 2026-10-18)."""
    root = tmp_path / "cgroup"
    for cid, current, peak in (("a" * 64, 300, 800), ("b" * 64, 5, 7)):
        scope = root / f"docker-{cid}.scope"
        scope.mkdir(parents=True)
        (scope / "memory.current").write_text(f"{current * 1048576 + 1}\n", encoding="utf-8")
        (scope / "memory.peak").write_text(f"{peak * 1048576}\n", encoding="utf-8")
    harness = "\n".join(
        [
            "set -Eeuo pipefail",
            f"CGROUP_ROOT={root}",
            "docker() { printf '%s jaeger\\n%s frontend\\n%s gone\\n'"
            f" {'a' * 64} {'b' * 64} {'c' * 64}; }}",
            script_function("container_memory"),
            "container_memory",
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["jaeger 300 800", "frontend 5 7"]
    text = (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")
    assert 'echo "utc,name,current_mib,peak_mib" >"$CONTAINERS_CSV"' in text


def make_n(*args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["make", "-n", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        cwd=REPO_ROOT,
    )
    return result.stdout


def test_the_run_stops_the_core_services_it_never_uses_and_starts_them_again() -> None:
    """Phoenix, Prometheus, Grafana and Redis (nothing reads Redis yet) go down before the demo
    starts and come back at cleanup; postgres stays for the change feed (owner, 2026-10-18)."""
    text = (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")
    assert 'CORE_IDLE="phoenix prometheus grafana redis"' in text
    assert 'run make core-stop SERVICES="$CORE_IDLE"' in text
    assert "run make up SERVICES=postgres" in text
    cleanup = script_function("finish")
    assert "if (( CORE_STOPPED )); then" in cleanup
    assert "run make up\n" in cleanup
    assert text.index('run make core-stop SERVICES="$CORE_IDLE"') < text.index("run make demo-up")
    compose = "docker compose -f deploy/compose/core.yml -f deploy/compose/llmops.yml"
    assert f"{compose} stop phoenix prometheus grafana redis" in make_n(
        "core-stop", "SERVICES=phoenix prometheus grafana redis"
    )
    assert f"{compose} up -d --wait --wait-timeout 240 postgres" in make_n(
        "up", "SERVICES=postgres"
    )
    assert f"{compose} up -d --wait --wait-timeout 240" in [  # no service named: all of them
        line.strip() for line in make_n("up").splitlines()
    ]
    refused = subprocess.run(
        ["make", "core-stop"],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=REPO_ROOT,
    )
    assert refused.returncode != 0
    assert "core-stop: set SERVICES" in refused.stdout


def test_swap_activity_is_the_intervals_delta_of_the_kernel_counters_in_kib(
    tmp_path: Path,
) -> None:
    """What vmstat shows as si and so, from /proc/vmstat's pswpin and pswpout, as totals over the
    interval in KiB (pages times the page size): the columns `snapshot record` reads."""
    (tmp_path / "before").write_text(
        "nr_free_pages 1\npswpin 1000\npswpout 250\n", encoding="utf-8"
    )
    (tmp_path / "after").write_text("pswpin 1003\npswpout 250\nnr_free_pages 2\n", encoding="utf-8")
    (tmp_path / "meminfo").write_text(
        "MemTotal: 11196256 kB\nSwapTotal: 6291456 kB\nSwapFree: 6236196 kB\n", encoding="utf-8"
    )
    harness = "\n".join(
        [
            "set -Eeuo pipefail",
            f"PAGE_KIB=4; MEMINFO_FILE={tmp_path}/meminfo",
            script_function("swap_counters"),
            script_function("swap_delta"),
            script_function("swap_used_mib"),
            f"VMSTAT_FILE={tmp_path}/before; before=$(swap_counters)",
            f"VMSTAT_FILE={tmp_path}/after; after=$(swap_counters)",
            'echo "$before"; echo "$after"; swap_delta "$before" "$after"; swap_used_mib',
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["1000 250", "1003 250", "12 0", "53"]
    sampler = script_function("host_sampler")
    header = re.search(r'^  echo "([a-z_,]+)" >"\$HOST_CSV"$', sampler, flags=re.MULTILINE)
    assert header is not None
    assert tuple(header.group(1).split(",")[:4]) == COLUMNS
    assert "while sleep 60; do" in sampler
    assert '--host-samples "$HOST_CSV"' in (DEMO / "m1_acceptance.sh").read_text(encoding="utf-8")


def test_the_wake_request_asks_for_system_and_display_and_checks_the_state() -> None:
    """The script holds ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED and proves it
    with a second call, whose return must be that state (owner, 2026-10-18)."""
    text = (DEMO / "wake_request.ps1").read_text(encoding="utf-8")
    assert "[uint32]$ES_CONTINUOUS = 2147483648" in text
    assert "[uint32]$ES_SYSTEM_REQUIRED = 1" in text
    assert "[uint32]$ES_DISPLAY_REQUIRED = 2" in text
    assert "$now = [Wake]::SetThreadExecutionState($flags)" in text
    assert "$now -ne $flags" in text
    assert "Set-StrictMode -Version Latest" in text
    assert "[Console]::In.ReadLine()" in text  # released when the run's pipe closes
    settings = script_settings()
    assert settings["WAKE_SCRIPT"].endswith("wake_request.ps1")
    assert int(settings["BATTERY_MIN"]) == 20  # kept next to the power-source guard


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows interop")
def test_the_wake_request_is_held_and_released_on_this_machine(tmp_path: Path) -> None:
    harness = "\n".join(
        [
            "set -Eeuo pipefail",
            f"REPO={REPO_ROOT}",
            f"WAKE_LOG={tmp_path}/wake.log; WAKE_PIPE={tmp_path}/wake.pipe;"
            " WAKE_SCRIPT=$REPO/deploy/otel-demo/wake_request.ps1",
            "CHILDREN=()",
            "log() { printf '%s\\n' \"$*\"; }",
            script_function("wake_request"),
            script_function("release_wake_request"),
            "wake_request",
            "release_wake_request",
        ]
    )
    result = run_bash(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith(
        "wake request: HELD: SetThreadExecutionState(0x80000003) returned 0x"
    )
    assert lines[0].endswith("; the state is now 0x80000003")
    assert lines[1] == "wake request: RELEASED: stdin closed"


# Flags at their release default (owner, 2026-10-17: a case changes one variable)


def flag_reference() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((DEMO / "flag-defaults.json").read_text(encoding="utf-8"))
    return loaded


def served_flags(**changed: dict[str, Any]) -> dict[str, Any]:
    """A served flag file: the release's flags, with some fields of some flags changed."""
    flags = {key: dict(flag) for key, flag in flag_reference()["flags"].items()}
    for key, fields in changed.items():
        flags[key] = {**flags.get(key, {}), **fields}
    return {"$schema": "https://flagd.dev/schema/v0/flags.json", "flags": flags}


def test_flag_reference_is_the_pinned_release() -> None:
    reference = flag_reference()
    commit = (DEMO / "COMMIT").read_text(encoding="utf-8").strip()
    assert (
        reference["source"]
        == f"open-telemetry/opentelemetry-demo@{commit} src/flagd/demo.flagd.json"
    )
    assert len(reference["flags"]) == 18
    assert {flag["defaultVariant"] for flag in reference["flags"].values()} == {"off"}
    assert reference["flags"]["paymentFailure"]["variants"]["off"] == 0  # whole flags, variants too
    assert "targeting" in reference["flags"]["productCatalogFailure"]


def test_check_flags_accepts_the_release() -> None:
    check = load_module("check_flags")
    assert check.differences(flag_reference()["flags"], served_flags()) == []


def test_check_flags_reports_a_flag_left_on() -> None:
    check = load_module("check_flags")
    served = served_flags(emitRawPii={"defaultVariant": "on"})
    assert check.differences(flag_reference()["flags"], served) == [
        '"emitRawPii": "defaultVariant" "on", release "off"'
    ]


def test_check_flags_reports_a_variant_value_rewritten() -> None:
    """The flag UI's JSON editor can turn `off` into a failure rate (security review)."""
    check = load_module("check_flags")
    variants = {**flag_reference()["flags"]["paymentFailure"]["variants"], "off": 1}
    found = check.differences(
        flag_reference()["flags"], served_flags(paymentFailure={"variants": variants})
    )
    assert len(found) == 1
    assert found[0].startswith('"paymentFailure": "variants" ')


def test_check_flags_reports_targeting_and_flag_set_changes() -> None:
    check = load_module("check_flags")
    targeting = {"if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "on", "off"]}
    served = served_flags(productCatalogFailure={"targeting": targeting}, newFlag={})
    del served["flags"]["adFailure"]
    found = check.differences(flag_reference()["flags"], served)
    assert found[0] == '"newFlag": not in the release'
    assert found[1] == '"adFailure": missing'
    assert found[2].startswith('"productCatalogFailure": "targeting" ')


def test_check_flags_prints_a_hostile_key_on_one_line() -> None:
    check = load_module("check_flags")
    [found] = check.differences(flag_reference()["flags"], served_flags(**{"x\nRESULT: PASS": {}}))
    assert found == '"x\\nRESULT: PASS": not in the release'


def test_check_flags_exits_with_an_error_on_a_difference(tmp_path: Path) -> None:
    served = tmp_path / "demo.flagd.json"
    served.write_text(json.dumps(served_flags(paymentFailure={"defaultVariant": "50%"})))
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(DEMO / "check_flags.py"), str(served)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    assert '"paymentFailure": "defaultVariant" "50%", release "off"' in result.stderr


def test_restart_check_fails_the_make_target() -> None:
    config = {"services": {"payment": {"restart": "unless-stopped"}}}
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(DEMO / "check_restart.py")],
        input=json.dumps(config),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    assert "payment: restart 'unless-stopped'" in result.stderr


def faultline_rules() -> dict[str, dict[str, Any]]:
    groups = yaml.safe_load((OVERLAYS / "rules" / "faultline.rules.yml").read_text())["groups"]
    return {rule["alert"]: rule for group in groups for rule in group["rules"]}


def test_the_incident_rule_is_the_catalog_error_ratio_above_five_percent() -> None:
    """Investigations start from an alert (ADR 0010); the rule reads what the agent's
    `metrics.compare` reads, and keeps firing long enough for the recording to find it."""
    rule = faultline_rules()["FaultlineErrorRatioHigh"]
    expected = f"{template('error_ratio').promql} > 0.05"
    assert " ".join(rule["expr"].split()) == " ".join(expected.split())
    assert (rule["for"], rule["keep_firing_for"]) == ("1m", "10m")
    assert rule["labels"] == {"severity": "warning", "source": "faultline"}


def test_only_the_watchdog_never_starts_an_investigation() -> None:
    always_firing = {
        name for name, rule in faultline_rules().items() if rule["expr"] == "vector(1)"
    }
    assert always_firing == WATCHDOG_ALERTS


def test_watchdog_rule_always_fires() -> None:
    groups = yaml.safe_load((OVERLAYS / "rules" / "faultline.rules.yml").read_text())["groups"]
    rules = {rule["alert"]: rule for group in groups for rule in group["rules"]}
    assert rules["FaultlineWatchdog"]["expr"] == "vector(1)"


def test_alertmanager_routes_to_a_declared_receiver() -> None:
    config = yaml.safe_load((OVERLAYS / "alertmanager.yml").read_text())
    assert config["route"]["receiver"] in {receiver["name"] for receiver in config["receivers"]}


# Render


UPSTREAM = {"global": {"scrape_interval": "60s"}, "otlp": {"a": 1}, "storage": {"b": 2}}
ADDITIONS = yaml.safe_load((OVERLAYS / "prometheus-additions.yaml").read_text())


def test_render_adds_alerting_and_keeps_upstream() -> None:
    merged = load_module("render").merge_prometheus_config(UPSTREAM, ADDITIONS)
    assert merged["otlp"] == {"a": 1}
    assert merged["storage"] == {"b": 2}
    assert merged["global"] == {"scrape_interval": "60s", "evaluation_interval": "15s"}
    assert merged["alerting"] == ADDITIONS["alerting"]
    assert merged["rule_files"] == ADDITIONS["rule_files"]


@pytest.mark.parametrize(
    "upstream",
    [
        {**UPSTREAM, "alerting": {"alertmanagers": []}},
        {**UPSTREAM, "rule_files": ["/etc/prometheus/rules.yml"]},
        {**UPSTREAM, "global": {"evaluation_interval": "1m"}},
    ],
)
def test_render_refuses_to_overwrite_upstream(upstream: dict[str, Any]) -> None:
    render = load_module("render")
    with pytest.raises(render.RenderError, match="upstream already sets"):
        render.merge_prometheus_config(upstream, ADDITIONS)


# Alert test helpers


def test_synthetic_alert_is_utc_and_bounded() -> None:
    alert_test = load_module("alert_test")
    [alert] = alert_test.synthetic_alert(datetime(2026, 9, 25, 12, 0, tzinfo=UTC))
    starts = datetime.fromisoformat(alert["startsAt"])
    ends = datetime.fromisoformat(alert["endsAt"])
    assert starts.utcoffset() is not None
    assert starts.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert ends > starts
    assert alert["labels"]["alertname"] == "FaultlineSyntheticTest"


def test_alert_names_are_read_from_labels() -> None:
    names = load_module("alert_test").names(
        [{"labels": {"alertname": "FaultlineWatchdog"}}, {"labels": {}}]
    )
    assert "FaultlineWatchdog" in names


# fetch.sh and verify_archive.sh, offline: a fake curl on PATH, local archives and repositories

PINNED_COMMIT = (DEMO / "COMMIT").read_text(encoding="utf-8").strip()


def make_archive(path: Path, commit: str, files: dict[str, str]) -> Path:
    """A .tar.gz whose pax header embeds `commit`, as `git archive` (and GitHub) write it."""
    with tarfile.open(
        path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}
    ) as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"opentelemetry-demo-{VERSION}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def run_fetch(tmp_path: Path, archive: Path) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake_curl = bin_dir / "curl"
    # Copies the prepared archive to the file after -o, like curl would write the download.
    fake_curl.write_text(
        "#!/usr/bin/env bash\nwhile [[ $# -gt 0 ]]; do\n"
        '  if [[ $1 == -o ]]; then cp "$FAKE_ARCHIVE" "$2"; shift; fi; shift\ndone\n',
        encoding="utf-8",
    )
    fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IEXEC)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAULTLINE_DATA_ROOT": str(tmp_path / "data"),
        "FAKE_ARCHIVE": str(archive),
    }
    return subprocess.run(  # noqa: S603 (fixed script path)
        ["bash", str(DEMO / "fetch.sh")],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


def test_commit_file_is_a_full_sha() -> None:
    assert re.fullmatch(r"[0-9a-f]{40}", PINNED_COMMIT)


def test_mismatch_with_the_pinned_commit_points_to_verification(tmp_path: Path) -> None:
    archive = make_archive(tmp_path / "regenerated.tar.gz", PINNED_COMMIT, {"README.md": "x"})
    result = run_fetch(tmp_path, archive)
    assert result.returncode == 1
    assert "checksum mismatch" in result.stderr
    assert f"still embeds the pinned commit {PINNED_COMMIT}" in result.stderr
    assert "Do not update SHA256 yet" in result.stderr
    assert "verify_archive.sh" in result.stderr
    assert not (tmp_path / "data" / "otel-demo" / VERSION).exists()


def test_mismatch_with_another_commit_is_not_the_release(tmp_path: Path) -> None:
    other = "0" * 40
    archive = make_archive(tmp_path / "other.tar.gz", other, {"README.md": "x"})
    result = run_fetch(tmp_path, archive)
    assert result.returncode == 1
    assert f"embeds commit '{other}', not the pinned" in result.stderr
    assert "not the pinned release" in result.stderr


def test_mismatch_without_a_commit_header_is_not_the_release(tmp_path: Path) -> None:
    archive = tmp_path / "plain.tar.gz"
    archive.write_bytes(b"not even a tarball")
    result = run_fetch(tmp_path, archive)
    assert result.returncode == 1
    assert "embeds commit 'none'" in result.stderr


def test_fetch_is_idempotent_when_already_verified(tmp_path: Path) -> None:
    expected = (DEMO / "SHA256").read_text(encoding="utf-8").split()[0]
    dest = tmp_path / "data" / "otel-demo" / VERSION
    dest.mkdir(parents=True)
    (dest / ".faultline-sha256").write_text(expected + "\n", encoding="utf-8")
    missing = tmp_path / "never-downloaded.tar.gz"
    result = run_fetch(tmp_path, missing)
    assert result.returncode == 0, result.stderr
    assert "already fetched and verified" in result.stdout


def test_fetch_keeps_the_old_copy_when_a_download_fails(tmp_path: Path) -> None:
    dest = tmp_path / "data" / "otel-demo" / VERSION
    dest.mkdir(parents=True)
    (dest / ".faultline-sha256").write_text(hashlib.sha256(b"old").hexdigest(), encoding="utf-8")
    archive = make_archive(tmp_path / "tampered.tar.gz", "1" * 40, {"README.md": "x"})
    result = run_fetch(tmp_path, archive)
    assert result.returncode == 1
    assert (dest / ".faultline-sha256").exists()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    ).stdout.strip()


@pytest.fixture
def upstream(tmp_path: Path) -> tuple[Path, str]:
    """A local stand-in for the upstream repository, with one commit."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('shop')\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "release")
    return repo, git(repo, "rev-parse", "HEAD")


def run_verify(archive: Path, commit: str, repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(DEMO / "verify_archive.sh"), str(archive), commit],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "FAULTLINE_DEMO_REPO": f"file://{repo}"},
    )


def test_verify_accepts_an_archive_with_the_commit_content(
    tmp_path: Path, upstream: tuple[Path, str]
) -> None:
    repo, commit = upstream
    archive = tmp_path / "release.tar.gz"
    archive.write_bytes(
        subprocess.run(  # noqa: S603
            [  # noqa: S607
                "git",
                "-C",
                str(repo),
                "archive",
                "--format=tar.gz",
                f"--prefix=opentelemetry-demo-{VERSION}/",
                commit,
            ],
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    )
    result = run_verify(archive, commit, repo)
    assert result.returncode == 0, result.stderr
    assert f"identical content: the archive is commit {commit}" in result.stdout
    assert hashlib.sha256(archive.read_bytes()).hexdigest() in result.stdout


def test_verify_rejects_an_archive_with_different_content(
    tmp_path: Path, upstream: tuple[Path, str]
) -> None:
    repo, commit = upstream
    archive = make_archive(
        tmp_path / "altered.tar.gz",
        commit,
        {"README.md": "demo\n", "src/app.py": "print('evil')\n"},
    )
    result = run_verify(archive, commit, repo)
    assert result.returncode == 1
    assert "do not update SHA256" in result.stderr


# Makefile


@pytest.mark.parametrize(
    "target",
    [
        "demo-fetch",
        "demo-config",
        "demo-up",
        "demo-down",
        "demo-alert-test",
        "demo-check",
        "faultline-image",
    ],
)
def test_demo_targets_are_implemented(target: str) -> None:
    result = subprocess.run(  # noqa: S603
        ["make", "-n", target],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "not implemented" not in result.stdout
