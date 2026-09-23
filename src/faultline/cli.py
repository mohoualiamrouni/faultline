"""Command-line entry point: `uv run faultline --help`."""

import typer

from faultline import __version__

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
