"""`open_schema_parts`: the parts of an output schema a model cannot be constrained to write."""

from typing import Any

import pytest
from pydantic import JsonValue

from faultline.llm.types import open_schema_parts

CLOSED: dict[str, Any] = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "additionalProperties": False,
}


def closed_with(**extra: Any) -> dict[str, Any]:
    return {**CLOSED, **extra}


def test_a_closed_object_has_no_open_part() -> None:
    assert open_schema_parts(CLOSED) == []


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "object", "additionalProperties": {"type": "string"}}, "$"),  # open map
        ({"type": "object", "properties": {}}, "$"),  # additionalProperties absent
        ({"type": "object", "additionalProperties": True}, "$"),
        ({}, "$"),  # untyped, as `JsonValue` produces
        ({"type": ["object", "null"], "additionalProperties": False}, "$"),  # list-valued type
        ({"type": "array"}, "$"),  # no items: elements unconstrained
        ({"type": "array", "items": True}, "$.items"),  # boolean subschema
        (closed_with(patternProperties={"^x": {"type": "string"}}), "$ (patternProperties)"),
        (closed_with(unevaluatedProperties=False), "$ (unevaluatedProperties)"),
        (closed_with(definitions={"X": {}}), "$ (definitions)"),
        ({"type": "array", "prefixItems": [{"type": "integer"}]}, "$ (prefixItems)"),
        ({"not": {"type": "string"}, "type": "string"}, "$ (not)"),
        ({"anyOf": [{"type": "string"}, {}]}, "$.anyOf[1]"),
        (closed_with(properties={"m": {"$ref": "#/$defs/M"}}, **{"$defs": {"M": {}}}), "$.$defs.M"),
    ],
)
def test_open_parts_are_found(schema: JsonValue, expected: str) -> None:
    assert expected in open_schema_parts(schema)


def test_nested_open_map_path() -> None:
    schema = closed_with(
        properties={"inner": {"type": "object", "additionalProperties": {"type": "integer"}}}
    )
    assert open_schema_parts(schema) == ["$.inner"]
