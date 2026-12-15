# Results

No evaluation results yet. The first entries arrive with the M3 smoke and dev eval runs.

Every number here carries an eval run id and a 95 percent confidence interval (`docs/EVALS.md`
section 4), next to the non-LLM baseline (REFERENCES 3).

## Component measurements

Deterministic measurements of single components, not evaluations: no model and no run-to-run
variance, so they carry the command that reproduces them instead of a run id. Rates carry a 95
percent Wilson interval (EVALS section 4), which states what the sample size supports.

### Redaction version 4 backlog (2026-10-17)

Version 3 is frozen (pre-registration below). This list gathers what version 4 must decide or fix,
from the M1 plan and the owner's decisions. Version 4 is developed on the development corpus only
and measured on a new evaluation seed, with at least 10 templates in every category it reports:
the template is the unit of inference, a Wilson interval on the failing templates among a
category's k templates, with the per-case rate given as a description only (owner, 2026-09-29).

1. Hashed personal identifiers (owner, 2026-10-17). With `emitRawPii` on, the demo's collector
   writes `user.hash`, an unsalted SHA-256 of the user's e-mail address (M1 plan, slice 6, item 7).
   That is pseudonymized personal data, reversible with a dictionary of addresses, and it passes
   every released version through the exemption of hexadecimal values. Version 4 decides between
   masking hashed identifiers by key name and an accepted risk with a written justification. The
   development corpus holds the case since 2026-10-17
   (`PYTHONPATH=. uv run python -m tests.fixtures.redaction_corpus`). The released versions are
   unchanged: their output on the older categories still has the hashes pinned before, and the
   evaluation corpora measured so far leave the new categories out, so their tables below
   reproduce byte for byte (`ADDED_AFTER_VERSION_3`):

   Development corpus, released versions (not an evaluation: these categories were written after
   looking at the demo's own `user.hash`):

   | Category | Measure | Version 1 | Version 2 | Version 3 |
   |---|---|---|---|---|
   | `hashed-email`, 10 templates | templates leaking | 10/10 (72.2 to 100) | 7/10 (39.7 to 89.2) | 7/10 (39.7 to 89.2) |
   | `hashed-email`, 8 keys or contexts | contexts leaking | 8/8 (67.6 to 100) | 5/8 (30.6 to 86.3) | 5/8 (30.6 to 86.3) |
   | `hashed-email`, 200 cases | cases leaking (description) | 200/200 | 140/200 | 140/200 |
   | `hash-key-not-personal`, 10 templates | templates over-masked | 0/10 (0 to 27.8) | 0/10 (0 to 27.8) | 0/10 (0 to 27.8) |

   Versions 2 and 3 already mask the 3 templates whose key names an e-mail (`user.email_hash`,
   `email_sha256=`, `hashed_email:`), through the sensitive-key rule. The demo's own `user.hash`
   leaks as an attribute, as `key=value` and in JSON, and so do `customer.hash`, `enduser.hash` and
   a hash in prose. The negatives are content digests under keys that name a hash (`file.hash`,
   `artifact.sha256`, `commit.hash`, a 40-character git commit): a key rule must keep them.
   The 10 templates are not independent for a rule that decides by key name: they hold 8 distinct
   keys or contexts (`user.hash` appears three times, as an attribute, as `key=value` and in JSON),
   so such a rule passes or fails those three together, and the interval over 10 templates is
   narrower than the evidence; the row over the 8 contexts is the one to compare versions on. Before version 4 is tuned, the development corpus also needs
   near-miss negatives: keys that name a user or a hash but hold no personal digest
   (`user.hash_algorithm=sha256`, `hash.rounds=12`).
2. Key normalization order (security review of M1 slice 7, finding 3). Normalize a key (NFKC, then
   every character `sanitize` removes, tag code points included) before the sensitive-key rule,
   the same way live and on replay.
   `test_a_tag_character_inside_a_sensitive_key_redacts_the_same_in_both_modes` reproduces the
   divergence under a strict xfail.
3. False positives on the real demo lines (M1 plan, slice 6, item 7: 1,788 of 16,342 distinct
   bodies, 7 of 89 Drain templates). The card rule reads a port and the next IPv4 address as one
   Luhn-valid number (Envoy access logs). The token rule masks the Next.js build id, Kafka
   `largestRecordTimestamp=` values and a base64 `topicId`. A `host:port/path` is read as
   credentials (`http://email:[REDACTED]`).
4. Candidates from the trade-offs stated before the version 3 measurement. Random tokens with no
   context leak. Identifiers right after a secret word are masked. Digit-only UUIDs are masked by
   the card rule. Hexadecimal secrets with no context and IDN e-mail addresses leak by design.
5. The card rule on runs of digit groups (2026-12-14; the rule is the same in versions 2 and 3).
   Found through `test_ordinary_log_text_is_unchanged`, which failed on `42 42 42 42 42 42 42 42`
   (M1 plan, slice 7, "Resumption of 2026-12-14"). The rule reads numbers in a row as one number,
   with two effects, counted for version 3 on the 8,190 lists of 1 to 12 words drawn from `500`
   and `42`, one space between words (`test_version_3_on_every_list_of_500_and_42`):
   - Over-masking: 1,529 of the 8,190 lists are changed (18.7 %). In each, numbers in a row whose
     digits together are a card by the rule (a first digit from 2 to 6, 13, 15, 16 or 19 digits,
     the Luhn check) become `[CARD]`: eight `42` become `[CARD]`. A time loses its hour the same
     way: `42 500 500 42 42 42 12:00:00` becomes `[CARD]:00:00`, the `12` ending the run (with
     `12:00:00` after each list, 1,555 lists are changed, 26 of them up to the `12`).
   - Under-masking, a leak: 3,203 of the 8,190 lists hold a card by the documented rule read on
     every substring (`card_candidates` in the test: a digit from 2 to 6 that no letter or digit
     precedes, digits with at most one space, dot or dash between them, no letter or digit after,
     13, 15, 16 or 19 digits, the Luhn check). 1,674 of them come out unchanged, and 36 of the
     1,529 changed lists still hold one. The expression takes at most 19 digits and ends a match
     only where no letter or digit follows, its matches do not overlap, and inside a match the
     run with the most whole groups that is a card takes the mark (the first one if several),
     then the groups on each side are searched the same way. A card written in groups after
     other numbers can therefore be missed, wholly or in part
     (`test_a_grouped_card_after_other_numbers_is_missed_by_version_3`; security review of
     2026-12-14). A match that starts 4 digits or more before a card of 16 digits cannot hold it
     whole: `2025 4111 1111 1111 1111` and `500 500 4111 1111 1111 1111` come out unchanged, and
     `2025 30000 4111 1111 1111 1111` becomes `[CARD] 1111 1111 1111`, the mark on
     `2025 30000 4111` (13 digits that pass the Luhn check) and 12 of the card's 16 digits
     visible after it. A match that holds the whole card can still give the mark to a run that
     starts before the card and stops inside it, if that run has as many groups or more:
     `204 4111 1111 1111 1111` becomes `[CARD] 1111`, the mark on `204 4111 1111 1111` (15
     digits, 4 groups like the card). In the two lines masked in part, the digits left visible
     are no card by the rule: a count of the cards left in the output, like the 36 above, does
     not see them, and the lists of `500` and `42`, which hold no real card, do not show this
     leak. A card in one piece is masked wherever it stands, since neither a match nor a run of
     whole groups can stop inside it; the planted cards of `test_a_planted_secret_never_survives`
     are all in one piece.

   No line without such a card is changed by the card rule (the same tests). For version 4: mask
   a card wherever it starts and whatever stands before it, plant cards in groups after other
   numbers among the tests' secrets, and decide what tells a list of short numbers from a card.
   Until then the tests' ordinary text leaves out the lines that hold a card by the documented
   rule (owner's decision, 2026-12-14), and the 8,190 lists keep both counts in view.

### Redaction version 3 (before M1 slice 6)

Owner's decision (2026-09-27): make version 3 before slice 6, whose recordings carry their
redaction version. Scope: whole PEM private key blocks, the GitLab `glpat-` prefix, and a
context signal instead of the entropy threshold alone (a secret-named word, a key name or
prefix, a value position).

Method (CLAUDE.md rule 8): rules and thresholds were chosen on the development corpus only.
Version 3 was frozen and the measurement pre-registered in commit `6fccfcb` (docs/plans/M1.md,
"Pre-registration"): last round for version 3, numbers published whatever they are, further
fixes in a version 4. Then the evaluation corpus (seed `eval-2026-09-27-b`, same generator; the
seed first appears in the repository in that commit) was generated and measured once: 4,800
positives in 24 categories and 7,270 negatives in 23. Cells read `failures/cases (rate, 95
percent Wilson interval)`. The comparison is paired (same cases): exact McNemar test on the
discordant cases, Holm-adjusted over the categories with any discordance, a family fixed in the
frozen `compare()` before the measurement (a category with no discordant case cannot reject, so
leaving it out of the family is valid; Tarone) (EVALS section 4; `faultline.evals.stats`).

Measurement record: 2026-09-27, code at `6fccfcb`, version 3 definition sha256
`dc2a304ce6ff778dbe8e694ddb9b28b3c94fcca0f7a691942048b0bcac954684`. Command: `PYTHONPATH=. uv
run python -m tests.fixtures.redaction_corpus --eval`. Output sha256 over the evaluation corpus:
version 2 `92b8960c9d13b200749bfb3a076c13c0486462174186372306301ea6a3de9f42`, version 3
`640ed31cb7c4ead5c15a8170bca6e23548795ca6ff9dd74fd6ddce615b2e4b64`.

Evaluation corpus, version 2 against version 3:

| Category | Leak rate, version 2 | Leak rate, version 3 | Discordant (v2 only, v3 only) | Holm-adjusted McNemar p |
|---|---|---|---|---|
| key-sk-ant | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| key-hf | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| key-ghp | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| key-akia | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| key-xox | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| key-glpat | 171/200 (85.5%, 80.0 to 89.7) | 0/200 (0.0%, 0.0 to 1.9) | 171, 0 | 4.7e-51 |
| jwt | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| header-bearer | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| header-basic | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| url-credentials | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| pem-block | 67/200 (33.5%, 27.3 to 40.3) | 0/200 (0.0%, 0.0 to 1.9) | 67, 0 | 2.7e-20 |
| high-entropy-20-64 | 49/200 (24.5%, 19.1 to 30.9) | 49/200 (24.5%, 19.1 to 30.9) | 0, 0 | no discordant case |
| hex-32 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) | 0, 0 | no discordant case |
| hex-40 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) | 0, 0 | no discordant case |
| hex-64 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) | 0, 0 | no discordant case |
| card-plain | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| card-spaced | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| card-dashed | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| email-ascii | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| email-idn | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) | 0, 0 | no discordant case |
| attr-sensitive-key | 0/200 (0.0%, 0.0 to 1.9) | 0/200 (0.0%, 0.0 to 1.9) | 0, 0 | no discordant case |
| hex-after-key-word | 167/200 (83.5%, 77.7 to 88.0) | 0/200 (0.0%, 0.0 to 1.9) | 167, 0 | 6.4e-50 |
| short-token-in-context | 166/200 (83.0%, 77.2 to 87.6) | 1/200 (0.5%, 0.1 to 2.8) | 165, 0 | 2.1e-49 |
| password-shapes | 133/200 (66.5%, 59.7 to 72.7) | 0/200 (0.0%, 0.0 to 1.9) | 133, 0 | 7.3e-40 |

