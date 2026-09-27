# Results

No evaluation results yet. The first entries arrive with the M3 smoke and dev eval runs.

Every number here carries an eval run id and a 95 percent confidence interval (`docs/EVALS.md`
section 4), next to the non-LLM baseline (REFERENCES 3).

## Component measurements

Deterministic measurements of single components, not evaluations: no model and no run-to-run
variance, so they carry the command that reproduces them instead of a run id. Rates carry a 95
percent Wilson interval (EVALS section 4), which states what the sample size supports.

### Redaction (M1 slice 4, corpus enlarged after the owner's review)

Corpus: `tests/fixtures/redaction_corpus.py`, generated at run time (never committed as data):
4,200 positives in 21 categories of 200 (secrets planted in demo-shaped log lines, and
attributes under sensitive keys, including the `emitRawPii` shapes and disguised keys) and 5,290
negatives: 16 categories of 330, plus the 10 distinct real messages of the demo source, counted
as n = 10 because repeating them would not make them independent cases. Cells read
`failures/cases (rate, 95 percent Wilson interval)` (`faultline.evals.stats.wilson_interval`).
The intervals are conditional on this synthetic generator: for the prefix, header and URL
categories a rule decides from the format, so 200 draws show the rule works on the generator's
shapes, not on every real secret. Command:
`PYTHONPATH=. uv run python -m tests.fixtures.redaction_corpus`. Measured 2026-09-27, on the
commit that adds this section; the counts are pinned by
`test_failures_per_category_are_what_docs_results_says`.

| Category | Leak rate, version 1 | Leak rate, version 2 (current) |
|---|---|---|
| key-sk-ant | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| key-hf | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| key-ghp | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| key-akia | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| key-xox | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| key-glpat | 200/200 (100.0%, 98.1 to 100.0) | 171/200 (85.5%, 80.0 to 89.7) |
| jwt | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| header-bearer | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| header-basic | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| url-credentials | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| pem-block | 200/200 (100.0%, 98.1 to 100.0) | 80/200 (40.0%, 33.5 to 46.9) |
| high-entropy-20-64 | 200/200 (100.0%, 98.1 to 100.0) | 54/200 (27.0%, 21.3 to 33.5) |
| hex-32 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| hex-40 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| hex-64 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| card-plain | 200/200 (100.0%, 98.1 to 100.0) | 0/200 (0.0%, 0.0 to 1.9) |
| card-spaced | 200/200 (100.0%, 98.1 to 100.0) | 0/200 (0.0%, 0.0 to 1.9) |
| card-dashed | 200/200 (100.0%, 98.1 to 100.0) | 0/200 (0.0%, 0.0 to 1.9) |
| email-ascii | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) |
| email-idn | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| attr-sensitive-key | 200/200 (100.0%, 98.1 to 100.0) | 0/200 (0.0%, 0.0 to 1.9) |

| Category | Over-masking rate, version 1 | Over-masking rate, version 2 (current) |
|---|---|---|
| trace-id | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| span-id | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| hash-hex | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| hash-base64 | 0/330 (0.0%, 0.0 to 1.2) | 330/330 (100.0%, 98.8 to 100.0) |
| uuid-hex | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| uuid-digits-only | 0/330 (0.0%, 0.0 to 1.2) | 30/330 (9.1%, 6.4 to 12.7) |
| epoch-s | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| epoch-ms | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| epoch-ns | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| ipv4 | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| ipv6 | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| version | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| pod-name | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| ulid | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| token-counter | 330/330 (100.0%, 98.8 to 100.0) | 0/330 (0.0%, 0.0 to 1.2) |
| attr-plain | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) |
| demo-line | 0/10 (0.0%, 0.0 to 27.8) | 0/10 (0.0%, 0.0 to 27.8) |

What the intervals support, for version 2:
- No leak in 200 cases (under 1.9 percent) for the known provider prefixes other than GitLab
  (`sk-ant-`, `hf_`, `ghp_`, `AKIA`, `xox`), JWTs, Bearer and Basic headers, URL credentials,
  card numbers in three formats, ASCII e-mail addresses and attributes under sensitive keys.
- Leaks, by cause (candidates for a version 3, M1 plan):
  - `glpat-` (GitLab) has no prefix rule, and 26 characters are too short for the entropy limit.
  - High-entropy tokens leak by length, which is the claim that holds (the pooled 27 percent
    depends on the generator's uniform mix of lengths): 48 of 60 between 20 and 31 characters
    (80.0 percent, 68.2 to 88.2), 6 of 72 between 32 and 47 (8.3 percent, 3.9 to 17.0), 0 of 68
    between 48 and 64 (0.0 to 5.3). The entropy of an n-character string is at most log2(n)
    (REFERENCES 33).
  - PEM blocks: every leaking block leaks exactly one line, the last and shorter one (9 to 35
    characters); a block rule would catch it.
  - Bare hexadecimal secrets (32, 40, 64) leak by design: by value they look like trace ids and
    hashes. Under a secret-named key they are masked
    (`test_hex_under_a_secret_key_is_masked_by_the_key_rule`); written as `auth_token <hex>`,
    with no separator, they leak (found by the eval audit).
  - Internationalized e-mail addresses (IDN domains, non-ASCII local parts) are not matched.
- Over-masking: none in 330 (under 1.2 percent) for trace and span ids, hexadecimal hashes,
  hexadecimal UUIDs, epoch times, IP addresses, versions, pod names, ULIDs, token counters and
  plain attributes. Two shapes are over-masked:
  - base64 digests (`sha256-<base64>`, as in subresource integrity): 330 of 330, caught by the
    entropy rule;
  - UUIDs made of digits only, a stress shape rare in real data: 30 of 330 (9.1 percent, 6.4 to
    12.7), where the card search inside digit groups finds a Luhn-valid 16-digit run.
- Version 1 masked no card, PEM block, high-entropy token or sensitive attribute, and
  over-masked every token counter line (`input_tokens=1200`).

Cost: every rule is linear. 100 KB of hostile input (such as `token.token.token...`, which took
46.7 s for 5,000 characters with the M0 expression) is redacted in under 2 s by each version
(`tests/unit/security/test_redaction_linear.py`); version 1's output is unchanged, checked against
the M0 expressions on 6,000 generated inputs per run.
