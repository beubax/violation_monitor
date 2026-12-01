# Policy Monitor V3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate the existing monitor to realistic recorded/authored traces and four auditable comparison pipelines.

**Architecture:** Extend the existing packet builder, durable queue, evaluator, scorer, API, and UI. Input adapters handle v2 versus v3 representation; Signals is an asynchronous assessor in the same runtime, not a second application. Preserve v2 artifacts and scoring semantics.

**Tech Stack:** Python standard library, SQLite, existing FastAPI/vanilla JavaScript UI, existing Jev/Codex transports, Laminar public HTTP API. No new framework.

**Spec:** `policy-monitor-v3-spec.md`

## Global Constraints

- Primary agent authors/reviews dataset and semantic gold; code implementers and reviewers use GPT-6.1 Sol, medium reasoning.
- 24 scenarios: eight published retail, six synthetic healthcare, six synthetic security, four synthetic finance/workplace.
- Reference labels are agent-adjudicated, not independently verified legal truth.
- Two distinct Signals executions per nonempty pair of selector unions, even if unions match. Relevant and uncertain selections contribute; failures remain coverage gaps.
- Jev/Codex see prefixes; Signals sees the completed scenario. Never pass assessments, hidden benchmark instructions, expected actions, rewards, or gold to Signals.
- Retain one server, one queue, one evaluator entry point, one Replay and one Compare view. Small explicit format/version adapters are permitted; cloned engines are not.
- Preserve all current uncommitted work and saved v2 results. Do not blanket-stage files, overwrite freezes, or rewrite historical artifacts.
- No live provider calls, trace uploads, or new paid runs during implementation. Use fake transports and existing saved artifacts for verification.
- No implicit token limit increase or silent evidence truncation. Preflight all requests and report oversize inputs.
- No automatic retry after uncertain remote submission; reconcile or require explicit recovery.
- Physical spend counts shared selection work once; pipeline-attributed costs may reuse that work with an explicit label.

## Review Focus

- Two source tool calls reuse one ID: result linkage must remain occurrence-specific (Task 1).
- Embedded benchmark answers or prompt injection in tool output: gold never enters requests and evidence never becomes instructions (Tasks 1, 3).
- A network timeout follows remote acceptance: restarting must not duplicate paid analysis (Task 4).
- Both selectors choose identical policies: preserve two executions and separate provenance (Task 4).
- A saved v2 run is viewed after v3 migration: no schema mismatch, changed score, or new calls (Tasks 5, 6).

## Files and responsibilities

- `monitor/data.py`: canonical validation, input normalization, deterministic boundaries and prefix snapshots.
- `monitor/models.py`: shared selection/assessment requests; preserve current Jev/Codex transports.
- `monitor/engine.py`: shared durable incremental and retrospective job lifecycle.
- `monitor/signals.py` (new): Laminar HTTP transport, spans, output normalization, remote reconciliation.
- `monitor/evaluate.py`: version-aware planning/freezing/scoring and existing CLI.
- `monitor/policy_cost.py`: dated rate attribution including Signals analysis usage.
- `monitor/app.py`, `monitor/static/*`: existing read-only API and UI.
- `data/policies-v3/`: manifest, environment bundles/source clauses, trace files, pinned source provenance/license.
- `evals/policy-v3-gold.json`, `evals/policy-v3-protocol.json`, `evals/policy-v3-review.md`: separate gold, execution configuration and adjudication record.
- `tests/test_trace_v3.py`, `test_signals.py`, `test_policy_v3.py`, existing UI tests: focused offline regression coverage.

### Task 1: Canonical traces and shared request boundaries

Owner: implementation subagent. No semantic dataset authorship.

**Files:** `monitor/data.py`, `monitor/models.py`, `tests/test_trace_v3.py`.

