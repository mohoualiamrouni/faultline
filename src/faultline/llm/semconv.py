"""Span attribute names for model calls.

GenAI names follow the OpenTelemetry GenAI semantic conventions (development status), checked on
2026-09-25 against open-telemetry/semantic-conventions-genai, docs/gen-ai/gen-ai-spans.md at commit
be23fcc250f7. They are spelled out here rather than imported from `opentelemetry-semantic-
conventions` 0.65b0, which still names the cache write attribute `cache_creation`. Recheck on each
upgrade of the OpenTelemetry packages.
"""

from typing import Final

OPERATION_CHAT: Final = "chat"
OUTPUT_TYPE_JSON: Final = "json"

GEN_AI_OPERATION_NAME: Final = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME: Final = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL: Final = "gen_ai.request.model"
GEN_AI_REQUEST_MAX_TOKENS: Final = "gen_ai.request.max_tokens"
GEN_AI_OUTPUT_TYPE: Final = "gen_ai.output.type"
GEN_AI_RESPONSE_MODEL: Final = "gen_ai.response.model"
GEN_AI_RESPONSE_ID: Final = "gen_ai.response.id"
GEN_AI_RESPONSE_FINISH_REASONS: Final = "gen_ai.response.finish_reasons"
# Includes cached input, as the conventions require.
GEN_AI_USAGE_INPUT_TOKENS: Final = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS: Final = "gen_ai.usage.output_tokens"
GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS: Final = "gen_ai.usage.cache_read.input_tokens"
GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS: Final = "gen_ai.usage.cache_write.input_tokens"
ERROR_TYPE: Final = "error.type"

FAULTLINE_AGENT: Final = "faultline.agent"
FAULTLINE_TIER: Final = "faultline.tier"
FAULTLINE_PROMPT_ID: Final = "faultline.prompt_id"
FAULTLINE_PROMPT_VERSION: Final = "faultline.prompt_version"
FAULTLINE_PROMPT_HASH: Final = "faultline.prompt_hash"
FAULTLINE_INVESTIGATION_ID: Final = "faultline.investigation_id"
FAULTLINE_ATTEMPT: Final = "faultline.attempt"
FAULTLINE_COST_USD: Final = "faultline.cost_usd"
FAULTLINE_VALIDATION_CAUSES: Final = "faultline.validation.causes"
FAULTLINE_TRUNCATED_VARIABLES: Final = "faultline.truncated_variables"
FAULTLINE_CONSTRAINED_DECODING: Final = "faultline.constrained_decoding"
