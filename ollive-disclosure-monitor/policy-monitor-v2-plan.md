# Policy-driven Monitor Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans for inline implementation or superpowers:subagent-driven-development when delegated execution is selected. Complete tasks in dependency order.

**Goal:** Compare Jev and Codex selection across 12 fixed policies and violation detection with positive cases for four core policies, using shared raw-history packets.

**Architecture:** A deterministic history builder creates immutable snapshots from explicitly linked events. Each provider performs batched selection followed by assessment of its own selected policies. Report selection, conditional assessment and end-to-end results using those calls only; migrate existing modules in place.

**Tech Stack:** Python 3.11+, existing FastAPI/Uvicorn, SQLite, stdlib HTTP/subprocess/unittest, plain JavaScript.

**Spec:** [policy-monitor-v2-spec.md](policy-monitor-v2-spec.md). This plan supersedes the v1 implementation plan for new work.

## Global constraints

- Twelve policies from `data/policies-v2`; four smoke and 44 evaluation scenarios; no ingestion code or fact-extraction stage.
- Raw evidence and original policy clauses; explicit metadata linkage only.
- Canonical model packet cap: 48,000 UTF-8 bytes; no silent truncation. Verify provider token limits independently.
- One globally active provider call; 180-second timeout; zero automatic retries by default.
- Jev `jev-1.13.0`; verified initial Codex baseline `gpt-5.6-sol`, high. No unrequested model switch.
- Gold isolated from runtime; immutable snapshots; failures never become safe predictions.
- Assess only the provider's selected policies; skip empty/failed selections distinctly; ordinary-call timings only.
- Live disabled by default; no provider calls during tests or implementation verification.
- Replace existing detector paths in place. Preserve old run files and Git history, but add no v1 runtime/playback compatibility layer. Port useful tests and remove tests exclusively tied to retired behavior.

## Review focus

1. Null or reused IDs must not merge tenants, scenarios, recipients, or unrelated cases (Task 1).
2. Internal provenance must not become recipient knowledge; late evidence must not enter earlier snapshots (Task 1).
3. Failed/uncertain routing and multiple relevant policies must remain distinguishable in pipeline metrics (Task 4).
4. Batching, question order, retries, and reuse must not create hidden extra calls or inflated sample counts (Tasks 2–4).
5. Unsupported archived runs, malicious event text, stale UI requests and interrupted jobs must not cause accidental dispatch or data loss (Tasks 3 and 5).

## File map

| Path | Responsibility |
| --- | --- |
| `monitor/data.py` | Policy loading, v2 event validation, history selection and packet construction |
| `monitor/models.py` | Provider-neutral questions, typed answer validation, v2 adapter entry point |
| `monitor/engine.py` | SQLite jobs, snapshots, assessments and findings |
| `monitor/evaluate.py` | Dry-run schedule, live/recorded evaluation, gold scoring and manifests |
| `monitor/policy_cost.py`, `tests/test_policy_cost.py` | Dated rate cards, normalized token accounting and cost estimates |
| `monitor/app.py`, `monitor/static/*` | Migrate existing endpoints and UI to one policy workflow |
| `data/policies-v2/scenarios/*.json`, `manifest.json` | Synthetic logs, derived trigger inventory and splits |
| `evals/policy-v2-gold.json`, `policy-v2-protocol.json` | Separate truth and benchmark configuration |
| `tests/test_policy_data.py`, `test_decision_models.py`, `test_policy_engine.py`, `test_policy_evaluate.py`, `test_policy_ui.js` | Offline verification by boundary |

## Task 1: Policies, fixtures and immutable history packets

**Interfaces:** `load_policies(root: Path) -> dict`; `validate_scenario(value: dict) -> None`; `build_snapshot(scenario: dict, trigger_event_id: str, policies: dict) -> dict`, in `monitor/data.py`. Snapshot contains cutoff, trigger, policy sources, scoped raw events, coverage, opaque source map reference, and canonical hash. Gold is not an argument or dependency.