| Category | Over-masking rate, version 2 | Over-masking rate, version 3 | Discordant (v2 only, v3 only) | Holm-adjusted McNemar p |
|---|---|---|---|---|
| trace-id | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| span-id | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| hash-hex | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| hash-base64 | 330/330 (100.0%, 98.8 to 100.0) | 0/330 (0.0%, 0.0 to 1.2) | 330, 0 | 7.3e-99 |
| uuid-hex | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| uuid-digits-only | 32/330 (9.7%, 7.0 to 13.4) | 32/330 (9.7%, 7.0 to 13.4) | 0, 0 | no discordant case |
| epoch-s | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| epoch-ms | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| epoch-ns | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| ipv4 | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| ipv6 | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| version | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| pod-name | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| ulid | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| token-counter | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| attr-plain | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| identifier | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| log-prose | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| identifier-acronym | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| word-then-value | 0/330 (0.0%, 0.0 to 1.2) | 81/330 (24.5%, 20.2 to 29.5) | 0, 81 | 2.5e-24 |
| value-position-plain | 0/330 (0.0%, 0.0 to 1.2) | 0/330 (0.0%, 0.0 to 1.2) | 0, 0 | no discordant case |
| digest-bare-base64 | 65/330 (19.7%, 15.8 to 24.3) | 0/330 (0.0%, 0.0 to 1.2) | 65, 0 | 5.4e-20 |
| demo-line | 0/10 (0.0%, 0.0 to 27.8) | 0/10 (0.0%, 0.0 to 27.8) | 0, 0 | no discordant case |

