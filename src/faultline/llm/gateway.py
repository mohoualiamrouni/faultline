"""The LLM gateway (SPEC 6.2): every model call in Faultline goes through `LLMGateway.structured`.

One call to `structured`:

1. checks that every variable is `SanitizedText` and that the prompt's output model is the one the
   caller expects, then renders the prompt;
2. resolves the prompt's tier to a model and a provider from `config/models.yaml`;
3. reserves the call on the investigation budget, calls the provider under a timeout capped by the
   time left before the deadline, prices the usage and records it on the budget;
4. validates the response against the output model; on failure, sends the repair turn
   (`prompts/gateway/repair.yaml`) and tries once more, then raises `StructuredOutputFailed`. The
   invalid answer is untrusted (it may echo hostile telemetry): it goes back sanitized and
   JSON-encoded inside the repair prompt, never as an assistant turn, and the error list is built
   from the schema only (`describe_errors_for_repair`).

Each attempt is one span with the OpenTelemetry GenAI attributes and Faultline's own (agent,
prompt id, version and hash, investigation id, cost, attempt, truncated variables), and one
`llm.call` log line. Neither carries prompt or response text, nor exception messages. A variable
cut by the length cap is recorded on the call record (`truncations`), the span and a warning log.

Budget: every attempt reserves its worst case (`worst_case_usage`, SDK retries included) before
the call, so parallel callers cannot overshoot a cap together. The reservation is settled with the
actual usage when the call returns, with nothing when the provider rejected it unprocessed, and
with the worst case on any other failure, which may have been billed.

Deferred to M3 (ADR 0001): circuit breaker, fallback model per tier, dev-only response cassette.
"""

import asyncio
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer
from pydantic import BaseModel, ValidationError

from faultline.config.models import FaultlineConfig, ModelTier
from faultline.domain.errors import (
    ConfigError,
    PromptError,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
)
from faultline.llm import semconv
from faultline.llm.budgets import BudgetTracker, Reservation, utc_now
from faultline.llm.pricing import cost_usd
from faultline.llm.provider import LLMProvider
from faultline.llm.types import (
    CallRecord,
    LLMRequest,
    LLMResponse,
    Message,
    StructuredOutputFailed,
    StructuredResult,
    TokenUsage,
    Truncation,
    ValidationFailure,
    describe_errors_for_repair,
    describe_validation_error,
)
from faultline.observability.logging import get_logger
from faultline.prompts_loader import DEFAULT_PROMPTS_DIR, Prompt, load_prompt
from faultline.security.sanitize import SanitizedText, sanitize

REPAIR_PROMPT_ID = "gateway/repair"
MAX_ATTEMPTS = 2  # the first answer and one repair (SPEC 6.2)

log = get_logger(__name__)


@dataclass(frozen=True)
class _Attempt[T: BaseModel]:
    response: LLMResponse
    record: CallRecord
    outcome: T | ValidationError  # the validated output, or why validation failed


@dataclass(frozen=True)
class _CallContext:
    prompt: Prompt
    tier: ModelTier
    provider: LLMProvider
    agent: str
    investigation_id: str
    budget: BudgetTracker


