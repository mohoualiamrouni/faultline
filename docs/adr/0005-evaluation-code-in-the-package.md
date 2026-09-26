# 0005. Evaluation code lives in the package, datasets stay outside

- Date: 2026-09-24
- Status: Accepted

## Context
SPEC section 13 put the evaluation code (`runner.py`, `report.py`, `scorers/`, `stats/`, `judges/`)
in a top-level `evals/` directory next to the datasets. The first piece of that code, the frozen-split
manifest check, has to be importable from the `faultline` CLI, so it had to ship in the wheel. A
top-level package named `evals` collides with an existing PyPI distribution: OpenAI's evals framework
installs `import evals`. Whichever is installed second shadows the other.

## Decision
Evaluation code lives under `src/faultline/evals/` and is imported as `faultline.evals`. The top-level
`evals/` directory holds data and suite definitions only (`splits.yaml`, `baselines/`, `datasets/`,
`runs/`), never Python code, and is not packaged. Code that reads the datasets resolves them from the
source checkout and fails outside one (see `faultline.evals.manifest`).

## Alternatives considered
- Keep top-level `evals` and ship it in the wheel: the name collision is real, and the wheel would
  need exclusions to keep datasets out of it.
- Rename the top-level package (for example `faultline_evals`): avoids the collision but leaves two
  first-party packages, two import roots and two mypy targets for one project.

## Consequences
- One import root, one mypy target, and the CLI can call eval code without path tricks.
- Datasets stay out of the wheel with no exclusion rules.
- Eval commands only work from a source checkout; that is where the data lives anyway.

## Revisit if
- Eval datasets need to be distributed to users who do not clone the repository.
