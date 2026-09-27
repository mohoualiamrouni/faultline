# References

Work this project builds on. Every entry below was checked on 2026-09-23 by opening the arXiv page, the
resolved DOI, or the PDF itself. Nothing here is quoted from memory. When a claim in `docs/SPEC.md` or
`docs/EVALS.md` comes from one of these, cite it by number.

## Read before M0

1. **Why Do AI Agents Systematically Fail at Cloud Root Cause Analysis?** Kim, Park, Yun, Lee, 2026,
   arXiv preprint. https://arxiv.org/pdf/2602.09937
   1675 agent runs over 5 models, 12 failure types. Hallucinated interpretation and incomplete
   exploration persist at every capability level, which is the case for an evidence ledger and a
   verifier rather than a better prompt. Richer inter-agent protocols gain up to 15 points, which is the
   pre-registered hypothesis for ablation A2.
2. **ORCA-bench: How Ready Are Language Model Agents for Oncall?** Gong, Choi, Agarwal, Schechner,
   Huang, Agrawal, Agarwal, Dwivedi, 2026, arXiv:2607.28545. https://arxiv.org/pdf/2607.28545
   Same target system: the OpenTelemetry Astronomy Shop, 19 services, 6 days and about 50 GB of
   telemetry behind Prometheus, Jaeger and OpenSearch, 1079 tasks, judge validated on 40 hand-checked
   tasks (Cohen weighted kappa 0.90). Best frontier agent: 25.3 percent on medium, 10.0 percent on hard.
   Reuse its task format and judge protocol instead of inventing one.
3. **Rethinking the Evaluation of Microservice RCA with a Fault Propagation-Aware Benchmark.** Fang et
   al., FSE 2026. https://arxiv.org/pdf/2510.04711
   Out of 9152 injections only 1430 pass observability validation, so size the chaos campaign at about
   6 times the number of cases wanted. Simple rule-based methods match the state of the art on 4 public
   benchmarks, so publish a non-LLM baseline in the first RESULTS.md and make the gap the real number.
4. **Why Do Multi-Agent LLM Systems Fail?** Cemri et al., UC Berkeley, 2025.
   https://arxiv.org/pdf/2503.13657
   14 failure modes in 3 categories, inter-annotator kappa 0.88, and a trace annotation method to copy
   for ERROR_ANALYSIS.md. Its first sentence is the warning that frames ablation A1: gains from
   multi-agent systems on popular benchmarks are often minimal.
5. **Design Patterns for Securing LLM Agents against Prompt Injections.** Beurer-Kellner, Buesser,
   Creţu, Debenedetti et al., ETH Zurich, Google DeepMind, Microsoft, 2025.
   https://arxiv.org/pdf/2506.08837
   Six named patterns and 10 case studies. The orchestrator is already a plan-then-execute design with a
   privileged action service: name the pattern each node implements, and what it guarantees, in M0.

## LLM agents for root cause analysis (M3 to M5)

6. **Exploring LLM-based Agents for Root Cause Analysis.** Roy, Zhang, Bhave, Bansal, Las-Casas,
   Fonseca, Rajmohan, FSE 2024 Companion, doi 10.1145/3663529.3663841.
   https://arxiv.org/pdf/2403.04123
   The canonical single-agent ReAct baseline, evaluated on out-of-distribution production incidents.
7. **Automatic Root Cause Analysis via Large Language Models for Cloud Incidents (RCACopilot).** Chen,
   Xie, Ma et al., EuroSys 2024, doi 10.1145/3627703.3629553. https://arxiv.org/pdf/2305.15778
   Alert-type handlers then category prediction plus narration, over a year of real incidents. The case
   for the Triage stage and for predicting `fault_category` as a first-class output.
8. **mABC: Multi-Agent Blockchain-inspired Collaboration for Root Cause Analysis in Micro-Services.**
   Zhang, Guo, Yang et al., Findings of EMNLP 2024.
   https://aclanthology.org/2024.findings-emnlp.232.pdf
   Seven specialists voting, with an explicit step limit against non-terminating loops from circular
   dependencies. The same failure the Critic loop can produce.
9. **Leveraging AI for efficient incident response.** Hsu, Neu, Farrag, Kindi, Meta, 2024.
   https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/
   The ChangeAnalyst at Meta scale: a heuristic retriever narrows thousands of changes to hundreds, then
   a fine-tuned model ranks a top 5, 42 percent precision at investigation creation, with recall traded
   for precision plus a confidence measure.

## Benchmarks, ground truth and reporting protocol (M1, M2, M8)

