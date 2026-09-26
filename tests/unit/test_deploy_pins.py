"""CLAUDE.md rule 11 for containers: every image is pinned by tag and listed, with its digests, in
deploy/images.txt. The registry itself is checked by `make check-arch` (network, local only)."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.conftest import REPO_ROOT

DEPLOY = REPO_ROOT / "deploy"
COMPOSE_FILES = sorted((DEPLOY / "compose").glob("*.yml"))
PIN = re.compile(r"^(?P<ref>\S+:\S+)\s+index=sha256:[0-9a-f]{64}\s+arm64=sha256:[0-9a-f]{64}$")


def pinned() -> dict[str, str]:
    lines = (DEPLOY / "images.txt").read_text(encoding="utf-8").splitlines()
    entries = [line for line in lines if line.strip() and not line.startswith("#")]
    matches = {line: PIN.match(line) for line in entries}
    assert all(matches.values()), [line for line, match in matches.items() if match is None]
    return {match["ref"]: line for line, match in matches.items() if match}


def compose_images(path: Path) -> list[str]:
    document: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [service["image"] for service in document["services"].values() if "image" in service]


def test_compose_files_exist() -> None:
    assert {path.name for path in COMPOSE_FILES} >= {"core.yml", "llmops.yml"}


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_image_has_an_explicit_non_latest_tag(path: Path) -> None:
    for image in compose_images(path):
        name, _, tag = image.rpartition(":")
        assert name, f"{image}: no tag"
        assert "/" not in tag, f"{image}: no tag"
        assert tag != "latest", f"{image}: latest is not a pin"
        assert "$" not in image, f"{image}: tag comes from a variable"


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_image_is_listed_with_its_digests(path: Path) -> None:
    listed = pinned()
    for image in compose_images(path):
        assert image in listed, f"{image} is missing from deploy/images.txt"


def test_every_listed_image_is_used() -> None:
    used = {image for path in COMPOSE_FILES for image in compose_images(path)}
    assert set(pinned()) <= used, sorted(set(pinned()) - used)


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_ports_are_bound_to_loopback(path: Path) -> None:
    document: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name, service in document["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name}: {port} is reachable off-host"


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_service_has_a_healthcheck_and_a_memory_limit(path: Path) -> None:
    document: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name, service in document["services"].items():
        assert "healthcheck" in service, f"{name}: no healthcheck"
        assert "mem_limit" in service, f"{name}: no memory limit"
