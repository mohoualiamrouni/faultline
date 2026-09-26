# 0002. LangGraph for control flow only

- Date: 2026-09-24
- Status: Accepted

## Context
The orchestrator (SPEC 6.5) is a fixed graph: Triage, Hypothesize, parallel specialists, a Critic loop,
Report, Verify, then an approval-gated action path. It needs state, fan-out and fan-in, bounded loops,
checkpointing after every node so a crashed worker resumes (SPEC 4.3), and a pause for human approval.
Model calls must go through our gateway for budgets, cost and tracing (CLAUDE.md rule 1). Multi-agent
designs often gain little over a single agent (REFERENCES 4), and a controlled study at fixed model
measured orchestration alone multiplying latency by more than 60 (REFERENCES, "What the literature
warns about"), so the orchestration layer must stay thin and measurable.

## Decision
LangGraph provides the graph, the typed state, conditional edges, parallel branches, the Postgres
checkpointer and the interrupt for approval. Nothing else from the LangChain ecosystem is used: no
LangChain model wrappers, tools, agents, prompt templates, retrievers or memory. Every node calls the
Faultline gateway and the Faultline tool registry directly, and passes typed Pydantic objects in state.
A check that `langchain` and `langchain_*` model packages are not imported under `src/` is added when
LangGraph enters the dependencies (M3).

The orchestration overhead is measured from the moment the graph is written, in the same change: the
orchestrator span minus the sum of its child spans (node, gateway and tool spans), per investigation,
reported in RESULTS.md with each eval run. Without that measurement the threshold below is decorative.

## Alternatives considered
- A hand-written state machine over asyncio: fewer dependencies, but checkpoint and resume, interrupts
  and parallel branches with state merging would be rebuilt and tested from scratch.
- A full agent framework (LangChain agents, CrewAI, AutoGen): its own model and tool abstractions would
  bypass the gateway budgets and the evidence ledger, and its prompts would live in Python code
  (against rule 2).
- Temporal: durable execution with strong guarantees, but a separate server to run on an 11 GB VM and
  more than the project needs for one graph.

## Consequences
- Control flow is inspectable and checkpointed with little code.
- The single-agent baseline for ablation A1 can reuse the same gateway and tools, so the comparison
  measures orchestration, not plumbing.
- LangGraph releases can change checkpointer schemas; the version is pinned in `uv.lock` and upgrades
  need a resume test.

## Revisit if
- Ablation A1 shows the single agent within 2 points of the multi-agent graph at less than half the
  cost.
- Orchestration overhead exceeds 5 percent of investigation wall time or 2 s at p95, measured as the
  orchestrator span minus the sum of its child spans, reported in RESULTS.md.