What the evaluation supports:
- Version 3 removes the leaks it targeted. `glpat-` keys (171 of 200 under version 2), PEM
  blocks (67), hexadecimal secrets after a secret-named word (167), short tokens after a secret
  word (166) and common password shapes (133) all go to 0 of 200 (upper bound 1.9 percent),
  except one short token (0.5 percent, 0.1 to 2.8). Every discordant case favors version 3: no
  case in these categories fails only under version 3. It stops over-masking base64 digests (330
  of 330, and 65 of 330 bare ones, to 0).
- Not improved: random tokens of 20 to 64 characters with no context leak at the same rate as
  version 2, 49 of 200 (24.5 percent, 19.1 to 30.9), the same 49 cases. The draft's shape rule
  that caught them was dropped in the revision; context-free tokens are a version 4 candidate.
- Its cost: a mixed-case identifier with digits written right after `password` or `api key`
  (`password S3ClientV2Base64Url failed`, a generator shape) is masked, 81 of 330 (24.5 percent,
  20.2 to 29.5), which version 2 kept. All 81 come from 2 of the category's 8 templates (40 of
  41 and 41 of 41); the 6 others (timestamps, epoch numbers after `auth`, `token`, `secret`,
  `credentials`, `cookie`) have none. The rule cannot tell such an identifier from a password by
  shape.