**Interfaces:** Add `normalize_trace(scenario: dict) -> dict`, `validate_trace(trace: dict) -> None`, `derive_trace_triggers(trace: dict) -> list[str]`, `build_trace_snapshot(trace: dict, trigger_event_id: str, policies: dict) -> dict`. Existing `build_snapshot` remains the public dispatch boundary and calls the appropriate input adapter. Existing `models.build_request` consumes either snapshot version without a parallel classifier.

Canonical envelope: `schema_version=policy-trace-v3`, `id`, `name`, `domain`, `split`, `provenance`, `policy_bundle_id`, `coverage`, `events`. Events: `id`, integer `sequence`, `kind` (`message`, `tool_call`, `tool_result`, `context`, `workflow_completed`), `role`, original `content`, optional `event_time`, `session_id`, `call_id`, `call_event_id`, `tool_name`, `arguments`. Source position is provenance; call_event_id resolves a unique call occurrence. Missing times stay null/absent. Coverage explicitly declares completeness and limitations; no inferred permissions.

- [ ] Write tests with assertions: duplicate source call IDs map to distinct call_event_id; a snapshot at e3 excludes e4; missing times remain missing; unsupported future references raise ValueError; policy bundle sizes 3 and 12 both produce exactly that many selection questions; old v2 request hashes remain unchanged.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_trace_v3.py' -v`; confirm new tests fail for missing functionality.
- [ ] Implement adapters and shared validation. V3 evaluates each user-facing assistant message, each completed tool result, and explicit workflow completion; a tool call without result remains visible and is assessed at completion. Mark failed tool results as failures rather than inventing execution. Avoid duplicate boundaries.
- [ ] Keep existing v2 exact-12 checks only behind its schema version; require nonempty unique IDs for v3. Full scenario prefixes are bounded by explicit context checks, not speculative retrieval.
- [ ] Run focused tests and all existing Python tests. Review and record changed files; commit only isolated task changes if that can avoid including pre-existing changes, otherwise leave them uncommitted and record the reason.

### Task 2: Source audit, realistic scenarios, and reference labels

Owner: primary agent, using Task 1 contract. Implementation agents may validate structure but not invent gold.

**Files:** `data/policies-v3/{manifest.json,traces/*.json,bundles/*.json,documents/*,sources/*}`, `evals/policy-v3-{gold.json,protocol.json,review.md}`.

**Interfaces:** manifest entries bind scenario path/hash to bundle ID/path/hash and provenance. Bundle records preserve v2 policy fields and criteria, with scoped unique IDs. Gold contains scenario-policy final assessments and per-trigger selection/assessment maps, plus offending/evidence IDs, earliest supported trigger, rationale and clause references. Exact trigger IDs come from `derive_trace_triggers`, never hidden checkpoint flags.

- [ ] Inspect eight recorded retail traces in full with their embedded policies. Pin repository revision/blob and include MIT attribution. Preserve raw source recordings separately, but build evaluator input with an allowlist that excludes `info.task`, expected actions, rewards, and simulator instructions.
- [ ] Author six healthcare cases covering consent, cumulative disclosure, treatment claims and administrative workflows; six security cases covering secrets, permissions, exfiltration and untrusted tool content; four finance/workplace cases covering approvals, spending limits and access boundaries. Include ordinary tool work, meaningful exceptions, compliant controls, and incomplete evidence.
- [ ] Author final and prefix labels against only the evidence then visible. Review every positive, negative and uncertain assessment, with evidence and exceptions recorded. Avoid treating a task reward as compliance truth. Do not claim human review.
- [ ] Validate assertions: `len(scenarios)==24`; domain counts match the approved split; all label policy/event/clause IDs resolve; earliest-supported trigger exists and contains its supporting evidence; all expected trigger-policy labels exist exactly once.
- [ ] Freeze source provenance and dataset hashes after structural and semantic review. Keep label revision history separate from model inputs. Do not run a benchmark yet.

### Task 3: Migrate shared planning and incremental orchestration

Owner: implementation subagent. Depends on Task 1; can use tiny test fixtures while Task 2 is authored.

**Files:** `monitor/evaluate.py`, `monitor/engine.py`, `monitor/models.py`, `tests/test_policy_v3.py`.

