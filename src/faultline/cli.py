"""Command-line entry point: `uv run faultline --help`."""

from pathlib import Path
from typing import Annotated

import typer

from faultline import __version__
from faultline.domain.errors import FrozenManifestMismatch
from faultline.evals.manifest import FROZEN_DIR, verify_frozen

app = typer.Typer(
    name="faultline",
    help="Evidence-grounded incident investigator for microservices.",
    no_args_is_help=True,
    add_completion=False,
)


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
