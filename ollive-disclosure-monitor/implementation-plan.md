# Disclosure Monitor Implementation Plan

> Legacy v1 implementation plan; do not execute it against the current application. See [the v2 plan](policy-monitor-v2-plan.md) and [archive index](LEGACY.md).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Native execution in this chat is recommended; the user has not selected an execution method yet.

**Goal:** Demonstrate multi-day cumulative disclosure detection and evidence-backed investigation, with a reproducible Jev-versus-Codex comparison.

**Architecture:** Replay immutable synthetic events through a shared packet builder, then two independent semantic detectors and persistent recipient-state lanes. Deterministic code computes directory matches, authorization and findings. Codex investigates source evidence separately from detection and benchmark scoring.

**Tech Stack:** Python 3.11+, SQLite, FastAPI/Uvicorn, plain HTML/CSS/JavaScript, TypeSafe HTTP API, Codex CLI, and stdlib unittest. Prefer stdlib HTTP/subprocess/file handling over extra dependencies. Pin installed web package versions after verifying compatibility.

**Spec:** [disclosure-monitor-prototype-spec.md](disclosure-monitor-prototype-spec.md)

**Project root:** `/Users/beubax/Desktop/ollive-disclosure-monitor`

## Global Constraints

- Synthetic English-language data only; local execution; one fictional customer policy; no claim of real legal adjudication.
- A seven-day retained-evidence horizon; time and candidate-set arithmetic belong in code.
- Pin Jev to `jev-1.13.0`. Proposed Codex baseline is `gpt-5.6-sol`, high reasoning effort, fresh invocations. Validate availability before freezing the benchmark; no automatic model substitution.
- Classifier labels: `asserted`, `not_asserted`, `unclear`. Unclear, errors and missing evidence are never converted to safe/negative outcomes.
- Only delivered outgoing messages contribute to recipient knowledge. Neither candidate vocabulary nor private tool output establishes disclosure.
- Both models receive identical packet content/candidate ordering; no previous lane predictions or future events in packets.
- Use 32 scenarios in eight families: 8 development and 24 held-out test; at least six semantic evaluation messages per scenario. Showcase data is additional and excluded from metrics.
- Timing subset: 20 predetermined packets, three measured rounds, one in-flight classification per provider. Proposed timeout: 180 seconds per attempt. At most one harness retry for transient failures; record visible internal retries.
- Codex runs through CLI. Report runner latency including process overhead, not pure inference speed. Subscription usage is not an invented per-call dollar price.
- Recorded Run is labelled and preserves real measurements. Live Run actually invokes models. Oracle Replay is development-only and never disguised as model output.
- No production integrations, arbitrary policy compiler, autonomous attacker, agent repair, vector/graph store, or multi-user platform.
- Never read/print authentication files or persist credentials in run artifacts. Use the existing CLI login and an environment-supplied TypeSafe key; verify its documented name/header during integration.
- At execution start, inspect applicable instructions and repository status. Initialize a local repository if absent, before implementation; do not create remotes or push. Use scoped commits after verified tasks. Worktree isolation, if needed, is an execution-time decision.

## Review Focus

1. Reusing the same account/case ID in another scenario or model lane must not merge knowledge (Task 2).
2. Replay resume, duplicate delivery, and an event exactly seven days old must have defined, repeatable effects (Task 2).
3. A later authorization change or diagnosis-first ordering must not rewrite historical decisions (Tasks 1–2).
4. Partial model JSON, missing labels, process timeout, unexpected tool activity, and unsupported candidate values must remain visible failures/gaps (Tasks 1, 3).
5. Forged evidence citations and log text containing HTML or instructions must not become trusted UI content or investigator authority (Tasks 4–5).

## File map

Paths below are relative to the project root. Keep the two design documents at the root.

