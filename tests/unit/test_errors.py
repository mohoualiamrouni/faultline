import pytest

from faultline.domain import errors


@pytest.mark.parametrize(
    "error_type",
    [
        errors.ConfigError,
        errors.SchemaValidationFailed,
        errors.ProviderError,
        errors.ProviderUnavailable,
        errors.PromptError,
        errors.BackendUnavailable,
        errors.FrozenManifestMismatch,
    ],
)
def test_every_error_is_a_faultline_error(error_type: type[errors.FaultlineError]) -> None:
    assert issubclass(error_type, errors.FaultlineError)


def test_provider_unavailable_is_a_provider_error() -> None:
    assert issubclass(errors.ProviderUnavailable, errors.ProviderError)


def test_budget_exceeded_carries_the_dimension() -> None:
    error = errors.BudgetExceeded("usd", "spent 0.51 of 0.50 USD")
    assert isinstance(error, errors.FaultlineError)
    assert error.dimension == "usd"
    assert str(error) == "spent 0.51 of 0.50 USD"