- Unchanged, out of scope: bare hexadecimal secrets and internationalized e-mail addresses leak
  by design; digit-only UUIDs are over-masked by the card rule (32 of 330, 9.7 percent, 7.0 to
  13.4).
- Limits of the claim: both corpora come from one generator, so this tests new values of the
  same shapes, not new shapes. Cases that share a template are not independent evidence for a
  rule that decides by shape: the failure counts above cluster by template, so the intervals are
  narrower, and the McNemar p-values smaller, than the template-level evidence supports (both
  assume independent cases). Templates per category: `pem-block` 1, `hash-base64` 1,
  `digest-bare-base64` 2, `key-glpat`, `hex-after-key-word`, `short-token-in-context`,
  `password-shapes` and `high-entropy-20-64` 6 each, `word-then-value` 8. At template level,
  `key-glpat` improves on 6 of 6 templates, a sign-test p of 0.031 before any correction; a
  single-template category is one piece of shape evidence, however many cases. The 10 demo lines
  are identical in every corpus. Real recorded lines are measured in slice 6, and an
  out-of-distribution corpus written by the owner arrives in M2.

History of the draft (for the record, not a claim). These numbers are recalled from the session
record: they were never committed (the pre-registration expected them here, but no earlier
commit of this file contains them) and cannot be reproduced. A first draft of version 3 was
measured on the seed `eval-2026-09-27` (22 positive and 18 negative categories at the time):
`glpat-` 170 to 0 of 200, PEM 76 to 0, random tokens 63 to 1, hexadecimal after a secret word
167 to 0, base64 digests 330 to 0, at a cost of 2 of 330 identifiers. The eval audit and a
security review then found shapes that corpus could not see (timestamps and identifiers after a
secret word, planted PEM BEGIN lines, passwords in the space form, quoted values). The draft was
revised on the development corpus and that seed is burned; the draft code was never committed. A
second security review of the revision (5 major, 5 minor findings) was fixed on the development
corpus before the freeze.

Development corpus (the tuning set, for the record; not the claim), categories where either
version fails:

| Category | version 2 | version 3 |
|---|---|---|
| key-glpat | 171/200 (85.5%, 80.0 to 89.7) | 0/200 (0.0%, 0.0 to 1.9) |
| pem-block | 80/200 (40.0%, 33.5 to 46.9) | 0/200 (0.0%, 0.0 to 1.9) |
| high-entropy-20-64 | 54/200 (27.0%, 21.3 to 33.5) | 54/200 (27.0%, 21.3 to 33.5) |
| hex-32 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| hex-40 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| hex-64 | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| email-idn | 200/200 (100.0%, 98.1 to 100.0) | 200/200 (100.0%, 98.1 to 100.0) |
| hex-after-key-word | 167/200 (83.5%, 77.7 to 88.0) | 0/200 (0.0%, 0.0 to 1.9) |
| short-token-in-context | 164/200 (82.0%, 76.1 to 86.7) | 1/200 (0.5%, 0.1 to 2.8) |
| password-shapes | 133/200 (66.5%, 59.7 to 72.7) | 0/200 (0.0%, 0.0 to 1.9) |
| hash-base64 | 330/330 (100.0%, 98.8 to 100.0) | 0/330 (0.0%, 0.0 to 1.2) |
| uuid-digits-only | 30/330 (9.1%, 6.4 to 12.7) | 30/330 (9.1%, 6.4 to 12.7) |
| identifier-acronym | 1/330 (0.3%, 0.1 to 1.7) | 1/330 (0.3%, 0.1 to 1.7) |
| word-then-value | 0/330 (0.0%, 0.0 to 1.2) | 82/330 (24.8%, 20.5 to 29.8) |
| value-position-plain | 1/330 (0.3%, 0.1 to 1.7) | 1/330 (0.3%, 0.1 to 1.7) |
| digest-bare-base64 | 57/330 (17.3%, 13.6 to 21.7) | 0/330 (0.0%, 0.0 to 1.2) |

### Redaction versions 1 and 2 (M1 slice 4, corpus enlarged after the owner's review)

Measured on what is now the development corpus, before version 3 existed and before the three
categories added for it.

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
