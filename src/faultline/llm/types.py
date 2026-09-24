"""Types of the LLM gateway (SPEC 6.2).

Slice 6 of M0 adds the request, response, usage and call record types here. This module starts
with the repair accounting: every validation repair records why the response failed, so the cost of
strict contracts (`extra="forbid"`, ranges, literals) is measured instead of assumed. A controlled
study found schema-constrained interfaces losing accuracy through formatting failures rather than
reasoning errors (REFERENCES, "What the literature warns about").
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, ValidationError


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
