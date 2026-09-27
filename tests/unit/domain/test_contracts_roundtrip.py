import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from faultline.domain import contracts
from faultline.domain.base import Contract
from tests.unit.domain.strategies import ALL_CONTRACTS


def test_every_contract_has_a_strategy() -> None:
    defined = {
        name
        for name, value in vars(contracts).items()
        if isinstance(value, type) and issubclass(value, Contract) and value is not Contract
    }
    assert defined == set(ALL_CONTRACTS)


@pytest.mark.parametrize("name", sorted(ALL_CONTRACTS))
@given(data=st.data())
def test_json_roundtrip(name: str, data: st.DataObject) -> None:
    original = data.draw(ALL_CONTRACTS[name])
    assert isinstance(original, BaseModel)
    restored = type(original).model_validate_json(original.model_dump_json())
    assert restored == original


@pytest.mark.parametrize("name", sorted(ALL_CONTRACTS))
def test_json_schema_is_generated(name: str) -> None:
    model = getattr(contracts, name)
    schema = model.model_json_schema()
    assert schema["additionalProperties"] is False