- [ ] Author the eight additional policy documents and matching records named in the spec. Keep source clauses concise, unambiguous and linked; use observed-action requirements without deadline scheduling. Validate overlapping scopes before writing gold.
- [ ] Create the v2 manifest with `smoke` (4), `evaluation` (44) and `showcase` (2) splits with naturally varying event/trigger counts, plus separate gold and a coverage matrix. Use one smoke and 11 evaluation scenarios per core family. For each additional policy include relevant-compliant triggering events in at least two evaluation scenarios and an irrelevant near-match in another; for each core policy include positives and relevant-compliant cases in at least two scenarios each. Check actual violations occur only within the four core policies without hiding overlapping violations. Keep evaluation variants distinct from smoke wording/order.
- [ ] Add `test_policy_data.py`: clause resolution, 12 unique policies, coverage matrix, split counts, delivery/action trigger derivation, duplicate-receipt suppression, workflow completion exposing unconfirmed attempts, and internal-record nontriggers, cross-session retrieval, no transitive over-linking, null key isolation, internal audience preservation, observed-time cutoff, unavailable old history, and exact 48,000/48,001-byte acceptance boundary.
- [ ] Run `python3 -m unittest tests.test_policy_data -v`; confirm failures correspond to missing implementation.
- [ ] Implement the interfaces and stable packet aliasing; reject invalid sources or oversize snapshots without dropping events. Exclude scenario names, rationales and split labels from model input.
- [ ] Rerun the data tests and inspect representative refund/disclosure packets against raw sources. Verify every gold citation resolves and no gold fields occur in packets. Commit task files.

## Task 2: Shared decision requests and provider adapters

**Interfaces:** `build_request(stage: str, snapshot: dict, selected_policy_ids: list[str] | None = None) -> dict`; `validate_answers(request: dict, answers: dict) -> None`; `classify(request: dict, provider: str, config: dict) -> dict`, in `monitor/models.py`. Result contains request hash, complete answers, optional native probabilities, invocation evidence, attempts, model/version, usage, timing and error. Reuse and refactor the existing HTTP/CLI attempt functions in this module; avoid a parallel adapter stack.

- [ ] Add mocked tests for 12 selection questions, selected-only assessment questions and source clauses, unchanged shared history, canonical registry ordering, no selection labels/confidence in assessment, full policy clauses, exact answer IDs/options, empty/partial/duplicate responses, probability validation, quota stops, timeouts, credential redaction, and preserved Codex tool/config isolation.
- [ ] Run `python3 -m unittest tests.test_decision_models -v` and record the expected missing-interface failures.
- [ ] Refactor existing `monitor/models.py` directly, reusing its HTTP/subprocess boundaries and porting authentication, quota, schema and isolation tests. Implement generic choice requests rather than retaining the 16-fact schema. Pass configured model/effort explicitly, with no fallback.
- [ ] Persist complete request/result artifacts and hash actual semantic inputs. Set zero retries by default; remove obsolete fact-specific wrappers.
- [ ] Run `python3 -m unittest tests.test_decision_models -v`; verify no network/subprocess model invocation escapes mocks. Commit.

## Task 3: Queue, independent lanes and finding history

**Interfaces:** `open_store(path: Path) -> sqlite3.Connection`; `enqueue_snapshot(db, run_id: str, snapshot: dict) -> str`; `run_next(db, run_id: str, config: dict, classify_fn) -> dict | None`; `get_snapshot_results(db, run_id: str, snapshot_id: str) -> dict`, in `monitor/engine.py`. Provider adapters are injected for testing. Use a new schema version and fresh run database; reject unsupported old databases without modifying their contents.

