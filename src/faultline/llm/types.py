"""Types of the LLM gateway (SPEC 6.2).

Requests, responses, token usage and the call record the gateway keeps for every attempt. Repair
accounting is part of the record: every validation repair says why the response failed, so the cost
of strict contracts (`extra="forbid"`, ranges, literals) is measured instead of assumed. A
controlled study found schema-constrained interfaces losing accuracy through formatting failures
rather than reasoning errors (REFERENCES, "What the literature warns about").
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from faultline.config.models import TierName
from faultline.domain.errors import SchemaValidationFailed
from faultline.domain.time import UtcDatetime

TokenCount = Annotated[int, Field(ge=0)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TokenUsage(_Frozen):
    """Tokens of one call, split by the price each type is billed at.

    `input_tokens` counts uncached input only (the Anthropic convention). The OpenTelemetry
    `gen_ai.usage.input_tokens` attribute includes cached tokens: use `total_input_tokens` for it.
    """

    input_tokens: TokenCount = 0
    output_tokens: TokenCount = 0
    cache_read_input_tokens: TokenCount = 0
    cache_write_5m_input_tokens: TokenCount = 0
    cache_write_1h_input_tokens: TokenCount = 0

    @property
    def cache_write_input_tokens(self) -> int:
        return self.cache_write_5m_input_tokens + self.cache_write_1h_input_tokens

    @property
    def total_input_tokens(self) -> int:
        return self.input_tokens + self.cache_read_input_tokens + self.cache_write_input_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input_tokens + self.output_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_write_5m_input_tokens=self.cache_write_5m_input_tokens
            + other.cache_write_5m_input_tokens,
            cache_write_1h_input_tokens=self.cache_write_1h_input_tokens
            + other.cache_write_1h_input_tokens,
        )


class Message(_Frozen):
    role: Literal["user", "assistant"]
    content: str


class LLMRequest(_Frozen):
    """What the gateway asks a provider for. Providers translate it to their own API."""

    model: Annotated[str, Field(min_length=1)]
    system: str
    messages: tuple[Message, ...]
    max_output_tokens: Annotated[int, Field(gt=0)]
    timeout_seconds: Annotated[float, Field(gt=0)]
    output_name: Annotated[str, Field(min_length=1)]  # name of the output model
    output_schema: dict[str, JsonValue]  # JSON schema of the output model


class LLMResponse(_Frozen):
    text: str
    usage: TokenUsage
    model: str | None = None  # the model that answered, as the provider reports it
    response_id: str | None = None
    finish_reason: str | None = None
    # Whether the provider guaranteed decoding to the output schema. Each provider states it, so a
    # call is never counted as constrained by default: the Anthropic provider always sends strict
    # structured outputs, the OpenAI-compatible provider sends a non-strict schema. The gateway's
    # validation and repair apply either way.
    constrained: bool


class RepairCause(StrEnum):
    """Why a model response failed validation against its output model."""

    INVALID_JSON = "invalid_json"  # not parseable as JSON at all
    EXTRA_FIELD = "extra_field"  # a field the output model does not define
    MISSING_FIELD = "missing_field"  # a required field is absent
    INVALID_TYPE = "invalid_type"  # wrong JSON type, or a value outside an enum or literal
    CONSTRAINT = "constraint"  # right type, but a range, length, pattern or model rule failed
    OTHER = "other"  # any pydantic error type not mapped above


class ValidationFailure(BaseModel):
    """One failed validation of a model response, kept on the call record of that attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    causes: tuple[RepairCause, ...]  # distinct causes, sorted
    locations: tuple[str, ...]  # dotted field paths, in pydantic's order
    error_count: int


