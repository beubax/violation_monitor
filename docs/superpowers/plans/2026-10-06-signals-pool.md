# Signals Pool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Support exhaustive multi-finding Signals output, two independently owned remote analyses, and late-result reconciliation without repeating paid work.

**Architecture:** Extend the existing Signals adapter, SQLite runtime, evaluator and UI. A shared local lease registry isolates Signal configuration across run databases; separate submission, read-only collection and guarded cleanup transitions service overlapping remote jobs. Append-only result revisions preserve original frozen artifacts.

**Tech Stack:** Existing Python standard library, SQLite, FastAPI and vanilla JavaScript. No new framework, broker or distributed worker.

**Spec:** `docs/superpowers/specs/2026-10-06-signals-pool-design.md` — approved by the user on 2026-10-06.

## Approved amendment: 1–4 slots

The user's final approval expands the pool from two to **one through four** distinct configured Signal UUIDs. This amendment supersedes fixed two-slot constraints below. Two-slot tests remain useful; add four-outstanding/fifth-pending and invalid five-ID tests. Empty IDs are valid only for disabled configuration. Concurrency does not change submission/cost caps. Show a compact occupied/configured slot indicator, not separate slot panels. No new Signal creation or live runs are authorized; four-slot live use requires four dedicated supplied Signals.

## Global Constraints

- Implementation and review use GPT-6.1 Sol with medium reasoning.
- No new paid benchmark runs or cloud Signal creation are included.
- Jev and Codex selection and assessment remain unchanged.
- Preserve all existing user changes, gold, datasets, original run artifacts and legacy request hashes. Leave overlapping work uncommitted; do not reset, blanket-stage or rewrite historical results.
- The configured pool contains two distinct, explicitly supplied Signal UUIDs. A one-ID configuration continues to work serially; it must not pretend to provide two slots.
- Default polling is 15 seconds. A configurable local wait budget defaults to 15 minutes.
- Collection performs only remote GET and SQL SELECT operations: it cannot configure Signals, upload spans, rerun classifiers or spend the unused second submission automatically.
- No automatic repeated PATCH or POST after an uncertain outcome.
- Retrospective findings never earn early-detection credit. A timed-out wait is not a successful latency sample.
- Primary owns any semantic reference-label changes; none are planned here.

## Review Focus

1. An array contains one valid finding and one malformed finding: preserve the valid item and unresolved-output diagnostics; never convert the malformed item to a clean negative (Tasks 1 and 3).
2. Two run databases claim the same Signal after a restart: only one lease succeeds, and a crash between registry and run-store writes fails closed (Task 2).
3. A peer Signal is in the configured list but externally reconfigured: refuse uploads unless live configuration matches recorded ownership and disjoint triggers (Task 2).
4. A remote result arrives after timeout and manual pause: collect it without upload, classifier invocation or treating an unrelated newer configuration as owned (Task 3).
5. An interrupted/conflicting revision is present: original artifacts stay unchanged, invalid revisions are visible, and UI cannot silently show mixed jobs/metrics (Tasks 3 and 4).

## File ownership and sequencing

Tasks execute sequentially because they share interfaces. Each task gets an independent scoped review; the completed extension gets one integrated review. Record progress and baseline diffs in this plan's `.superpowers/sdd` directory. Do not repeat the previous v3 migration.

- `monitor/signals.py`: versioned request/output contract and remote row normalization.
- New `monitor/signals_pool.py`: shared lease registry and pool selection only; no duplicated classifier, transport or evaluator.
- `monitor/engine.py`: existing Signals job lifecycle, submission/collection/cleanup transitions.
- New `monitor/signals_reconcile.py`: append-only revision storage, validation and effective job views.
- `monitor/evaluate.py`: shared dispatch, collection command, frozen scoring and latency/status semantics.
- `monitor/app.py`, `monitor/static/*`: existing read-only views.
- Tests extend existing suites; new pool/reconciliation test files keep concerns separate.

### Task 1: Version the multi-finding contract

**Files:** `monitor/signals.py`, narrow `monitor/engine.py` enqueue changes, `monitor/evaluate.py` frozen request validation, `tests/test_signals.py`, `tests/test_policy_v3_scoring.py`.

**Interfaces:** Extend `build_signals_request(trace, policies, selector, *, contract_version='policy-signals-request-v4') -> dict` and `normalize_signal_events(events, source_map, policy_ids, *, contract_version='policy-signals-request-v3') -> list[dict]`. Existing callers that reconstruct frozen requests must pass their saved schema version explicitly. New enqueue uses v4. Keep the legacy v3 output byte/hash-equivalent when requested.

New output schema has one required string, `findings_json`. It encodes an array of objects requiring nonempty `policy_id`, `event_id`, nonempty `evidence_event_ids` array, and string `reason`. Empty array is valid. Preserve raw remote rows separately as `raw_events`; normalized v4 findings include `remote_event_id` and `finding_index`, not repeated copies of the entire array. Whole-payload errors use a null index and explicit invalid status. Retain the old `raw_result` representation for legacy records only.

