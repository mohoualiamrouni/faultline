# Faultline: Claude Code instruction pack

Faultline is an evidence-grounded, multi-agent AI SRE that investigates production incidents across
metrics, logs, traces and changes, evaluated against faults you inject yourself. This pack contains
everything Claude Code needs to build it, organized so that Claude reads the right amount of context at
the right time.

## What is in the pack

| File | Role |
|---|---|
| `CLAUDE.md` | Loaded by Claude Code in every session: rules, commands, workflow. Kept short on purpose. |
| `docs/SPEC.md` | What to build and how. Claude reads the sections a milestone references. |
| `docs/EVALS.md` | How quality is measured. The most important document in the pack. |
| `docs/MILESTONES.md` | Build order, acceptance criteria, cut lines for 1, 3 and 6 months. |
| `docs/adr/0000-template.md` | Template for architecture decision records. |
| `.claude/settings.json` | Permissions (secrets and frozen test data blocked) and two hooks. |
| `.claude/hooks/` | `protect_frozen.py` blocks edits to test labels; `format_python.py` runs ruff after edits. |
| `.claude/skills/` | `/milestone`, `/eval-smoke`, `/error-analysis`, `/adr`. |
| `.claude/agents/` | `eval-auditor` and `security-reviewer` read-only review subagents. |
| `.gitignore` | Keeps `.env`, snapshots and eval artifacts out of git from the first commit. |

## Hugging Face tasks used

| Task | Where |
|---|---|
| Text Generation | all agents; the distilled small investigator (M8) |
| Time Series Forecasting | Toto 2.0 zero-shot anomaly detection with conformal thresholds (M6) |
| Feature Extraction, Sentence Similarity | embeddings for runbooks, postmortems, log templates (M5, M6) |
| Text Ranking | cross-encoder reranker in hybrid RAG (M5) |
| Text Classification, Zero-Shot Classification | log template triage: NLI vs fine-tuned ModernBERT vs LLM (M6) |
| Summarization | incident timelines and postmortem drafts (M7) |
| Graph Machine Learning | topology-aware root-cause prior: PageRank, LambdaRank, optional GNN (M6) |
| Tabular Classification | change risk scorer (M6, optional) |
| Automatic Speech Recognition, Image-Text-to-Text | stretch: incident call transcription, dashboard screenshot reading |

## Setup

1. Create an empty GitHub repository named `faultline`, clone it, copy the contents of this pack into the
   root (including the hidden `.claude/` folder and `.gitignore`), and commit.
2. Prerequisites: Docker with 16 GB RAM minimum (32 GB recommended, or a cloud VM for chaos campaigns),
   Python 3.12, uv, Node 20 or later, an Anthropic API key in `.env` (Claude Code is denied read access to
   it), and a Hugging Face account.
3. Start Claude Code in the repository root.
4. Type `/milestone M0`. Claude reads the milestone, writes `docs/plans/M0.md`, and stops for your
   approval. Review it, edit it, approve it.

If you prefer to paste a prompt instead of using the skill:

```text
Read CLAUDE.md, the M0 section of docs/MILESTONES.md, and sections 4, 6.2, 6.3, 12, 13 and 14 of
docs/SPEC.md. Then write docs/plans/M0.md with ordered vertical slices, files per slice, tests per slice,
how each M0 acceptance criterion will be verified, new dependencies with reasons, and risks. Stop and wait
for my approval before creating any code.
```

## Working rhythm

- One milestone per session. Run `/clear` between milestones. Use plan mode for anything non-trivial.
- Ask for tests first on logic-heavy modules: budgets, digests, scorers, statistics, the confidence model.
- After changes to prompts, agents, tools or retrieval: `/eval-smoke`.
- After changes under `evals/` or `chaos/`: "use the eval-auditor subagent to review the last commits".
- After changes to tools, actions, MCP servers or security: "use the security-reviewer subagent".
- If you notice yourself repeating an instruction, turn it into a skill instead of growing CLAUDE.md.
- Never let Claude "fix" a failing eval by editing labels. The hook blocks it; CI double-checks.

## What you should do yourself

This is what makes the project defensible in interviews, because you will be asked why, not what.

- Write or line-edit every runbook.
- Label the 50 reports used to calibrate the LLM judge, the 50 retrieval queries, and the Verifier audit.
- Read failing trajectories yourself during error analysis before accepting any summary.
- Own every ADR: be able to defend each one in two minutes, including what would make you reverse it.
- Make the multi-agent versus single-agent call from the numbers, and publish the result either way.
- Record the demo.

## Interview talking points (fill in your numbers)

- Ground truth by construction: "Every eval incident was injected, then kept only if it passed an
  observability gate. Here is the share that did not, and why that matters for public benchmarks."
- Grounded claims: "Every claim in a report cites a replayable query, and a verifier checks it against the
  raw result. Evidence validity: X% on n claims, judge audited against my own labels."
- Calibrated confidence: "The model never outputs the probability. Evidence grades update log-odds, then a
  calibration map fitted on dev takes ECE from A to B on test."
- Measured complexity: "Multi-agent versus single agent: plus or minus N points of AC@1 for M times the
  cost, so I chose ..."
- Security: "Logs are attacker-controlled input. 0 unsafe actions in n red-team cases, and here is the
  leakage rate I still see."
- Small models where they pay: "The distilled model reaches Y% of frontier accuracy at Z% of the cost; the
  cascade sits on the Pareto frontier."
- External validity: "My own benchmark could flatter me, so I also report ORCA-bench, published July 2026
  on the same demo system, per difficulty tier, including the hallucinated-cause rate."
