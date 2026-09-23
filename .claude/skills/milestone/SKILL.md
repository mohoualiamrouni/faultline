---
name: milestone
description: Plan-then-build workflow for one Faultline milestone (M0 to M9). Run it as /milestone M3.
argument-hint: "[milestone-id]"
disable-model-invocation: true
---

# Milestone $0

## Repository state
!`git status --short || true`
!`git log --oneline -8 || true`

## Workflow

1. Read the "$0" section of `docs/MILESTONES.md` in full, then every `docs/SPEC.md` and `docs/EVALS.md`
   section it references, then the ADRs in `docs/adr/`. If $0 is not the next milestone marked "Not
   started" or "In progress" in the status table, tell me and stop.
2. Inspect the code this milestone touches. Note what already exists, what is missing, and anything that
   contradicts the spec.
3. Resuming: if `docs/plans/$0.md` already exists and $0 is "In progress", do not rewrite the plan. Read
   it and `git log`, tell me which slices are done and which one is next, and wait for my go before
   continuing at step 5. Otherwise write `docs/plans/$0.md` containing:
   - the objective in two sentences;
   - ordered vertical slices, each shippable and testable on its own;
   - files to create or change, per slice;
   - tests per slice;
   - how each acceptance criterion will be verified (exact command or test name);
   - new dependencies, each with a one-line reason;
   - risks and open questions;
   - expected paid API usage and its cost cap.
4. Stop and ask me to approve or edit the plan. Write no code before I approve.
5. After approval, mark $0 "In progress" in the status table and implement slice by slice. After each
   slice run `make check`, fix failures, and commit with a Conventional Commit message.
6. If the smoke suite exists and you changed behavior that evals measure, run `/eval-smoke`.
7. Before calling $0 done, verify every acceptance criterion and paste the evidence (command output
   excerpts, test names, eval run ids). Then update the status table, `CHANGELOG.md`, and `README.md`
   where behavior changed, and record decisions with `/adr`.
8. Finish with: what was built, evidence per criterion, known gaps, and the first thing you would do in
   the next milestone.