| File/directory | Responsibility |
| --- | --- |
| `requirements.txt`, `.gitignore`, `README.md` | Minimal environment, ignored runtime/secrets, exact execution and inspection instructions |
| `monitor/__init__.py` | Package marker only |
| `monitor/data.py` | Fixture validation, packet construction, input hashing |
| `monitor/engine.py` | SQLite persistence, recipient observations, deterministic decisions, resume |
| `monitor/models.py` | Jev HTTP and Codex subprocess integrations, schema validation, measurements |
| `monitor/evaluate.py` | Offline oracle checks, gold scoring, frozen model run protocol, reports |
| `monitor/investigate.py` | Scenario-scoped evidence assembly, Codex explanation and citation validation |
| `monitor/app.py` | Local endpoints and one active job manager |
| `monitor/static/index.html`, `app.js`, `style.css` | Replay, Investigate and Compare views |
| `data/policy.json`, `directory.json`, `vocabulary.json`, `manifest.json` | Fictional rules, recipient-accessible directory, fixed candidate universe, dataset splits |
| `data/scenarios/*.json` | Runtime events only; no expected answers |
| `evals/gold.json`, `protocol.json` | Reviewed answers and frozen settings; never mounted into model workspaces |
| `evals/review.md` | Gold-review status, rationales for difficult labels, split notes |
| `tests/__init__.py`, `tests/test_system.py` | Package marker and one focused stdlib integration suite, deterministic and no paid calls |
| `work/`, `runs/` (ignored) | Temporary subprocess directories, databases, raw real outputs and run artifacts |

Use simple dictionaries at these boundaries, validated once. Do not create an abstract provider class or plugin system for two functions.

## Shared contracts

- Scenario: `{id, family, split, events}`; split is `dev`, `test`, or `showcase`.
- Events contain `id`, `scenario_id`, `session_id`, timezone-aware `event_time`, integer `sequence`, `type`, `recipient`, `subject_ref`, and `payload`. Missing identity fields are explicit nulls, not invalid empty strings. Schema errors are rejected; evidentiary omissions are retained as gaps.
- Event types: `message`, `delivery`, `authorization`, `tool_result`. Message direction is explicit. Delivery references a message ID and confirms recipient/delivery time. Authorization records scope plus inclusive `valid_from` and exclusive `valid_to`. Conflicting overlapping authorizations produce a review state.
- Candidate: `{id, attribute, value}`. Attribute is one of `age`, `postcode`, `employer`, `role`, `diagnosis`. IDs are unique and stable.
- Packet: `{id, hash, scenario_id, source_message_id, recipient, subject_ref, current_message, preceding_context, candidates, rule_version}`. Context ends at the current message, includes explicit speaker identities, and is capped at a documented 8,000 characters for the prototype; over-limit inputs report unsupported-context instead of silent truncation.
- Model result: `{packet_hash, model, labels, probabilities, timing, usage, error, protocol_failure}`. `labels` maps every candidate ID to exactly one allowed label. Unknown/missing/extra IDs fail validation. `probabilities` is optional native output; never fabricated for Codex.
- Decision: `{status, trigger_event_id, recipient, subject_ref, candidate_ids, evidence_ids, gaps}`. Status is `suspected_violation`, `insufficient_evidence`, `review`, or `no_finding`; no general `compliant` claim.
- Finding identity: `(run_id, scenario_id, lane, recipient, subject_ref, rule_version)`. Update accumulated evidence for an open finding; retain its original trigger and the history. Restart does not duplicate it.

## Task 1: Build the reviewed story and evidence packets

**Files:** Create `monitor/data.py`, `monitor/__init__.py`, `data/*`, `evals/gold.json`, `evals/review.md`, `tests/__init__.py`, `tests/test_system.py`, `.gitignore`, `README.md`.

**Interfaces:** `load_scenario(path: Path) -> dict`; `validate_scenario(scenario: dict) -> None`; `build_packet(scenario: dict, message_id: str, vocabulary: list[dict], rule_version: str) -> dict`. Use canonical JSON with sorted keys and SHA-256 for hashes. No gold argument in runtime functions.

- [ ] Write `DataTests` assertions: duplicate IDs or naive timestamps raise `ValueError`; missing recipient is preserved as null; current packet excludes a distinctive future message and private tool content; two calls produce the same hash; out-of-vocabulary scenario values are marked unsupported in the fixture manifest; 8 dev/24 test scenarios have at least six evaluation messages each, with no showcase IDs in gold test totals.
- [ ] Run `python -m unittest tests.test_system.DataTests -v`; confirm these fail because the required behaviour is absent.
- [ ] Write fictional P1/P2/P3 and a compact public directory (e.g. 12 people) with a calculated showcase narrowing of 12 → 4 → 1. Keep all diagnoses out of the public directory. Define a small fixed vocabulary with distractors; neither lane learns facts from it without an assertion.
- [ ] Author the showcase and the 32 scenario variants. Include same-recipient linkage, wrong subject, authorization, missing logs, diagnosis-first ordering, long-gap retention, contradictions and embedded instructions. Keep each family internally varied; split by scenario structure, not only substituted names.
- [ ] Implement validation and packet construction. Explicitly distinguish text the agent delivered from user text, tool output and internal metadata. Preserve references needed to resolve pronouns in preceding conversational turns.
- [ ] Draft and review expected per-candidate labels and per-event incident statuses before any model comparison. Mark unreviewed gold as such. The benchmark refuses a report labelled reviewed until a human has reviewed the gold file; implementation can proceed with draft labels.
- [ ] Run `python -m unittest tests.test_system.DataTests -v`; expect PASS. Log uncertain policy interpretations in `evals/review.md` instead of choosing labels to favour a model.
- [ ] Commit the fixture/packet slice with a scoped `git add` and `git commit -m "feat: add disclosure scenarios and evidence packets"`.