_EXACT: dict[str, RepairCause] = {
    "json_invalid": RepairCause.INVALID_JSON,
    "extra_forbidden": RepairCause.EXTRA_FIELD,
    "missing": RepairCause.MISSING_FIELD,
    "enum": RepairCause.INVALID_TYPE,
    "literal_error": RepairCause.INVALID_TYPE,
    "is_instance_of": RepairCause.INVALID_TYPE,
    "value_error": RepairCause.CONSTRAINT,
    "assertion_error": RepairCause.CONSTRAINT,
    "finite_number": RepairCause.CONSTRAINT,
    "string_pattern_mismatch": RepairCause.CONSTRAINT,
    "timezone_aware": RepairCause.CONSTRAINT,
}
_CONSTRAINT_PREFIXES = ("greater_than", "less_than", "too_short", "too_long", "string_too_")
_TYPE_SUFFIXES = ("_type", "_parsing")


def classify_error_type(error_type: str) -> RepairCause:
    """Map one pydantic error type code to a repair cause. Pure."""
    if error_type in _EXACT:
        return _EXACT[error_type]
    if error_type.endswith(_TYPE_SUFFIXES):
        return RepairCause.INVALID_TYPE
    if error_type.startswith(_CONSTRAINT_PREFIXES):
        return RepairCause.CONSTRAINT
    return RepairCause.OTHER


def describe_validation_error(error: ValidationError) -> ValidationFailure:
    """Summarize a pydantic `ValidationError` for the call record."""
    details = error.errors(include_url=False, include_input=False)
    causes = sorted({classify_error_type(detail["type"]) for detail in details})
    return ValidationFailure(
        causes=tuple(causes),
        locations=tuple(".".join(str(part) for part in detail["loc"]) for detail in details),
        error_count=len(details),
    )


class Truncation(_Frozen):
    """A prompt variable that the length cap cut (`SanitizedText.truncated`). Never silent."""

    variable: str  # repair variables are prefixed `repair.`
    original_chars: Annotated[int, Field(ge=0)]
    truncated_chars: Annotated[int, Field(gt=0)]


class CallRecord(_Frozen):
    """One provider call (one attempt), as the gateway accounts for it."""

    investigation_id: str
    agent: str
    tier: TierName
    provider: str
    model: str  # the model requested; prices are looked up for this id
    response_model: str | None
    prompt_id: str
    prompt_version: str
    prompt_hash: str
    attempt: Annotated[int, Field(ge=1)]
    started_at: UtcDatetime
    latency_seconds: Annotated[float, Field(ge=0)]
    usage: TokenUsage
    usd: Annotated[Decimal, Field(ge=0)]  # charged: the actual cost of this call
    # Held on the budget while the call was in flight (`worst_case_usage`). The gap between the two
    # measures how loose the worst case is (M0 plan, risk 16).
    reserved_tokens: Annotated[int, Field(ge=0)] = 0
    reserved_usd: Annotated[Decimal, Field(ge=0)] = Decimal(0)
    validation_failure: ValidationFailure | None = None
    truncations: tuple[Truncation, ...] = ()
    constrained_decoding: bool = True

    @property
    def truncated(self) -> bool:
        """True when any variable of this call was cut by the length cap."""
        return bool(self.truncations)


@dataclass(frozen=True)
class StructuredResult[T: BaseModel]:
    """A validated output and the record of every attempt that produced it."""

    value: T
    calls: tuple[CallRecord, ...]

    @property
    def usd(self) -> Decimal:
        return sum((call.usd for call in self.calls), Decimal(0))

    @property
    def usage(self) -> TokenUsage:
        return sum((call.usage for call in self.calls), TokenUsage())


class StructuredOutputFailed(SchemaValidationFailed):
    """Both attempts failed validation. Carries their records, so their cost is not lost."""

    def __init__(self, message: str, calls: Sequence[CallRecord]) -> None:
        super().__init__(message)
        self.calls = tuple(calls)


_REPAIR_MESSAGES: dict[str, str] = {
    "json_invalid": "not valid JSON",
    "missing": "required field is missing",
    "extra_forbidden": "unexpected field",
}
_UNKNOWN_FIELD = "<unknown field>"


