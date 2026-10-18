"""Typed exceptions. Every module raises one of these, never a bare Exception."""

from datetime import datetime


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


class ChangeFeedUnavailable(BackendUnavailable):
    """The change feed's database refused or failed a write; the batch was not stored."""


class TimestampError(FaultlineError):
    """A timestamp is naive, malformed or not finite (CLAUDE.md rule 13): rejected, not guessed."""


class ToolError(FaultlineError):
    """A tool call could not run as asked (for example, its window is outside the data)."""


class ToolPermissionDenied(FaultlineError):
    """An agent called a tool outside its allowlist (SPEC 10, least privilege). A policy
    violation: raised, never turned into evidence, and counted by the red-team suite."""


class SnapshotError(FaultlineError):
    """A recorded snapshot is missing, malformed, or does not match its manifest."""


class CaseRefused(SnapshotError):
    """The recorder refuses a case under the rules of ADR 0010, so it is not recorded.

    `reason` is a fixed code for the refusal journal; `alert_start` is the start of the case's
    alert when one was chosen, so the journal can state how late it came.
    """

    def __init__(self, reason: str, message: str, alert_start: datetime | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.alert_start = alert_start


class SnapshotCatalogMismatch(SnapshotError):
    """The snapshot was recorded with a different metric catalog, so its series do not mean what
    the current tools expect. Re-record it; never replay it (M1 plan, condition 1)."""


class WindowOutsideSnapshot(SnapshotError, ToolError):
    """A query window is not covered by the recorded data."""


class FrozenManifestMismatch(FaultlineError):
    """The frozen evaluation data does not match its checksum manifest."""
