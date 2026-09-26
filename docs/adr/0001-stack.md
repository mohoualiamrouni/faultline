# 0001. Stack and M0 scope of the LLM gateway

- Date: 2026-09-24
- Status: Accepted

## Context
Faultline needs a stack before any code beyond the skeleton exists. Constraints: one developer, an
ARM64 laptop with an 11 GB WSL 2 VM and a single shared disk (ENVIRONMENT.md), evals that must be
reproducible from locked dependencies, and a hard rule that every model call is costed and traced.
SPEC section 12 lists the stack. SPEC 6.2 also asks the gateway for a circuit breaker per provider, a
fallback model per tier and a dev-only response cassette, none of which is in the M0 scope list.

## Decision
- The stack is SPEC section 12 as written: Python 3.12 managed by uv with a committed `uv.lock`,
  ruff, mypy strict on `src/`, pytest with hypothesis, Pydantic v2, the official Anthropic SDK and the
  OpenAI SDK for OpenAI-compatible local endpoints, OpenTelemetry with Phoenix, Postgres with pgvector,
  Redis, Docker Compose, GitHub Actions.
- Each dependency enters `pyproject.toml` in the milestone that first uses it. M0 adds no LangGraph,
  SQLAlchemy, arq, DuckDB, FastAPI or ML packages.
- Provider SDKs are imported only under `src/faultline/llm/`, enforced by a unit test.
- The M0 gateway has timeouts and jittered retries. The circuit breaker, the fallback model per tier
  and the response cassette are deferred to M3, when the first agent node makes more than one call per
  investigation and a fallback can be measured.

## Alternatives considered
- Poetry or pip-tools instead of uv: slower resolution and no single tool for Python version, lock and
  run; uv is already installed and verified on the machine (0.12.18).
- A framework-provided model layer (LangChain chat models, LiteLLM): hides token usage and cache
  accounting behind another abstraction, and cost per call is a measured output of every eval.
- Building the breaker, fallback and cassette in M0: about a day of work with no consumer until M3,
  and their thresholds would be guessed rather than measured on real investigations.

## Consequences
- A clean clone reproduces the exact environment with `make setup`.
- Adding a provider means one module under `llm/providers/` and one pricing entry.
- Until M3, a provider outage fails the call after retries instead of switching model. Acceptable while
  only the live test and unit tests call the gateway.

## Revisit if
- uv, or any stack package, lacks an ARM64 Linux wheel for a dependency a milestone needs.
- A live provider outage blocks work before M3 (move the breaker and fallback forward).