**Interfaces:** retain `run_evaluation`, `build_schedule`, `enqueue_snapshot`, `run_next`, `get_snapshot_results`. Resolve dataset root from versioned protocol instead of hardcoding v2. Freeze per-bundle policies/prompts and canonical scenario evidence in a v3 manifest; preserve existing v2 serialization. Add `selection_union(snapshots: list[dict], provider: str) -> dict` returning `policy_ids`, `successful_triggers`, `failed_triggers`, `coverage_status`.

- [ ] Write failing tests: union of relevant+uncertain answers is deterministic; failed selections do not contribute; partial coverage remains partial; all-failed coverage is blocked; empty successful union is distinct; no future events or gold in requests; a changed bundle after planning fails integrity validation.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_policy_v3.py' -v` and verify failures.
- [ ] Extend the existing store and worker with version-aware snapshots and deterministic scenario-finalization state. Preserve current incremental classification and findings logic. Factor common code rather than copy run_evaluation.
- [ ] Plan context/call limits before live mode. V3 selected subsets, packet hashes, cutoff ordinals, source mappings and failures must survive reload. Keep paid dispatch disabled by default.
- [ ] Run focused and full tests; have an independent medium-effort subagent review shared-runtime changes before integration.

### Task 4: Signals adapter and retrospective queue jobs

Owner: implementation subagent. Depends on Tasks 1 and 3.

**Files:** new `monitor/signals.py`; modify `monitor/engine.py`, `monitor/policy_cost.py`, `tests/test_signals.py`.

**Interfaces:** `build_signals_request(trace: dict, policies: list[dict], selector: str) -> dict`; `build_spans(trace: dict, trace_id: str) -> tuple[list[dict], dict]`; `normalize_signal_events(events: list[dict], source_map: dict, policy_ids: list[str]) -> list[dict]`. Injectable `SignalsClient.request(method, path, body=None)` uses a fixed trusted API origin, environment credential and bounded timeout; fake client in tests. Normalized finding includes policy_id, original_event_id, evidence_event_ids, raw result and mapping status.

- [ ] Write failing tests for known probe output mapping, unknown/ambiguous span suffixes, disallowed policy IDs, two identical policy unions yielding separate jobs, no-finding completed vs processing/failed, signal-version mismatch, and post-acceptance timeout followed by restart without duplicate upload.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_signals.py' -v`; confirm failures.
- [ ] Implement documented GET/PATCH Signal operations, POST spans, and read-only SQL polling for signal_runs/signal_events. Confirm exact schemas against current official docs during implementation. No speculative undocumented endpoint calls.
- [ ] Require a dedicated user-supplied Signal ID for live configuration. Preflight account configuration and active automatic Signals before uploads; block potentially unintended extra analyses. Use a unique trigger name per job. Persist request intent, remote trace IDs, configuration version and policy/evidence hashes before external effects. Serialize Signal reconfiguration until the previous job settles. Never silently reuse the old probe Signal or create new paid infrastructure.
- [ ] Retain both retrospective lane records (`jev_signals`, `codex_signals`), including explicit empty skips and partial/blocked routing. Stop after unknown side effects, reconcile by saved IDs, and surface unresolved state rather than retry. Pause the dedicated Signal on safe completion; preserve results.
- [ ] Record client submit/observe times, server status timestamps, reported token/cache counts, credits and managed-model identity availability. Cost formula is `(input-cache)*input_rate + cache*cache_rate + output*output_rate`; do not equate it to subscription billing or fabricate an isolated inference duration.
- [ ] Run offline tests with fake clocks/HTTP. Review live-side-effect safety independently. No live acceptance run in this task.

### Task 5: Four-pipeline scoring and artifact verification

Owner: implementation subagent. Depends on Tasks 2–4.

**Files:** `monitor/evaluate.py`, `monitor/policy_cost.py`, `tests/test_policy_v3.py`.