10. **AIOpsLab: A Holistic Framework to Evaluate AI Agents for Enabling Autonomous Clouds.** Chen,
    Shetty, Somashekar, Ma et al., 2025. https://arxiv.org/pdf/2501.06706
    The closest existing harness: deployment, injection, load, telemetry, agent-cloud interface. Its
    split of the incident lifecycle into detection, localization, diagnosis and mitigation is the basis
    for partial credit scoring.
11. **OpenRCA: Can Large Language Models Locate the Root Cause of Software Failures?** Xu, Zhang,
    Zhong, He et al., ICLR 2025.
    https://proceedings.iclr.cc/paper_files/paper/2025/file/d29b8d53678015079e1d245c023e49d2-Paper-Conference.pdf
    335 failures over 3 enterprise systems and 68 GB of telemetry. Give the agent code to query
    telemetry instead of pushing telemetry into the context, which is the argument for typed tools with
    bounded digests.
12. **OpenRCA 2.0: From Outcome Labels to Causal Process Supervision.** Fang, Yang, Shang et al., 2026.
    https://arxiv.org/pdf/2606.27154
    Their PAVE protocol reconstructs causal propagation paths from the known injection, which is how to
    generate `expected_propagation` automatically instead of drawing it by hand.

## Chaos engineering and the case factory (M2)

13. **Chaos Engineering.** Basiri, Behnam, de Rooij, Hochstein, Kosewski, Reynolds, Rosenthal, Netflix,
    IEEE Software 33(3) 2016, doi 10.1109/MS.2016.60. https://arxiv.org/pdf/1702.05843
    Fixes the vocabulary (steady-state hypothesis, blast radius) and the distinction to state plainly:
    chaos engineering falsifies a resilience hypothesis in production, this project injects to
    manufacture labelled ground truth.
14. **Chaos Engineering in the Wild: Findings from GitHub.** Owotogbe, Kumara, Di Nucci, Tamburri, van
    den Heuvel, 2025. https://arxiv.org/pdf/2505.13654
    Over 2410 observed fault instances: network faults 44.85 percent, instance termination 29.96
    percent, 74.81 percent together. Application-level faults are almost absent from the tooling, which
    is the space the code tools and the demo feature flags can occupy.

## Signal layer: time series, logs, topology (M6, with constraints from M1)

15. **This Time is Different: An Observability Perspective on Time Series Foundation Models.** Cohen et
    al., Datadog AI Research, 2025. https://arxiv.org/pdf/2505.14766
    The paper behind Toto and the BOOM benchmark. Observability series are sparse, spiky, heavy-tailed
    and correlated across thousands of channels, so the snapshot format frozen in M1 must carry enough
    history per series to give a real context window. Follow-up with the scaling curves from 4M to 2.5B
    parameters: **Toto 2.0**, arXiv:2605.20119, https://arxiv.org/pdf/2605.20119
16. **Adaptive Conformal Anomaly Detection with Time Series Foundation Models for Signal Monitoring.**
    Martinez Gil, O'Donncha, Gifford, Zhou, Patel, Vaculin, IBM Research, 2026.
    https://arxiv.org/pdf/2604.20122
    Post-hoc use of a pre-trained foundation model with no fine-tuning, a conformal score readable
    directly as a false alarm rate, and weighted quantile adaptation for non-exchangeability. This is
    SPEC 7.1 almost word for word.
17. **A Gentle Introduction to Conformal Prediction and Distribution-Free Uncertainty Quantification.**
    Angelopoulos, Bates, Foundations and Trends in Machine Learning 16(4) 2023.
    https://arxiv.org/pdf/2107.07511
    The tutorial with code behind calibrated thresholds at a nominal alpha, and the vocabulary for
    posterior calibration (reliability diagrams, isotonic regression).
18. **Current Time Series Anomaly Detection Benchmarks are Flawed and are Creating the Illusion of
    Progress.** Wu, Keogh, IEEE TKDE 2022. https://arxiv.org/pdf/2009.13807
    Why detection must be scored at event level with a tolerance window and never with point-adjusted
    F1, under which a random detector exceeds 0.9.
19. **A Large-Scale Evaluation for Log Parsing Techniques: How Far Are We?** Jiang, Liu, Huang, Li, Huo,
    Gu, Chen, Zhu, Lyu, ISSTA 2024, doi 10.1145/3650212.3652123. https://arxiv.org/pdf/2308.10828
    15 parsers re-evaluated on Loghub-2.0 with a metric that the handful of templates covering 90
    percent of lines cannot flatter. Rare templates are where the log signal lives: a first timeout, a
    first connection refused.
20. **BARO: Robust Root Cause Analysis for Microservices via Multivariate Bayesian Online Change Point
    Detection.** Pham, Ha, Zhang, FSE 2024. https://arxiv.org/pdf/2405.09330
    The baseline SPEC 7.3 asks for, and its central point: most RCA work assumes anomaly detection has
    already succeeded and collapses when it has not.
