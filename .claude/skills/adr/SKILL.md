---
name: adr
description: Create a new Architecture Decision Record for Faultline when a significant technical decision is made or reversed.
argument-hint: "[short-title]"
---

1. Find the highest number in `docs/adr/` and create `docs/adr/NNNN-<kebab-case-title>.md` from
   `docs/adr/0000-template.md` for "$ARGUMENTS".
2. Fill every section from the current conversation and the code: context, decision, at least two
   alternatives with the reason each was rejected, consequences (good and bad), and a concrete "revisit if"
   trigger (a metric or event).
3. Add a line to `docs/adr/README.md` (create it if missing): number, title, status, date.
4. Keep it under one page. Plain language, no em dashes.