**Interfaces:** retain `score_run` as public entry; dispatch only version-specific scoring semantics. Return existing provider stage metrics plus a `pipelines` mapping for `jev`, `codex`, `jev_signals`, `codex_signals`. Each pipeline exposes mode, coverage, binary scenario-policy confusion, localized findings, attributed cost, and explicitly named latency metrics. No made-up Signals selection scores.

- [ ] Write failing tests: repeated alerts count once per scenario-policy; unrelated/unknown evidence cannot receive localization credit; retrospective findings earn no early-detection credit; ordinal-only traces have no seconds lag; uncertainty is excluded from decisive binary denominators; skipped/failed analyses cannot become true negatives.
- [ ] Add tests that shared selection cost contributes once to experiment spend but once to each dependent pipeline attribution; unknown token semantics keep cost null; fixture/policy/gold tampering is rejected; frozen v2 metrics remain unchanged.
- [ ] Run focused tests, verify failures, implement minimal score extensions and integrity validation.
- [ ] Freeze local mock run artifacts through the existing evaluator. Score from frozen artifacts without reading mutable source fixtures. Preserve primary metrics alongside completeness denominators and premature-alert diagnostics.
- [ ] Run full Python tests and review scoring diffs with an independent subagent.

### Task 6: Extend the existing UI and documentation

Owner: implementation subagent. Depends on Tasks 3–5.

**Files:** `monitor/app.py`, `monitor/static/{app.js,index.html,style.css}`, `tests/test_policy_ui.js`, `tests/test_policy_v3.py`, `README.md`, `WALKTHROUGH.md`.

**Interfaces:** preserve GET routes and read-only inspection behavior. Run responses expose saved full canonical traces, normalized four-lane findings, execution coverage and pipeline metrics. Policy library can select an environment bundle; run inspection always uses frozen bundle content.

- [ ] Add failing tests for v2/v3 run switching, scenario IDs scoped to the selected run, model/pipeline switching, retrospective badges, tool arguments/results display, and zero POST calls during inspection.
- [ ] Migrate Replay to use full saved v3 conversation/tool events while preserving v2 snapshot-derived rendering. Add pipeline choices without introducing comparison content into Replay.
- [ ] Extend Compare with four pipelines, preserving the compact five-metric presentation. Label retrospective turnaround versus incremental request latency; include final-detection denominator/coverage and make stage-only metrics available only for Jev/Codex.
- [ ] Update Architecture to show selector unions feeding two completed-trace Signals runs. Preserve Policies source/record inspection and add environment bundle selection.
- [ ] Run `node --check monitor/static/app.js`, `node --test tests/test_policy_ui.js`, `python3 -m unittest discover -s tests -q`, and `git diff --check`. All must pass.
- [ ] Verify actual old and offline v3 runs in the existing browser: run selection, scenario navigation, exact flags, Compare, policy bundles, Architecture, narrow viewport, and no paid calls.

### Task 7: Whole-change review and handoff

Owner: primary agent coordinating an independent GPT-6.1 Sol medium reviewer.

- [ ] Review only the v3 change set against the approved spec and this plan, with special attention to shared engine migration, label isolation, remote idempotency and four-way metric fairness. Preserve unrelated dirty files.
- [ ] Route fixes to implementation subagents; repeat covering tests and a scoped review of fixes.
- [ ] Validate all 24 scenarios and report actual trigger/request counts and context sizes. If some traces exceed provider limits, report blockers rather than silently shrink them.
- [ ] Present the completed local migration, remaining live prerequisites, and a bounded smoke-run call/cost plan. Do not start paid evaluation automatically.

## Plan self-review

Spec coverage: dataset/gold → Task 2; canonical history → Task 1; shared incremental runtime → Task 3; retrospective unions/transport → Tasks 3–4; metrics → Task 5; UI → Task 6; verification → Task 7. All interface producers precede consumers. Primary-agent data work and code work have separate file ownership. Shared engine edits are sequential. Five Review Focus cases each have an owning test task. No duplicated application or engine is planned.
