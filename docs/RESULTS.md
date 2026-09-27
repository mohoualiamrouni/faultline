# Results

No evaluation results yet. The first entries arrive with the M3 smoke and dev eval runs.

Every number here carries an eval run id and a 95 percent confidence interval (`docs/EVALS.md`
section 4), next to the non-LLM baseline (REFERENCES 3).

## Component measurements

Deterministic measurements of single components, not evaluations: no sampling and no model, so
they carry the command and commit that reproduce them instead of a run id and an interval.

### Redaction (M1 slice 4)

Corpus: `tests/fixtures/redaction_corpus.py`, generated at run time (never committed as data):
26 positives (synthetic secrets in provider formats planted in demo-shaped log lines, the three
`emitRawPii` attributes of the pinned demo, and the bypass shapes found by the slice 4 security
review: JSON-escaped values, percent-encoded addresses, dotted cards, cards next to other digits,
fullwidth and zero-width attribute keys) and 25 negatives (real messages from the demo 3.1.0
source, and values an investigation must keep: trace and span ids, UUIDs including a digit-heavy
one, ULIDs, pod names, product ids, IP addresses, timestamps including epoch milliseconds,
microseconds and nanoseconds, a Luhn-invalid 16-digit order number, hashes, token counters).
Command: `PYTHONPATH=. uv run python -m tests.fixtures.redaction_corpus`. Measured 2026-09-27.

| Version | Leak rate | Leaked | Over-masking rate | Over-masked |
|---|---|---|---|---|
| 1 (M0 rules) | 14/26 | an opaque 32-character token, 6 card shapes, 2 CVVs, a JSON-escaped password, a percent-encoded address, 2 disguised keys, the `emitRawPii` attributes | 2/25 | `max_tokens=4096`, `input_tokens=1200 output_tokens=340` |
| 2 (current) | 1/26 | the opaque 32-character token | 0/25 | none |

Cost: every rule is linear. 100 KB of hostile input (such as `token.token.token...`, which took
46.7 s for 5,000 characters with the M0 expression) is redacted in under 2 s by each version
(`tests/unit/security/test_redaction_linear.py`); version 1's output is unchanged, checked against
the M0 expressions on 6,000 generated inputs per run.

The remaining leak is a limit of any fixed entropy threshold (REFERENCES 33): over 500 random
alphanumeric tokens per length, the 4.5-bit limit catches 0 percent at 20 characters, 3 percent at
24, 65 percent at 32, 96 percent at 40 and 100 percent at 64. A token after a secret-named key
(`token=`, `password:`) or in a known provider format is caught at any length.
