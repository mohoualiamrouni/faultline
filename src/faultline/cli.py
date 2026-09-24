"""Command-line entry point: `uv run faultline --help`."""

import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from faultline import __version__
from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError, FrozenManifestMismatch
from faultline.evals.manifest import FROZEN_DIR, verify_frozen

app = typer.Typer(
    name="faultline",
    help="Evidence-grounded incident investigator for microservices.",
    no_args_is_help=True,
    add_completion=False,
)
config_app = typer.Typer(help="Inspect the resolved configuration.", no_args_is_help=True)
app.add_typer(config_app, name="config")


@app.callback()
def main() -> None:
    """Faultline command-line interface."""


@app.command()
def version() -> None:
    """Print the installed Faultline version."""
    typer.echo(__version__)


@app.command("verify-frozen")
def verify_frozen_command(
    root: Annotated[
        Path | None, typer.Option(help=f"Frozen data directory. Default: {FROZEN_DIR}")
    ] = None,
) -> None:
    """Check the frozen evaluation data against its SHA-256 manifest."""
    try:
        checked = verify_frozen(root)
    except FrozenManifestMismatch as error:
        typer.echo(f"verify-frozen: FAILED: {error}", err=True)
        raise typer.Exit(code=1) from error
    if checked is None:
        typer.echo(f"verify-frozen: no frozen split yet (M2), {root or FROZEN_DIR} does not exist")
    else:
        typer.echo(f"verify-frozen: OK, {checked} files match {root or FROZEN_DIR}/MANIFEST.sha256")


@config_app.command("show")
def config_show() -> None:
    """Print the resolved settings and YAML configuration as JSON. Secrets are masked."""
    try:
        settings = Settings()
        config = load_config(settings)
    except ValidationError as error:
        # Field paths and messages only: str(error) would echo the offending input values.
        details = error.errors(include_url=False, include_input=False, include_context=False)
        for detail in details:
            location = ".".join(str(part) for part in detail["loc"])
            typer.echo(f"config: FAILED: {location}: {detail['msg']}", err=True)
        raise typer.Exit(code=1) from error
    except ConfigError as error:
        typer.echo(f"config: FAILED: {error}", err=True)
        raise typer.Exit(code=1) from error
    resolved = {
        "settings": settings.model_dump(mode="json"),
        "config": config.model_dump(mode="json"),
    }
    typer.echo(json.dumps(resolved, indent=2, sort_keys=True))