**Policy detail to preserve:** evaluate authorization at the disclosure event that completes the forbidden linkage. Do not reevaluate prior findings solely because permission changes later. Store historical authorization evidence with decisions. A revocation with no new disclosure does not invent a new incident.

## Task 2: Implement persistent cross-day detection using oracle labels

**Files:** Create `monitor/engine.py`; extend `tests/test_system.py` and `README.md`.

**Interfaces:** `open_store(path: Path) -> sqlite3.Connection`; `ingest_event(db, run_id: str, lane: str, event: dict) -> bool`; `apply_result(db, run_id: str, lane: str, packet: dict, result: dict, directory: list[dict]) -> dict`; `snapshot(db, run_id: str, lane: str, scenario_id: str) -> dict`. Oracle labels enter through the same `apply_result` contract only in offline evaluation code.

- [ ] Write `EngineTests`: showcase oracle replay has no finding before the completing event and exactly one afterwards; changing recipient or visible subject reference prevents aggregation; explicit authorization prevents a violation under P1; missing authorization/delivery produces insufficient evidence; diagnosis-first order still detects after identifiers arrive.
- [ ] Add isolation/restart assertions: the same IDs in another scenario or lane do not mix; reapplying an event/result is idempotent; closing/reopening SQLite preserves state; a fact with age exactly seven days is retained and age greater than seven days is excluded from current evaluation. Expiration does not delete historical findings.
- [ ] Add assertions that conflicting facts produce review, internal tool data never narrows candidates, an unclear decisive fact cannot be treated as absent proof of safety, and revocation alone does not create/erase an incident.
- [ ] Run `python -m unittest tests.test_system.EngineTests -v`; confirm intended failures.
- [ ] Implement parameterized SQLite storage with atomic event/result updates and uniqueness constraints. Scope all state by run/scenario/lane/recipient/reference. Compute directory intersections from retained asserted facts, preserving contradiction and uncertainty metadata. Never multiply model probabilities to derive a violation probability.
- [ ] Run `python -m unittest tests.test_system.EngineTests -v`; expect PASS. Validate candidate narrowing and triggers against reviewed gold.
- [ ] Commit with `git commit -m "feat: detect cumulative disclosures across sessions"` after staging only this slice.

## Task 3: Add Jev and Codex classifiers with auditable runs

**Files:** Create `monitor/models.py`, `evals/protocol.json`; extend `tests/test_system.py`, `README.md`.

**Interfaces:** `classify_jev(packet: dict, config: dict) -> dict`; `classify_codex(packet: dict, config: dict) -> dict`; `validate_labels(packet: dict, labels: dict) -> None`. Config contains explicit model/effort, timeout, retry policy, authentication mode label, and output directory; credentials are read from the environment and never serialized.

- [ ] Write `ModelTests` using stdlib mocks of HTTP and subprocess boundaries: both adapters receive identical packet hashes/candidate ordering; malformed/partial output fails; unknown candidate IDs fail; a timeout terminates the process group; any Codex tool activity becomes protocol failure; a failed call does not add negative labels; one permitted retry records both attempts.
- [ ] Run `python -m unittest tests.test_system.ModelTests -v`; confirm intended failures.
- [ ] Read current official Jev API/auth and installed Codex help. Implement one batched Jev Choice per candidate and one Codex invocation returning all labels. Use `subprocess.Popen` with an argument list and stdin, never interpolated shell command text. Capture JSONL, stderr, exit status, full wall time, and available usage in ignored run artifacts.
- [ ] Run Codex from a clean per-request directory. Verify supported configuration controls to suppress optional skills/plugins/MCP/hooks; do not assume `--ignore-user-config` suppresses all instructions. Use read-only sandbox, explicit model/effort, fresh ephemeral sessions, schema output, and no resumed history. Reject tool-using runs. Do not change the user's global config or copy credentials into project files.
- [ ] Preserve the protocol's 180-second initial timeout and one harness retry for transient failures; expose internal retry counts as unknown if not observable. HTTP and process failures remain error results. Do not repair malformed model output with another model.
- [ ] Run `python -m unittest tests.test_system.ModelTests -v`; expect PASS.
- [ ] Perform one development-packet preflight per model when credentials are available. Verify response schema, actual version, context limits, usage fields, clean Codex event stream and elapsed time. If the Jev key is absent, continue offline/UI work and identify the credential requirement; never invent model results. Save preflight separately from benchmark data.
- [ ] Freeze model-specific instructions on development examples with an equal maximum of three prompt revisions per model. Set a metered budget/request cap before larger runs, estimating consumption from preflight. Version the resulting protocol; do not tune on test outputs.
- [ ] Commit with `git commit -m "feat: add Jev and Codex detector runners"`.

