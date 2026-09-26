"""CLAUDE.md rule 1: provider SDKs are imported only under `faultline.llm.providers`."""

import ast
from pathlib import Path

import pytest

from tests.unit.conftest import REPO_ROOT

SDKS = {"anthropic", "openai"}
ALLOWED = REPO_ROOT / "src" / "faultline" / "llm" / "providers"
PYTHON_FILES = sorted((REPO_ROOT / "src").rglob("*.py")) + sorted(
    (REPO_ROOT / "tests").rglob("*.py")
)


def imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("path", PYTHON_FILES, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_provider_sdks_are_imported_only_by_the_providers(path: Path) -> None:
    if path.is_relative_to(ALLOWED):
        return
    assert not imported_roots(path) & SDKS, f"{path} imports a provider SDK"


def test_the_check_sees_the_providers() -> None:
    assert imported_roots(ALLOWED / "anthropic.py") & SDKS == {"anthropic"}
    assert imported_roots(ALLOWED / "openai_compat.py") & SDKS == {"openai"}