class LLMGateway:
    def __init__(
        self,
        config: FaultlineConfig,
        providers: Mapping[str, LLMProvider],
        *,
        prompts_dir: Path = DEFAULT_PROMPTS_DIR,
        tracer: Tracer | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        for name, tier in config.models.tiers.items():
            # Fail at startup, not after a paid call: an unpriced call cannot be charged.
            if tier.model not in config.pricing.models:
                raise ConfigError(f"tier {name}: no price for model {tier.model!r} in pricing.yaml")
        self._config = config
        self._providers = dict(providers)
        self._repair = load_prompt(REPAIR_PROMPT_ID, prompts_dir)
        self._tracer = tracer or trace.get_tracer(__name__)
        self._clock = clock

    async def structured[T: BaseModel](
        self,
        prompt: Prompt,
        variables: Mapping[str, SanitizedText],
        *,
        output: type[T],
        agent: str,
        budget: BudgetTracker,
        investigation_id: str,
    ) -> StructuredResult[T]:
        """Run `prompt` and return its output validated as `output`, with one record per attempt."""
        if prompt.output_model is not output:
            raise PromptError(
                f"prompt {prompt.id} produces {prompt.output_model.__name__}, not {output.__name__}"
            )
        for name, value in variables.items():
            if not isinstance(value, SanitizedText):
                raise PromptError(
                    f"prompt {prompt.id}: variable {name!r} must be SanitizedText; "
                    "pass it through faultline.security.sanitize.sanitize"
                )
        rendered = prompt.render({name: value.text for name, value in variables.items()})
        tier = self._config.models.tiers[prompt.model_tier]
        provider = self._providers.get(tier.provider)
        if provider is None:
            raise ConfigError(
                f"no provider configured for {tier.provider!r} (tier {prompt.model_tier}): "
                "set its key or base URL in .env"
            )
        context = _CallContext(prompt, tier, provider, agent, investigation_id, budget)

        messages = [Message(role="user", content=rendered.user)]
        truncations = _truncations(variables)
        calls: list[CallRecord] = []
        for attempt in range(1, MAX_ATTEMPTS + 1):
            request = LLMRequest(
                model=tier.model,
                system=rendered.system,
                messages=tuple(messages),
                max_output_tokens=tier.max_output_tokens,
                timeout_seconds=tier.timeout_seconds,  # capped by the deadline in `_attempt`
                output_name=output.__name__,
                output_schema=output.model_json_schema(),
            )
            result = await self._attempt(context, request, output, attempt, truncations)
            calls.append(result.record)
            if not isinstance(result.outcome, ValidationError):
                return StructuredResult(value=result.outcome, calls=tuple(calls))
            repair_variables = {
                "output_name": sanitize(output.__name__),
                "previous_answer": sanitize(result.response.text),
                "errors": sanitize(describe_errors_for_repair(result.outcome, output)),
            }
            repair = self._repair.render(
                {name: value.text for name, value in repair_variables.items()}
            )
            messages = [messages[0], Message(role="user", content=repair.user)]
            truncations = _truncations(variables) + _truncations(repair_variables, "repair.")
        raise StructuredOutputFailed(
            f"prompt {prompt.id}: output failed {output.__name__} validation "
            f"after {MAX_ATTEMPTS} attempts",
            calls,
        )

    async def _attempt[T: BaseModel](
        self,
        context: _CallContext,
        request: LLMRequest,
        output: type[T],
        attempt: int,
        truncations: tuple[Truncation, ...],
    ) -> _Attempt[T]:
        worst = worst_case_usage(request, context.provider.attempts_per_call)
        worst_usd = cost_usd(request.model, worst, self._config.pricing)
        reservation = await context.budget.reserve_llm_call(worst.total_tokens, worst_usd)
        # Charged the actual usage when the call returns and nothing when the provider rejected it
        # unprocessed. Any other failure (timeout, overload, refusal, cancellation, a bug) may have
        # been billed, so it is charged the worst case. `settle` never awaits: it runs on
        # cancellation too.
        charge, charge_usd = worst, worst_usd
        try:
            result = await self._call(context, request, output, attempt, truncations, reservation)
        except ProviderRejected:
            charge, charge_usd = TokenUsage(), Decimal(0)
            raise
        except BaseException as error:
            log.warning(
                "llm.failure_charged_worst_case",
                investigation_id=context.investigation_id,
                prompt_id=context.prompt.id,
                attempt=attempt,
                error_type=type(error).__name__,
                usd=str(worst_usd),
            )
            raise
        else:
            charge, charge_usd = result.record.usage, result.record.usd
        finally:
            context.budget.settle(reservation, charge, charge_usd)
        return result

    async def _call[T: BaseModel](
        self,
        context: _CallContext,
        request: LLMRequest,
        output: type[T],
        attempt: int,
        truncations: tuple[Truncation, ...],
        reservation: Reservation,
    ) -> _Attempt[T]:
        timeout = min(request.timeout_seconds, context.budget.seconds_left())
        request = request.model_copy(update={"timeout_seconds": max(timeout, 0.001)})
        with self._tracer.start_as_current_span(
            f"{semconv.OPERATION_CHAT} {request.model}",
            kind=SpanKind.CLIENT,
            attributes=self._request_attributes(context, request, attempt),
            # Exception messages can quote provider payloads: only the class name goes on the span.
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            started_at = self._clock()
            started = time.perf_counter()
            try:
                async with asyncio.timeout(request.timeout_seconds):
                    response = await context.provider.complete(request)
            except TimeoutError as timeout_error:
                error = ProviderTimeout(
                    f"{context.provider.name} timed out after {request.timeout_seconds:.1f}s"
                )
                self._fail_span(span, error, context, attempt)
                raise error from timeout_error
            except ProviderError as provider_error:
                self._fail_span(span, provider_error, context, attempt)
                raise
            except Exception as unexpected:
                # Not a provider error: still marked on the span by class name, then re-raised.
                self._fail_span(span, unexpected, context, attempt)
                raise
            latency = time.perf_counter() - started

            usd = cost_usd(request.model, response.usage, self._config.pricing)
            outcome: T | ValidationError
            failure: ValidationFailure | None = None
            try:
                outcome = output.model_validate_json(response.text)
            except ValidationError as error:
                outcome = error
                failure = describe_validation_error(error)

            record = CallRecord(
                investigation_id=context.investigation_id,
                agent=context.agent,
                tier=context.prompt.model_tier,
                provider=context.provider.name,
                model=request.model,
                response_model=response.model,
                prompt_id=context.prompt.id,
                prompt_version=context.prompt.version,
                prompt_hash=context.prompt.content_hash,
                attempt=attempt,
                started_at=started_at,
                latency_seconds=latency,
                usage=response.usage,
                usd=usd,
                reserved_tokens=reservation.tokens,
                reserved_usd=reservation.usd,
                validation_failure=failure,
                truncations=truncations,
                constrained_decoding=response.constrained,
            )
            span.set_attributes(self._response_attributes(response, record))
        log.info(
            "llm.call",
            investigation_id=context.investigation_id,
            agent=context.agent,
            tier=record.tier,
            model=record.model,
            prompt_id=record.prompt_id,
            prompt_version=record.prompt_version,
            attempt=attempt,
            input_tokens=response.usage.total_input_tokens,
            output_tokens=response.usage.output_tokens,
            usd=str(usd),
            latency_seconds=round(latency, 3),
            validation_causes=[str(cause) for cause in failure.causes] if failure else [],
        )
        for truncation in truncations:
            log.warning(
                "llm.variable_truncated",
                investigation_id=context.investigation_id,
                prompt_id=context.prompt.id,
                attempt=attempt,
                variable=truncation.variable,
                original_chars=truncation.original_chars,
                truncated_chars=truncation.truncated_chars,
            )
        return _Attempt(response, record, outcome)

    @staticmethod
    def _request_attributes(
        context: _CallContext, request: LLMRequest, attempt: int
    ) -> dict[str, str | int]:
        return {
            semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_CHAT,
            semconv.GEN_AI_PROVIDER_NAME: context.provider.name,
            semconv.GEN_AI_REQUEST_MODEL: request.model,
            semconv.GEN_AI_REQUEST_MAX_TOKENS: request.max_output_tokens,
            semconv.GEN_AI_OUTPUT_TYPE: semconv.OUTPUT_TYPE_JSON,
            semconv.FAULTLINE_AGENT: context.agent,
            semconv.FAULTLINE_TIER: context.prompt.model_tier,
            semconv.FAULTLINE_PROMPT_ID: context.prompt.id,
            semconv.FAULTLINE_PROMPT_VERSION: context.prompt.version,
            semconv.FAULTLINE_PROMPT_HASH: context.prompt.content_hash,
            semconv.FAULTLINE_INVESTIGATION_ID: context.investigation_id,
            semconv.FAULTLINE_ATTEMPT: attempt,
        }

    @staticmethod
    def _response_attributes(
        response: LLMResponse, record: CallRecord
    ) -> dict[str, str | int | float | list[str]]:
        usage = response.usage
        attributes: dict[str, str | int | float | list[str]] = {
            semconv.GEN_AI_USAGE_INPUT_TOKENS: usage.total_input_tokens,
            semconv.GEN_AI_USAGE_OUTPUT_TOKENS: usage.output_tokens,
            semconv.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS: usage.cache_read_input_tokens,
            semconv.GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS: usage.cache_write_input_tokens,
            semconv.GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS_LEGACY: usage.cache_write_input_tokens,
            semconv.FAULTLINE_COST_USD: float(record.usd),
            semconv.FAULTLINE_CONSTRAINED_DECODING: record.constrained_decoding,
        }
        if response.model:
            attributes[semconv.GEN_AI_RESPONSE_MODEL] = response.model
        if response.response_id:
            attributes[semconv.GEN_AI_RESPONSE_ID] = response.response_id
        if response.finish_reason:
            attributes[semconv.GEN_AI_RESPONSE_FINISH_REASONS] = [response.finish_reason]
        if record.truncations:
            attributes[semconv.FAULTLINE_TRUNCATED_VARIABLES] = [
                truncation.variable for truncation in record.truncations
            ]
        if record.validation_failure:
            attributes[semconv.FAULTLINE_VALIDATION_CAUSES] = [
                str(cause) for cause in record.validation_failure.causes
            ]
        return attributes

    @staticmethod
    def _fail_span(span: trace.Span, error: Exception, context: _CallContext, attempt: int) -> None:
        error_type = type(error).__name__
        span.set_attribute(semconv.ERROR_TYPE, error_type)
        span.set_status(Status(StatusCode.ERROR, error_type))
        log.warning(
            "llm.call_failed",
            investigation_id=context.investigation_id,
            agent=context.agent,
            prompt_id=context.prompt.id,
            attempt=attempt,
            error_type=error_type,
        )


# An upper bound, not an estimate: one token per character (CJK text and symbol-heavy logs come
# close to that), a fixed overhead for the hidden structured-output and formatting tokens, and
# every input token priced as a 1-hour cache write, the highest input price in pricing.yaml.
WORST_CASE_OVERHEAD_TOKENS = 1024


def worst_case_usage(request: LLMRequest, attempts: int = 1) -> TokenUsage:
    """An upper bound on the billable usage of one call that may make `attempts` HTTP attempts,
    each with the full input and `max_output_tokens`. Pure."""
    characters = (
        len(request.system)
        + sum(len(message.content) for message in request.messages)
        + len(json.dumps(request.output_schema))
    )
    return TokenUsage(
        cache_write_1h_input_tokens=(characters + WORST_CASE_OVERHEAD_TOKENS) * attempts,
        output_tokens=request.max_output_tokens * attempts,
    )


def _truncations(
    variables: Mapping[str, SanitizedText], prefix: str = ""
) -> tuple[Truncation, ...]:
    return tuple(
        Truncation(
            variable=f"{prefix}{name}",
            original_chars=value.original_chars,
            truncated_chars=value.truncated_chars,
        )
        for name, value in sorted(variables.items())
        if value.truncated
    )