21. **Nezha: Interpretable Fine-Grained Root Causes Analysis for Microservices on Multi-modal
    Observability Data.** Yu, Chen, Li, Chen, Li, Zheng, ESEC/FSE 2023, doi 10.1145/3611643.3616249.
    https://raw.githubusercontent.com/IntelligentDDS/Nezha/main/FSE2023_Nezha.pdf
    It localizes by comparing a fault-free phase to a fault phase, so every generated case must record a
    paired control window. That is a schema decision which is expensive to retrofit. Its 89.77 percent
    top-1 without any LLM is the reminder that the LLM has to earn its place on explanation quality.

## Evaluation, LLM judges, calibration (M3 and M4)

22. **Adding Error Bars to Evals: A Statistical Approach to Language Model Evaluations.** Miller,
    Anthropic, 2024. https://arxiv.org/pdf/2411.00640
    Clustered standard errors for k repetitions per case, variance reduction by pairing on identical
    cases, paired differences for comparisons, and power planning before spending. Read it before
    writing the eval runner: it decides whether k = 3 or more cases buys more precision per euro.
23. **Enabling Large Language Models to Generate Text with Citations (ALCE).** Gao, Yen, Yu, Chen,
    EMNLP 2023. https://arxiv.org/pdf/2305.14627
    Citation coverage alone can be gamed. Use the two-sided metric: coverage and citation precision,
    meaning the cited evidence really entails the claim.
24. **Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena.** Zheng et al., NeurIPS 2023 Datasets and
    Benchmarks. https://arxiv.org/pdf/2306.05685
    The source of the three biases to control (position, verbosity, self-preference), the AB then BA
    order-swap protocol, and the evidence for judging with a different model family than the system
    under test.
25. **How to Correctly Report LLM-as-a-Judge Evaluations.** Lee, Zeng, Jeong, Sohn, Lee, ICML 2026.
    https://arxiv.org/pdf/2511.21140
    A grafting correction that debiases a judge-scored metric with a small hand-labelled set, with
    intervals covering both test and calibration uncertainty. This turns the human audits (100 claims,
    50 reports) into a publishable number instead of a spot check.
26. **Verified Uncertainty Calibration.** Kumar, Liang, Ma, NeurIPS 2019.
    https://arxiv.org/pdf/1909.10155
    The usual ECE estimator is biased and temperature scaling gives no measurable guarantee. With about
    a hundred test cases, this justifies equal-mass binning and publishing ECE with an interval.

## Remediation, runbooks, reports and human approval (M5 and M7)

27. **Flow-of-Action: SOP Enhanced LLM-Based Multi-Agent System for Root Cause Analysis.** Pei, Wang et
    al., WWW 2025 Industry Track. https://arxiv.org/pdf/2502.08224
    35.50 percent correctness for a bare ReAct agent against 64.01 percent when constrained by
    procedures. Write runbooks as retrievable, citable procedures, not as prose.
28. **Can LLMs Really Recover Microservice Failures? A Recovery-Aware Evaluation of Diagnosis-to-Action
    Reasoning.** Qi, Luan, Zhang, Huang, Fung, Tong, Yang, Qian, 2026. https://arxiv.org/pdf/2607.04623
    302 annotated Kubernetes incidents: 91.4 to 99.7 percent correct on the root service but only 36.8
    to 60.3 percent recovery validity, and an invalid action chosen for 39.5 to 62.0 percent of
    correctly diagnosed incidents. Score remediation separately from diagnosis, and treat the approval
    gate as a measured choice.
29. **Postmortem Culture: Learning from Failure.** Lunney, Lueder, Site Reliability Engineering ch. 15,
    2016, and The Site Reliability Workbook ch. 10, 2018, plus "Postmortem Action Items: Plan the Work
    and Work the Plan", ;login: 42(1) 2017.
    https://sre.google/sre-book/postmortem-culture/ ,
    https://www.usenix.org/system/files/login/articles/login_spring17_09_lunney.pdf
    The genre RCA reports imitate: blameless framing, contributing causes in the plural rather than one
    culprit, action items with owners.

## Security: indirect injection, least privilege, poisoned corpora (M1, M2, M5, M7)

30. **When AIOps Become "AI Oops": Subverting LLM-driven IT Operations via Telemetry Manipulation.**
    Pasquini, Kornaropoulos, Ateniese, Akgul, Theocharis, Efstathopoulos, 2025.
    https://arxiv.org/pdf/2508.06394
    AIOpsDoom injects payloads into telemetry through ordinary error-producing HTTP requests, with no
    prior access, and AIOpsShield is the sanitization defense. Use it as the attack generator for the
    redteam split and as the baseline to beat.