- [ ] Add failing tests for two policies on one event, multiple events for one policy, valid plus invalid siblings, empty array, malformed JSON, missing evidence, unknown policy, duplicate JSON object keys and ambiguous shortened IDs. Assert original IDs and stable finding indexes.
- [ ] Add a regression rebuilding the actual saved smoke and mock v3 requests; assert saved request hashes and legacy parser output are unchanged.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_signals.py' -v`; record expected failures before implementation.
- [ ] Implement strict version dispatch and exhaustive prompt wording. No fallback from malformed v4 to legacy parsing. Reject unsupported versions visibly. Preserve all raw rows; do not silently truncate or drop invalid siblings.
- [ ] Adapt frozen validation to reconstruct the saved contract and validate normalized findings from raw events without multiplying a multi-finding event during re-normalization.
- [ ] Run Signals and v3 scoring suites, then the full Python suite once. Record changed-file diff and test results; independent reviewer checks contract and compatibility before Task 2.

### Task 2: Add durable slot ownership and independent transitions

**Files:** new `monitor/signals_pool.py`, `monitor/engine.py`, new `tests/test_signals_pool.py`, existing `tests/test_signals.py`.

**Interfaces:** `open_registry(path: Path) -> sqlite3.Connection`; `claim_slot(registry, signal_ids: list[str], owner: dict) -> str | None`; `release_slot(registry, signal_id: str, job_id: str, paused_version: int) -> None`. Owner includes absolute run-store path, run/job/trace IDs, unique trigger, request hash and observed/configuration-intent versions. The registry defaults to the shared runs directory's `signals-control.sqlite3`, never an independently chosen per-run location; tests inject a shared temporary path.

Split the existing lifecycle into `submit_next_signals(db, registry, run_id, config, client, clock=time.time) -> dict | None`, `collect_due_signals(db, registry, run_id, config, client, clock=time.time) -> list[dict]`, and `cleanup_signals(db, registry, run_id, config, client, clock=time.time) -> list[dict]`. Retain `run_next_signals` as a compatibility wrapper over these same functions, not a second implementation.

Configuration uses `signal_ids` (one or two unique canonical UUIDs), `poll_interval_seconds=15`, `wait_budget_seconds=900`, existing `maximum_runs` and existing explicit live gates. Legacy `signal_id` maps to a one-slot configuration; conflicting old/new fields fail validation. Network timeout remains 30 seconds. Do not edit frozen protocol files to add these settings.

Jobs retain an execution status plus explicit remote/cleanup state, `next_poll_at`, slot ownership and durable upload reservation. Waiting-budget exhaustion is `awaiting_result`; ownership does not expire. Remote terminal evidence can coexist with cleanup pending. Preserve legacy status reads.

- [ ] Write fake-clock/transport tests: two slots upload before either remote completion; third job remains pending; identical unions use distinct trace IDs; an overdue first job does not starve the second; one configured ID remains serial; duplicate IDs fail.
- [ ] Add two independent run-store tests sharing one registry, plus crashes after lease claim and before/after upload intent. Assert at most one lease per Signal, conservative reservation accounting, and no duplicate PATCH/upload on recovery.
- [ ] Test active known peer with matching ownership/disjoint trigger is allowed; unknown peer, changed version/prompt/schema/trigger or overlapping trigger blocks upload. Test paused/manual-change handling without accepting an unrelated configuration.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_signals_pool.py' -v`; confirm red, then implement transactional ownership and fair due-job selection. Reuse the existing trusted-origin transport and identity checks.
- [ ] Persist intent/reservations before effects. Cross-store partial commits retain ownership and require reconciliation; never free a lease because a process restarted or a timer expired. Release only after matching terminal outcome and confirmed safe pause.
- [ ] Run focused pool/Signals tests and full Python suite. Independent review concentrates on side-effect safety and cross-run ownership before Task 3.

### Task 3: Collect late results and score append-only revisions

**Files:** new `monitor/signals_reconcile.py`, `monitor/evaluate.py`, necessary lifecycle integration in `monitor/engine.py`, new `tests/test_signals_reconcile.py`, `tests/test_policy_v3_scoring.py`.

**Interfaces:** `collect_signals(run_dir: Path, *, wait_seconds: float = 0, client=None, clock=time.time) -> dict` in evaluate; this operation only collects, never dispatches or cleans up remotely. `write_revision(run_dir: Path, original_manifest: dict, effective_jobs: list[dict], observations: list[dict], metrics: dict) -> dict` and `load_effective_results(run_dir: Path) -> dict` in signals_reconcile. Reader returns original/effective jobs and metrics, selected revision identity, and diagnostics.