- [ ] Add tests for immutable snapshots, duplicate enqueue/result idempotence, one active invocation, distinct provider lanes, interrupted-job recovery, historical finding persistence, later unrelated events, uncertain selection inclusion, empty selection skipping assessment, and selection failure blocking only that lane's assessment.
- [ ] Run `python3 -m unittest tests.test_policy_engine -v` and confirm expected failures.
- [ ] Enqueue two selection jobs per snapshot. After each succeeds, persist its selected set and enqueue one dependent assessment only if nonempty. Store `not_run_empty_selection` and `blocked_by_selection_failure` distinctly. Hash the actual selected policy set; never schedule all-policy assessment for scoring. Keep raw errors and unresolved states visible. Do not treat provider-supplied findings as verified legal judgments.
- [ ] Implement exact request-hash replay, no automatic resume after interruption, stable finding identity and snapshot inspection. Enforce call caps before dispatch; stop exhausted providers without invoking them again.
- [ ] Run engine and adapter tests with mock counters proving two calls for both-empty selections, three for one nonempty lane, four for both nonempty, no assessment on failed selection and zero calls on replay. Commit.

## Task 4: Benchmark schedule, scores and budget accounting

**Interfaces:** `build_schedule(split: str, manifest: dict, protocol: dict) -> list[dict]`; `run_evaluation(protocol: dict, split: str, run_dir: Path) -> Path`; `score_run(run_dir: Path, gold: dict) -> dict`, in `monitor/evaluate.py`. CLI: `python3 -m monitor.evaluate plan --split evaluation`; `run --split evaluation --protocol PATH --out PATH`; `score --run PATH`. Allowed splits: `smoke`, `evaluation`, `showcase`. Plan is read-only and calls no providers.

- [ ] Create `evals/policy-v2-protocol.json` with fixed model IDs, seed 42, zero retries, 180-second timeout, global concurrency one, live authorization false, and numeric caps zero. Reference policy and prompt versions.
- [ ] Add tests deriving trigger counts from fixtures, planning T selection plus at most T assessment calls per provider, and actual dispatch T+A before failures/stops. Test no fixed three-trigger requirement, no timing-only jobs, deterministic provider order, exact-set selection, conditional assessment and common-selected paired denominators, routing versus judgment misses, selection failures, irrelevant-policy false alerts, first-trigger lag, and scenario-level sample counts. Test that violation recall is null for the eight policies without positives; distinguish their false alarms from the core policies' detection metrics. Include select-all/select-none baselines.
- [ ] Add tests for zero budget dispatch, incomplete usage stopping Jev, retry accounting if enabled explicitly, quota exhaustion, model substitution, invalid recorded provenance, and cache metrics remaining unknown when absent.
- [ ] Run `python3 -m unittest tests.test_policy_evaluate -v`; implement the scheduler/scorer and manifest with frozen fixture/policy/prompt/model hashes. Integrate the existing conservative Jev per-attempt cost reservation, rechecking price before live runs.
- [ ] Save per-stage latency distributions from ordinary calls only, successful/failure counts separately, actual usage and the three agreed scores. Retain assessed-policy sets and question counts: conditional assessment latency/cost can reflect different workloads. Display complete pipeline cost/latency as well as stage distributions.
- [ ] Implement `estimate_attempt_cost(provider: str, usage: dict | None, rate_card: dict) -> dict` and `summarize_cost(attempts: list[dict], successful_requests: int) -> dict` in `monitor/policy_cost.py`. Return `basis`, `currency`, `amount_usd`, `known_subtotal_usd`, `missing_usage_attempts`, `missing_fields`, and the frozen rate-card reference. Use Decimal for arithmetic and serialize decimal USD values consistently. Follow the spec's disjoint token formula, tier/context treatment, unknown-cost rules, and separate subscription/API-equivalent bases.
- [ ] Add `tests/test_policy_cost.py`: Sol I=10,000/C=2,000/W=1,000/O=500 costs $0.0438 at the documented short-context rates; no-cache I=10,000/O=500 with explicit C=W=0 costs $0.05; Jev I=10,000 costs $0.00042. Also test reasoning not double-counted, invalid categories, missing cache fields, unknown rates/model, exact 272,000 versus 272,001 boundary, failed and retried attempts, partial totals, zero-success denominators, and recorded replay with zero new spend but preserved original cost.
- [ ] Verify CLI usage field semantics against the actual version and official documentation, retain the raw fields, and test the normalization mapping separately. If the mapping cannot be established, display unknown or justified bounds rather than a fabricated point estimate. Run `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -v`.
- [ ] Run evaluation tests and a mock end-to-end smoke run. Confirm model packets never include gold and rescore reproduces metrics without calls. Commit.