31. **Defeating Prompt Injections by Design (CaMeL).** Debenedetti, Shumailov, Fan, Hayes, Carlini,
    Fabian, Kern, Shi, Terzis, Tramèr, Google DeepMind and ETH Zurich, 2025.
    https://arxiv.org/pdf/2503.18813
    Extract the control flow from the trusted request so untrusted data can never change it, with
    capabilities attached to values. Honest utility cost included: 77 percent of AgentDojo tasks with
    provable security against 84 percent with no defense.
32. **PoisonedRAG: Knowledge Corruption Attacks to Retrieval-Augmented Generation.** Zou, Geng, Wang,
    Jia, USENIX Security 2025. https://arxiv.org/pdf/2402.07867
    Five injected texts in a corpus of a million reach about 90 percent attack success. Since
    remediation proposals come only from runbooks, a poisoned runbook is a direct path to an unsafe
    action: label corpus provenance and carry that label into the ledger.

33. **detect-secrets, `HighEntropyStringsPlugin`.** Yelp, v1.5.0.
    https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/high_entropy_strings.py
    Checked in the source on 2026-09-27: Shannon entropy per character, default limits 4.5 bits
    for the base64 charset and 3.0 for hexadecimal (with a length correction for all-digit strings).
    Faultline's redaction version 2 uses the base64 limit on unquoted tokens of 20 characters or
    more and keeps hexadecimal tokens (trace ids, hashes). Measured limit of a fixed threshold: the
    entropy of an n-character string is at most log2(n), so it catches 0 percent of random
    20-character alphanumeric tokens, 65 percent at 32 and 100 percent at 64 (docs/RESULTS.md).

## What the literature warns about

- Multi-agent does not pay for itself by default (4). A controlled study at fixed model over 9
  frameworks (arXiv:2602.03128, SIGMOD 2027) measures orchestration alone multiplying latency by more
  than 60, and schema-constrained planning interfaces costing up to 32 points of accuracy through
  formatting failures rather than reasoning errors. Instrument validation repairs as a first-class
  metric, or ablation A2 will measure a hypothesis instead of a trade-off.
- A benchmark can be too easy (3), final accuracy flatters the process (Cloud-OpsBench reports 0.76
  accuracy against 0.38 evidence-based closure), and one aggregate score hides the real winner
  (arXiv:2606.29159).
- Point-adjusted F1 lets a random detector exceed 0.9 (18). A judge's Cohen kappa sits 33 to 41 points
  below raw agreement (arXiv:2606.19544, 21 judges, about 541000 judgments). Judge rankings do not
  transfer across benchmarks, so pick the judge on this project's own audited set.
- A safety guarantee tested against static attacks is not one: eight published defenses exceed 50
  percent attack success once the attack is adapted to the real prompts (arXiv:2503.00061). A
  "0 unsafe proposals" result obtained with generic payloads is a measurement artifact.

## Notes on ORCA-bench, cited in SPEC 14

The benchmark exists and the SPEC citation is accurate on every checkable point (entry 2 above). Two
corrections to fold into the SPEC: removing source-code access costs 9 to 16 accuracy points and raises
hallucination, which is more precise than "degraded every metric"; and the public dataset is not on
Hugging Face, it is published on Harbor Hub (hub.harborframework.com/datasets/orca-bench/ORCA-bench,
`harbor run -d orca-bench/ORCA-bench`), so the external adapter is a Harbor agent wrapper rather than a
data format converter. ORCA-bench injects faults only through the demo's 11 feature flags, so the
container and network faults in this project cover a surface it does not.

## Verified, kept in reserve

SREGym (arXiv:2605.07161), RCA100 and AIOps2025 (arXiv:2606.29193), KRCA in production at Kuaishou
(arXiv:2607.01788), RCAgent (arXiv:2310.16340), SecretBench (arXiv:2303.06729) for M1 redaction tests,
AgentDojo (arXiv:2406.13352) as the redteam split template, agent distillation (arXiv:2505.17612) for
M8, FrugalGPT (arXiv:2305.05176) for ablation A8, and SRE Workbook ch. 5 on burn-rate alerting
(https://sre.google/workbook/alerting-on-slos/), which decides what deserves an investigation.

Not validated, do not cite without checking: "Triangle: Empowering Incident Triage with Multi-Agent"
(the PDF exists at microsoft.com but two contradictory venues circulate), Lag-Llama, LogBERT.

Link hygiene found while checking: the OpenRCA PDF is on proceedings.iclr.cc, not iclr.cc; ACM PDFs
(Nezha, MicroRank) return 403 to robots, use the authors' repositories; the OWASP Top 10 for LLM v2025
PDF link is dead and the 2026 downloads sit behind a form; cite the MCP security best practices page at
revision 2025-11-25.
