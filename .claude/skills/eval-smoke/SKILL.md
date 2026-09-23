---
name: eval-smoke
description: Run the Faultline smoke eval suite and compare it with the accepted baseline. Use after changes to prompts, agents, tools, retrieval, model routing or budgets.
argument-hint: "[eval-config-name]"
---

If the smoke suite does not exist yet (before M3), say so and stop.

1. Run `make eval-smoke CONFIG=$ARGUMENTS` (an empty value uses the default config).
2. Run `uv run faultline eval compare evals/baselines/smoke.json latest`.
3. Report a table with: metric, baseline, candidate, delta, 95% interval, gate status (gates are in
   `docs/EVALS.md` section 5). List the case ids that flipped from pass to fail and from fail to pass, and
   give the run id.
4. If a gate fails, identify the most likely cause from `git diff` and the prompt hashes recorded in the
   run, but change no code or prompts inside this skill.
5. Never open or modify files under `evals/datasets/frozen/`.