Revisions live under `run_dir/reconciliations/`. Each immutable revision binds original manifest hash, predecessor hash, original job/request identities, raw remote observations, normalized effective jobs, observation timestamps and recomputed metrics. Use atomic exclusive publication under a local writer lock; identical terminal observations are idempotent. Validation reconstructs normalized output and scoring inputs, rejects conflicting revisions, and does not trust stored revised metrics without checking their binding. Original manifest, SQLite, jobs and metrics remain byte-identical during collection of an archived run.

- [ ] Add failing end-to-end fake tests for timeout followed by remote completion, completed-with-no-event, multi-finding output, invalid siblings, failed remote run and completed analysis with cleanup pending. Spy on transport/classifier: collection permits only GET and SQL SELECT and invokes zero model calls.
- [ ] Add old-smoke recovery fixture with Signal version 4 result and already-paused version 5; verify remote event/run/request identity without claiming permission to reuse the slot. Unknown unrelated configuration stays a cleanup conflict.
- [ ] Add revision tests for changed request/trace/version, altered finding, changed metric, interrupted temporary write, conflicting predecessors, duplicate collection and unchanged original file hashes. Invalid output remains ineligible for clean negatives.
- [ ] Run `python3 -m unittest discover -s tests -p 'test_signals_reconcile.py' -v`; confirm red, then implement append-only storage and shared validation.
- [ ] Extend `score_run(run_dir, gold, *, signals_jobs_override=None)` for validated effective jobs; ordinary original scoring remains supported. Overrides must match immutable frozen request/job identities and validated remote provenance. Keep semantic scoring in evaluate, not the revision module.
- [ ] Update run status to include Signals coverage. Only remote completed observations enter completion-turnaround samples; report elapsed waiting separately. Label late observation as an upper bound. Cleanup status affects slot reuse and remains visible; trustworthy completed analysis can be scored independently of cleanup, with versioned revised-metrics semantics. Preserve original legacy metrics unchanged on disk.
- [ ] Add `collect-signals --run PATH --wait-seconds N` to the existing evaluator CLI. Default N=0 means one bounded collection pass; reject negative/nonfinite values and cap N at 900. Read credentials only for explicit live collection. Help states that no new analysis or cleanup is performed.
- [ ] Update normal evaluation orchestration to fill available slots, collect due results, perform authorized cleanup and yield at the local wait budget without declaring remote failure. No busy polling and no hidden infinite wait. Caller can invoke collection later.
- [ ] Run reconciliation/scoring/CLI regressions and full Python suite. Review before UI integration. No authenticated collection of the real smoke run during implementation.

### Task 4: Surface effective results and verify the migration

**Files:** `monitor/app.py`, `monitor/static/{app.js,index.html,style.css}`, `tests/test_policy_ui.js`, `tests/test_policy_v3.py`, `README.md`, `WALKTHROUGH.md`; new disabled example `evals/signals-pool.example.json`.

**Interfaces:** Existing GET saved-run response adds `result_revision`, original/effective status and explicit Signals contract metadata. It consumes `load_effective_results`; no GET handler invokes a remote client or collector. Existing Replay/Compare controls remain shared with v2/v3.

- [ ] Add failing API/UI tests for late revision display, original-results inspection, pending second lane, cleanup-pending terminal result, invalid revision warning, timeout excluded from successful latency, and zero remote/POST/model calls during browsing.
- [ ] Implement status/coverage labels and per-event multiple-policy chips. Keep Replay free of comparison metrics; Compare retains accuracy, precision, recall, cost and latency. Label legacy single-finding results as limited coverage rather than exhaustive multi-policy evaluation.
- [ ] Update Architecture and documentation with two-slot ownership, fair collection, read-only collection command, separate cleanup and immutable revisions. The disabled example has `signal_ids: []`, `enabled: false`, `maximum_runs: 0`, poll 15 and wait budget 900; never insert fabricated/borrowed UUIDs or enable a live default.
- [ ] Run `node --check monitor/static/app.js`, `node --test tests/test_policy_ui.js`, `python3 -m unittest discover -s tests -q` and `git diff --check`.
- [ ] Primary verifies actual historical v2 and current smoke views plus a new offline multi-finding/late-result fixture in the browser, including narrow layout. Freeze only new mock artifacts; do not overwrite the old mock or smoke.
- [ ] Independent final review checks cross-task contracts, crash-safe leases, raw-output isolation, revision integrity, honest status/timing and no paid effects. Route one consolidated correction wave to implementation workers if required.
- [ ] Handoff with test evidence and the second dedicated paused Signal as the remaining live prerequisite. No paid probe is part of this implementation approval.

## Plan self-review

All spec sections map to Tasks 1–4. Contract versioning precedes leases; both precede revisions/scoring; UI consumes the validated effective-results interface. All five Review Focus cases have explicit tests. Shared files are edited sequentially. The existing adapter/engine/evaluator are extended; the two new modules isolate only shared leases and append-only revision I/O. No dataset or gold mutation, cloud resource creation, live calls, or default authorization change is required.
