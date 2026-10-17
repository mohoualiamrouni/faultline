"""`status.upstream` (SPEC 6.4.1), a stub in M1.

The provider name is checked by `StatusUpstream` and must also be a key of `PROVIDERS`, which maps
it to a fixed status URL in code, and the tool passes that URL to the backend: a model can never
choose a host (security reviews of slices 1 and 3). Incident text is quoted.
No provider is configured yet, so the tool fetches nothing and says so; the demo has no external
dependency with a public status page. Real providers and their recorded responses arrive with a
scenario that needs them.
"""

from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.calls import StatusUpstream
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.tools import digests as fmt
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext

PROVIDERS: Final[dict[str, str]] = {}


class Upstream:
    bounds: Bounds = "investigation"

    def query_window(self, call: StatusUpstream, context: ToolContext) -> TimeWindow:
        return context.bounds

    async def fetch(
        self,
        call: StatusUpstream,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        if call.provider not in PROVIDERS:
            return {"provider": call.provider, "configured": False}
        status = await backend.upstream_status(call.provider, PROVIDERS[call.provider])
        return {
            "provider": call.provider,
            "configured": True,
            "indicator": status.indicator,
            "incidents": [fmt.clean(incident, rules) for incident in status.incidents],
        }

    def render(self, call: StatusUpstream, window: TimeWindow, result: JsonObject) -> Digest:
        if not result["configured"]:
            return Digest(
                [f"status.upstream provider={call.provider}: no status source is configured for"
                 " this provider; nothing was fetched"]
            )  # fmt: skip
        incidents = result.get("incidents")
        rows = [fmt.quoted(str(item)) for item in incidents] if isinstance(incidents, list) else []
        return Digest(
            [f"status.upstream provider={call.provider}: indicator {result['indicator']}"], rows
        )
