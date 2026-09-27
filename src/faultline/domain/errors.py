"""Typed exceptions. Every module raises one of these, never a bare Exception."""


class FaultlineError(Exception):
    """Base class for every error Faultline raises on purpose."""


class ConfigError(FaultlineError):
    """Configuration is missing, malformed or inconsistent."""


class BudgetExceeded(FaultlineError):
    """An investigation budget limit was reached.

    `dimension` names the limit that tripped, for example "llm_calls", "usd" or "deadline", so the
    orchestrator can conclude with what it has and report why it stopped.
    """

    def __init__(self, dimension: str, message: str) -> None:
        super().__init__(message)
        self.dimension = dimension


class SchemaValidationFailed(FaultlineError):
    """A model response failed validation against its output model, even after the repair retry."""


class ProviderError(FaultlineError):
    """A model provider returned an error that retrying will not fix."""


class ProviderUnavailable(ProviderError):
    """A model provider is unreachable, timed out, or kept failing after retries."""


class ProviderRejected(ProviderError):
    """The provider refused the request before processing it (a 4xx other than 408, 409 and 429).
    Nothing was generated, so nothing is billed."""


class OutputSchemaUnsupported(ProviderRejected):
    """The output model cannot be sent as a structured output schema, so the call was refused
    before it left the process. Nothing was sent, so nothing is billed (ADR 0003)."""


class ProviderTimeout(ProviderUnavailable):
    """A model call timed out. The provider may still bill it: the budget charges the worst case."""


class PromptError(FaultlineError):
    """A prompt file is missing, invalid, or failed to render."""


class BackendUnavailable(FaultlineError):
    """A telemetry backend could not be queried. Becomes evidence, never a crash (SPEC 11)."""


class FrozenManifestMismatch(FaultlineError):
    """The frozen evaluation data does not match its checksum manifest."""
