# Changelog

All notable changes to this project are recorded here. Format:
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added
- uv project skeleton with ruff, mypy strict and pytest; Makefile with every documented target.
- `faultline` CLI with `version` and `verify-frozen`.
- Typed error hierarchy in `faultline.domain.errors`.
- Domain contracts from SPEC 6.8 in `faultline.domain.contracts`, plus `Budget` and the
  `UtcDatetime` type (naive timestamps rejected, others normalized to UTC). No floating claim: every
  claim in a report reaches evidence through its citations. `Budget.deadline()` fixes the absolute
  deadline once per investigation.
- Configuration: `faultline.config.settings.Settings` (SPEC 14, secrets masked, `require()` fails only
  when a secret is used), `config/models.yaml`, `config/pricing.yaml` (verified 2026-09-24),
  `config/budgets.yaml`, a complete `.env.example`, and `faultline config show`.
- Self-telemetry: structlog JSON logs with ISO-8601 UTC timestamps, `investigation_id` and `case_id`
  bound per context, standard library logs rendered the same way, secret-looking keys masked; an
  OpenTelemetry tracer provider for service `faultline` that exports to Phoenix over OTLP/HTTP only
  when `FAULTLINE_OTLP_ENDPOINT` is set.
- Prompt loader (`faultline.prompts_loader`, SPEC 6.3): `prompts/<agent>/<name>.yaml` validated at
  load (semver version, known tier, id equal to its path, `output_model` a strict pydantic model
  under `faultline.`), templates rendered in a Jinja2 sandbox with strict undefined, missing and
  unused variables rejected, and a SHA-256 `content_hash` over all fields. First prompt:
  `prompts/gateway/probe.yaml` for the live gateway test.
- `faultline.llm.types.RepairCause` and `ValidationFailure`: the cause of each validation repair
  (invalid JSON, extra field, missing field, invalid type, constraint).
- `faultline.evals.manifest`: SHA-256 manifest check of the frozen evaluation data, run in CI and pre-commit.
- GitHub Actions CI (`check`, `verify-frozen`) and pre-commit hooks.
- `make check-frozen-diff`: pull requests fail on any change under `evals/datasets/frozen/`;
  `.github/CODEOWNERS` covers that directory.
- ADRs 0001 to 0003 (Proposed).
- MIT license.
