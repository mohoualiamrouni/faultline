from pathlib import Path

import pytest

from faultline.config.settings import Settings, env_var_name

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def hermetic_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests never read the developer's `.env` or inherit settings from the shell."""
    for field in Settings.model_fields:
        monkeypatch.delenv(env_var_name(field), raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def cli_leaves_logging_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI configures process-wide logging on a stream the test runner closes afterwards;
    tests keep structlog's defaults. `test_cli_logs_are_utc_json_on_stderr` turns it back on."""
    monkeypatch.setattr("faultline.cli.configure_logging", lambda **_: None)