## Task 5: Policy, replay and comparison UI

**Interfaces:** Extend `monitor/app.py` with `/api/policies`, `/api/scenarios`, `/api/runs/{id}`, and explicit POST `/api/runs`. Responses expose triggering events, jobs, per-policy answers, packet/source references and metrics. Use artifact schema versions to reject unsupported archived runs; do not preserve parallel endpoints. Maintain current single active job manager.

- [ ] Add API/UI tests for GET-only inspection, explicit live POST and budget checks, recorded replay without credentials, XSS text rendering, stale polling, no future findings, multi-policy selection, empty selection and failed lane visibility.
- [ ] Run new tests to establish missing migrated behavior. Implement policy source/record view and two provider lanes with selection and assessment badges. Display actual pipeline findings and mark unselected policies not assessed. Compare selection, conditional assessment and end-to-end scores, with the common-selected view and counts.
- [ ] Add per-stage request counts, latency, tokens/cache usage and comparison filters. Evidence opens raw snapshot sources and clauses, without implying model-selected citations. Handle old artifacts as unsupported archived formats without touching their files.
- [ ] Show Jev `Estimated API spend` and Codex `API-equivalent estimate` beside latency, including per-stage totals, per-successful-request cost and optional per-1,000-snapshot projection. Expose rate date and accounting coverage on expansion. Test unknown values, partial subtotals, original replay cost, and no implied subscription charge or per-policy billing.
- [ ] Run `node tests/test_policy_ui.js`, `node --check monitor/static/app.js`, and relevant Python API tests. Inspect replay using mocked or clearly labelled recorded data; no live calls. Commit.

## Task 6: Integrated verification and documentation handoff

- [ ] Update `README.md` and `WALKTHROUGH.md` with migrated commands, source/record examples, one multi-day story and one simultaneous-policy story. Label legacy v1 documents and runs without deleting them.
- [ ] Remove the retired 16-fact schema, patient-specific decision engine, seven-day retention behavior, repeated timing scheduler, oracle-only UI paths, obsolete endpoints and exclusive tests after their reusable guarantees are ported. Remove or adapt the old `monitor/investigate.py` integration so no stale detector contract remains; the migrated evidence panel needs no paid narrative generation. Inspect imports and API consumers before removal. Preserve user secrets and generated run archives. Git retains old code; do not create a second live application for compatibility.
- [ ] Run `python3 -m unittest discover -v`, the migrated JavaScript suite, syntax checks and `git diff --check`. Resolve only failures relevant to the changed system.
- [ ] Generate the read-only smoke/evaluation plans and inspect largest packet/request sizes with all 12 policies. Report exact derived trigger counts, T–2T planned calls per provider, and no additional timing jobs. Remove all fixed 264-call assumptions.
- [ ] Prepare a pilot manifest for one representative triggering event, capped at four calls, with each model's assessment conditional on its own selection. The budget proposal must use v2 measurements after pilot execution; v1 cost estimates are not transferable. Execute only under supplied live-call authorization, never as an offline test.
- [ ] Review v2 gold interpretations before freezing benchmark claims; record actual review provenance in evaluation metadata rather than policy records. Commit completed implementation and documentation after checks pass.

## Completion criteria

One source policy can be inspected alongside its structured record; the same raw evidence reaches both model lanes; all 12 policies participate in selection and only selected policies are assessed, without fixed candidate facts or custom violation formulas; positive detection coverage is explicitly limited to four core policies; selection and assessment errors can be separated; replay reveals findings at the correct triggering event; usage is measured and capped; offline verification makes no provider calls.