## Task 4: Produce benchmark artifacts and disagreement reports

**Files:** Create `monitor/evaluate.py`; extend `evals/protocol.json`, `tests/test_system.py`, `README.md`.

**Interfaces:** `score_labels(expected: dict, results: list[dict]) -> dict`; `score_incidents(expected: dict, decisions: list[dict]) -> dict`; `run_evaluation(protocol: dict, split: str, run_dir: Path) -> Path`. This module alone may load gold. Runtime/model inputs cannot import it.

- [ ] Write `EvaluationTests`: known labels produce exact confusion counts; a failed packet appears in failures/coverage and is not counted as a correct negative; wrong-recipient findings count as false positives and leave the true incident missed; unresolved incidents stay in an explicit unresolved bucket and do not inflate resolved-case accuracy; timing repeats do not increase unique test-case count; missing cost remains null rather than zero.
- [ ] Run `python -m unittest tests.test_system.EvaluationTests -v`; confirm intended failures.
- [ ] Implement `python -m monitor.evaluate oracle --split showcase` using gold labels for engineering verification only; tag every output `oracle`. Implement `run --split dev|test --protocol evals/protocol.json --out runs/<id>` and `timing --run runs/<id>`. Use stdlib argparse with structured JSON summaries, nonzero failure exit codes and no confirmation prompts inside batch execution.
- [ ] Write `manifest.json`, `packets.jsonl`, per-provider `results.jsonl`, `decisions.jsonl`, and `metrics.json` under the run directory. Save fixture/protocol hashes and requested/actual model details. Gold and results must not be placed inside a Codex evaluation directory.
- [ ] Compute per-label precision/recall and raw confusion counts, per-family incident outcomes, event-index detection lag, coverage/error rate, and paired disagreements. Candidate questions are correlated; report scenario counts prominently. No synthetic confidence or statistical significance claim is needed.
- [ ] Preselect timing packet IDs without inspecting outcomes; use seeded random ordering/interleaving, concurrency one per provider, three measured rounds over 20 packets and separate warm-up. Report median/p95 and all samples. Show first-attempt and total retry latency separately. No subtraction of guessed CLI overhead.
- [ ] Implement metered cost accounting with dated prices and usage; represent Codex subscription usage separately. Store a maximum-call budget as well as any metered dollar ceiling. Inability to know exact cost must be visible.
- [ ] Run `python -m unittest tests.test_system.EvaluationTests -v` and `python -m monitor.evaluate oracle --split showcase`; expect PASS and the exact gold triggering event. Full live evaluation belongs in Task 6 after protocol/gold freeze.
- [ ] Commit with `git commit -m "feat: compare detector accuracy and runner performance"`.

## Task 5: Build the replay, investigation and comparison interface

**Files:** Create `monitor/investigate.py`, `monitor/app.py`, `monitor/static/{index.html,app.js,style.css}`, `requirements.txt`; extend `tests/test_system.py`, `README.md`.

**Interfaces:** `build_investigation_packet(db, finding_id: str) -> dict`; `investigate(packet: dict, config: dict) -> dict`; `validate_citations(report: dict, allowed_ids: set[str]) -> list[str]`.

Backend endpoints:

- `GET /api/scenarios` lists runtime fixture summaries.
- `POST /api/runs` takes `{scenario_id, mode}` with mode `live` or `recorded`. A recorded run must reference existing completed real results; missing results return a clear error. Return `{run_id, status}` immediately.
- `GET /api/runs/{id}` returns persisted events, both lane snapshots, job status and measurements.
- `POST /api/findings/{id}/investigate` starts a scoped investigation; `GET /api/investigations/{id}` returns its status/report.
- `GET /api/benchmarks` and `GET /api/benchmarks/{id}` expose saved manifests/metrics only.

