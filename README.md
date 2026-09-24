# Faultline

Evidence-grounded, multi-agent incident investigator for microservices, evaluated with chaos
engineering. Work in progress: milestone M0 (foundations), see `docs/MILESTONES.md`.

## Quickstart

Requirements: Linux or WSL 2, [uv](https://docs.astral.sh/uv/) 0.12 or later, GNU make, git.

```bash
make setup    # install locked dependencies and the pre-commit hooks
make check    # format check, lint, typecheck, unit tests
uv run faultline --help
```

`make help` lists every target. Targets for later milestones print `not implemented yet (<milestone>)`.

## Documentation

- `docs/SPEC.md`: behavior and architecture
- `docs/EVALS.md`: how quality is measured
- `docs/MILESTONES.md`: plan and status
- `docs/adr/`: architecture decisions

## License

MIT, see `LICENSE`.
