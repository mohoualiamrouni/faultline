---
name: error-analysis
description: Categorize failed dev-split cases from a Faultline eval run into the failure-mode taxonomy and propose the next iteration. Dev split only. Run it as /error-analysis <run-id>.
argument-hint: "[run-id]"
disable-model-invocation: true
context: fork
---

Analyze eval run $0 in `evals/runs/$0/`.

1. Confirm from `run.json` that the suite is `dev` or `smoke`. If any test split is involved, stop and
   report that error analysis on test splits is not allowed.
2. Select up to 20 failed cases (AC@1 miss or any unsupported claim), stratified by scenario family.
3. For each case, read the label (`case.yaml`), the report and the trajectory. Assign one primary failure
   mode from `docs/EVALS.md` section 7 and at most one secondary. Point to the exact step (agent, tool call,
   evidence id) where the investigation went wrong.
4. Write `docs/error-analysis/$0.md`: counts per failure mode; a short paragraph per dominant mode with two
   case examples; three concrete, testable changes ranked by expected impact per unit of effort, each
   naming the metric or ablation that would confirm it.
5. Append a one-line summary to `docs/ERROR_ANALYSIS.md`.

Do not modify code, prompts or labels.