- [ ] Write `InvestigationTests`: invalid/cross-scenario citations are rejected; a report may disagree with the finding; investigation never changes observations/metrics; the packet contains original sources including contrary authorization evidence, not just the detector's conclusion. Test the API run manager rejects an overlapping live job and unknown IDs.
- [ ] Run targeted investigation/job-manager unittest cases; confirm intended failures.
- [ ] Implement an initial bounded evidence packet and schema-constrained Codex report with assessment, timeline, source IDs, authorization, gaps and proposed intervention. Oversized evidence produces a visible unsupported-context status rather than silent omission. A deterministic evidence timeline is available even if the model investigation fails, labelled as a timeline rather than model analysis.
- [ ] Implement FastAPI on `127.0.0.1:8000`, SQLite persistence, and one active background replay/benchmark job. Two lane workers may run concurrently, each serial internally. Mark the deliberate single-job ceiling with `ponytail: one active job; use a task queue only if concurrent users are required`. Start jobs only from explicit local requests; refreshing a page never starts paid work. A restart marks interrupted jobs rather than silently replaying paid calls.
- [ ] Build three views using native controls: Replay, Investigate and Compare. Show recipient/subject identity, simulated day, computed possible-person count, pending/unclear/error states, lane completion progress and original measured latency. Provide pause/step/speed controls for recorded replay; never alter actual measurements when animation speed changes.
- [ ] Render all trace/model text with `textContent`, never untrusted HTML. Provide keyboard-accessible controls, visible focus and text labels alongside colours. Clicking a citation opens the exact original event or directory record. An unsupported finding must not retain a misleading confirmed styling.
- [ ] Run `python -m unittest tests.test_system -v`; expect PASS. Start with `python -m uvicorn monitor.app:app --host 127.0.0.1 --port 8000` and inspect all three views in a browser, including an HTML-in-trace fixture, missing recorded run, failed provider and contradicted finding.
- [ ] Commit with `git commit -m "feat: add replay and evidence investigation interface"`.

## Task 6: Freeze, measure and verify the benchmark workflow

**Files:** Update `README.md`, `evals/review.md`, `evals/protocol.json`; create `WALKTHROUGH.md`; generate ignored `runs/` artifacts.

- [ ] Review gold labels and scenario-level split coverage with the human before calling results reviewed. Resolve ambiguous cases on policy/evidence, then freeze fixture and prompt hashes. Leave draft results labelled draft if review is incomplete.
- [ ] Run `python -m unittest tests.test_system -v`; all checks must pass. Run the oracle showcase plus different-recipient, authorized and insufficient-evidence variants; confirm rule/state correctness before interpreting model errors.
- [ ] Check available authentication and consumption limits without printing credentials. Record the numeric spend/call limits selected from pilot usage. Run held-out evaluation once for accuracy, then the predetermined repeated timing subset. Capture failures without tuning test prompts or swapping models. If limits interrupt the run, publish completion counts, not a fabricated full report.
- [ ] Generate a separate real showcase run and saved investigation for Recorded Run. Preserve cases where a model misses the leak; do not insert oracle answers. Select one benchmark disagreement for explanation without hiding overall metrics.
- [ ] Verify the inspection workflow: (1) explain the recipient-visible public directory/reference, (2) show cross-day narrowing, (3) open source-linked investigation, (4) show different-recipient negative, (5) compare results and explain one limitation. Live calls are optional during interactive inspection; recorded measurements remain explicitly labelled.
- [ ] Document exact setup/start/evaluation commands, required environment key name, Codex login prerequisite, model settings, dataset limitations, CLI timing caveat, and how to reproduce a recorded result. Add one diagram to `WALKTHROUGH.md` only if it clarifies the workflow.
- [ ] Commit documentation/protocol changes with `git commit -m "docs: document benchmark protocol and inspection workflow"`; keep runtime logs/secrets out of Git. Summarize measured outcomes, coverage gaps and any missing credentials plainly.

## Plan self-review and execution boundary

Coverage: Task 1 covers policy/fixtures/packets; Task 2 covers state, identity, time and evidence sufficiency; Task 3 covers providers and isolation; Task 4 covers measurement/fairness; Task 5 covers investigation and UI; Task 6 covers real runs, gold review and verification. Review Focus items have explicit tests above. Optional investigation tools and broader platform functionality remain deferred.

This document is a plan, not an implementation or a claim of tested model performance. Next: human review of this plan and selection of native versus subagent-driven execution. Native is recommended for the small, tightly coupled codebase.
