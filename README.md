# Faultline

Evidence-grounded, multi-agent incident investigator for microservices, evaluated with chaos
engineering. When an alert fires, specialist agents gather evidence from metrics, logs, traces,
change history and source code, test competing root-cause hypotheses, and write a report in which
every claim cites a replayable query. Every evaluation incident is injected on purpose, so the true
root cause is known.

Status: milestone M0 (foundations) done on 2026-09-27 (pull request #1), except the paid live test,
which waits for an API key; M1 (tools, MCP, snapshot and replay) is in progress. See
`docs/MILESTONES.md`. What runs today: the domain contracts, configuration, the prompt loader, and
the LLM gateway with its budgets, cost accounting, validation repair and traces, driven by a
scripted fake model in the tests (no container, no paid API); the 14 v1 telemetry tools over a
recorded snapshot (replay), with versioned redaction and an append-only evidence ledger in
Postgres; the core and LLMOps service stacks; and the OpenTelemetry Demo with Alertmanager.

## Requirements

- Linux or WSL 2. Developed on ARM64 under WSL 2 (`docs/ENVIRONMENT.md`); x86-64 Linux runs the CI.
- [uv](https://docs.astral.sh/uv/) 0.12 or later. It installs Python 3.12 if needed.
- GNU make, bash, git, curl.
- Later, not for the quickstart: Docker Engine with Compose 2.24 or later (for the service stacks),
  and an Anthropic API key (for `make test-live` only).

## Quickstart

```bash
git clone https://github.com/mohoualiamrouni/faultline.git
cd faultline
make setup    # install the locked dependencies and the pre-commit hooks
make check    # format check, lint, strict type check, unit tests
uv run faultline --help
```

`make check` makes no network call, starts no container and calls no paid API (CLAUDE.md rule 7).
It is the command CI runs on every push.

## Configuration

Settings come from environment variables, then from a `.env` file in the working directory, then
from defaults (`src/faultline/config/settings.py`). Model tiers, prices and budgets live in
`config/*.yaml`.

```bash
cp .env.example .env               # every variable, documented; never commit .env
uv run faultline config show       # resolved settings and YAML configuration, secrets masked
```

Nothing in the quickstart needs a secret. `ANTHROPIC_API_KEY` is read only when a model is called.
The provider factory refuses to start when `ANTHROPIC_LOG`, `OPENAI_LOG`, `ANTHROPIC_BASE_URL`,
`OPENAI_BASE_URL` or the SDKs' custom header and organization variables are set, since those would
log prompts or send them elsewhere.

## Commands

`make help` prints this list from the Makefile.

### Development: no container, no paid API

| Command | What it does |
| --- | --- |
| `make setup` | Install the locked dependencies (`uv sync --locked`) and the pre-commit hooks |
| `make check` | Format check, lint (ruff), type check (mypy, strict on `src/`), unit tests |
| `make fmt` | Format and autofix the Python code |
| `make test` | Unit tests only |
| `make verify-frozen` | Check the frozen evaluation data against its SHA-256 manifest (no data until M2) |
| `make check-frozen-diff` | Fail if `evals/datasets/frozen/` differs from `BASE` (default `origin/main`) |
| `make compose-config` | Validate the compose files, pulling nothing |
| `uv run faultline version` | Print the installed version |
| `uv run faultline config show` | Print the resolved configuration, secrets masked |
| `uv run faultline verify-frozen` | Same check as `make verify-frozen` |

### Paid API

| Command | What it does |
| --- | --- |
| `make test-live` | One call to the fast tier through the real gateway; skipped without `ANTHROPIC_API_KEY`. Worst case 0.035 USD per run, typically under 0.01 USD; each run appends its cost to `data/live/cost-log.jsonl` |

### Containers

These start local services on 127.0.0.1 only. Both refuse to start when the Windows disk that backs
WSL has too little free space (`deploy/disk_guard.sh`). Verified on the development machine on
2026-09-26 and 2026-09-27: all five core and LLMOps services healthy, the demo up in 103 s from a
cold start, shop and flag UI answering 200, Alertmanager holding the test alert and the watchdog.
The demo images take 13.0 GB on disk and the core and LLMOps images 4.5 GB (`docs/ENVIRONMENT.md`).

| Command | What it does |
| --- | --- |
| `make up` / `make down` | Postgres with pgvector and Redis; Phoenix (LLM traces, port 6006), Prometheus (19090) and Grafana (13000) for Faultline itself. Needs 8 GB free |
| `make check-arch` | Check every pinned image against its registry: same digest, `linux/arm64` still present |
| `make demo-fetch` | Download the OpenTelemetry Demo 3.1.0 and verify its SHA-256 and commit |
| `make demo-config` | Render the Faultline overlay and fail if any resolved image is not pinned |
| `make demo-up` / `make demo-down` | The demo with Alertmanager added; shop at http://localhost:8080/, flags at `/feature`. Needs 20 GB free; once the images are local, `DEMO_MIN_FREE_GB=8` lowers the guard |
| `make demo-alert-test` | Post a synthetic alert and wait for it and the always-firing watchdog in Alertmanager |
| `make db-roles` | Create the application role `faultline_app` on an existing Postgres volume (new volumes get it at init) |
| `make db-upgrade` | Apply the evidence ledger migrations as the owner (`FAULTLINE_MIGRATION_DATABASE_URL`) |
| `make test-int` | Integration tests against Postgres from `make up`, each session in a throwaway database |

### Tools on a recorded snapshot (M1, replay mode)

```bash
make up && make db-roles && make db-upgrade   # db-roles only for a volume created before M1
export FAULTLINE_CASES_DIR=tests/fixtures/snapshots   # the synthetic snapshot
uv run faultline tools list
uv run faultline tools call metrics.service_kpis --snapshot synthetic-payment-v1 \
  --params '{"service": "checkout", "window": {"start": "2026-09-27T11:58:00Z", "end": "2026-09-27T12:07:00Z"}}'
uv run faultline evidence replay <ev_id printed above>   # recomputes the full result, compares hashes
```

`--ledger memory` skips Postgres. The application connects as `faultline_app`, which can only read
and append evidence; migrations connect as the owner. Full results go to `FAULTLINE_EVIDENCE_DIR`
(default `data/evidence`).

Windows come from the alert the snapshot's data follows, never from the case (ADR 0010): on the
synthetic snapshot the alert started at 12:02, so "now" is 12:07, the end of the recorded data,
and a window that ends later is refused.

### Telemetry tools over MCP (M1)

`faultline-telemetry` serves the same 14 tools to an MCP client such as Claude Code: streamable
HTTP on 127.0.0.1 only, every request with the bearer token `FAULTLINE_MCP_TOKEN` (at least 32
characters; `.env.example` shows how to make one). Set it in `.env` for the server, and export the
same value in the shell where Claude Code runs.

```bash
# replay: a snapshot, from the alert its data follows
FAULTLINE_CASES_DIR=tests/fixtures/snapshots \
  make mcp-telemetry MCP_ARGS="--snapshot synthetic-payment-v1 --ledger memory"
# live: the running demo (`make demo-up`), from an alert Alertmanager holds (--alert) or from now
make mcp-telemetry MCP_ARGS="--mode live"
```

Then, in another terminal:

```bash
claude mcp add --transport http faultline-telemetry http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $FAULTLINE_MCP_TOKEN"
```

That stores the token in `~/.claude.json`. To keep it out of every file, put a `.mcp.json` in the
directory where Claude Code starts; Claude Code expands the variable from its environment, and
asks before it uses a server from a project's `.mcp.json`:

```json
{
  "mcpServers": {
    "faultline-telemetry": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer ${FAULTLINE_MCP_TOKEN}" }
    }
  }
}
```

One server process is one investigation (`mcp_<ulid>`, printed when it starts), with the tool
call budget of `config/budgets.yaml`; a call can name another id of the same form with
`investigation_id`. Every call writes one evidence row, as `faultline tools call` does, and
`faultline evidence replay` recomputes it. On WSL 2, Windows programs (browsers included) reach
127.0.0.1 ports of the Linux side through localhost forwarding: the token is the boundary.

### Later milestones

`make chaos-campaign` (M2), `make eval-smoke` and `make eval-dev` (M3) print
`not implemented yet (<milestone>)` and exit 0.

## Documentation

- `docs/SPEC.md`: behavior and architecture
- `docs/EVALS.md`: how quality is measured
- `docs/MILESTONES.md`: plan and status; `docs/plans/M0.md`: the current milestone in detail
- `docs/adr/`: architecture decisions
- `docs/ENVIRONMENT.md`: the development machine and its constraints

## License

MIT, see `LICENSE`.