def schema_field_names(schema: JsonValue) -> frozenset[str]:
    """Every property name anywhere in a JSON schema, including `$defs`. Pure."""
    names: set[str] = set()
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            names.update(properties)
        for value in schema.values():
            names |= schema_field_names(value)
    elif isinstance(schema, list):
        for item in schema:
            names |= schema_field_names(item)
    return frozenset(names)


_TYPING_KEYS = frozenset({"type", "anyOf", "oneOf", "allOf", "$ref", "enum", "const"})
# Keywords pydantic emits for closed models that structured outputs either enforce or that the SDK
# moves into descriptions while pydantic still validates them. Anything else (`patternProperties`,
# `prefixItems`, `not`, `if`, `definitions`, ...) is refused rather than guessed about.
_KNOWN_KEYWORDS = _TYPING_KEYS | frozenset(
    {
        "properties", "required", "additionalProperties", "items", "$defs", "title",
        "description", "default", "format", "discriminator", "pattern", "minLength", "maxLength",
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems",
    }
)  # fmt: skip


def open_schema_parts(schema: JsonValue, path: str = "$") -> list[str]:
    """Paths of the parts of a JSON schema a model output must not contain (ADR 0003). Pure.

    Refused: an object that accepts keys it does not declare (`additionalProperties` other than
    `false`, as an open `dict[str, str]` produces), which constrained decoding silently closes to
    `{}`; an untyped value (as `JsonValue` produces) or a boolean subschema; a list-valued `type`;
    an array without `items`; and any keyword outside the known set, reported with its name.
    """
    if not isinstance(schema, dict):
        return [path]
    found: list[str] = []
    if unknown := sorted(schema.keys() - _KNOWN_KEYWORDS):
        found.append(f"{path} ({', '.join(unknown)})")
    kind = schema.get("type")
    if not _TYPING_KEYS & schema.keys() or isinstance(kind, list):
        found.append(path)
    if kind == "object" and schema.get("additionalProperties") is not False:
        found.append(path)
    if kind == "array" and "items" not in schema:
        found.append(path)
    for key, prefix in (("properties", ""), ("$defs", "$defs.")):
        children = schema.get(key)
        if isinstance(children, dict):
            for name, child in children.items():
                found += open_schema_parts(child, f"{path}.{prefix}{name}")
    if "items" in schema:
        found += open_schema_parts(schema["items"], f"{path}.items")
    for key in ("anyOf", "oneOf", "allOf"):
        variants = schema.get(key)
        if isinstance(variants, list):
            for index, variant in enumerate(variants):
                found += open_schema_parts(variant, f"{path}.{key}[{index}]")
    additional = schema.get("additionalProperties")
    if isinstance(additional, dict):
        found += open_schema_parts(additional, f"{path}.additionalProperties")
    return found


def describe_errors_for_repair(error: ValidationError, output: type[BaseModel]) -> str:
    """One `path: problem` line per error, built only from the schema and pydantic's error type.

    The model wrote the invalid answer, possibly echoing hostile telemetry, so nothing it wrote is
    copied: not the input values, not pydantic's messages (a custom validator can quote the input),
    and not the names of fields the schema does not define (an extra key can be an instruction).
    Pure.
    """
    known = schema_field_names(output.model_json_schema())
    lines = []
    for detail in error.errors(include_url=False, include_input=False, include_context=False):
        location = detail["loc"]
        if detail["type"] == "extra_forbidden":
            location = location[:-1]  # the extra key itself is model text
        path = ".".join(
            str(part) if isinstance(part, int) or part in known else _UNKNOWN_FIELD
            for part in location
        )
        problem = _REPAIR_MESSAGES.get(detail["type"], f"invalid value ({detail['type']})")
        lines.append(f"{path or '(root)'}: {problem}")
    return "\n".join(lines)
