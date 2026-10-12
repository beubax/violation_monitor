# Task 4 — benchmark schedule, scores and budget accounting

Implemented in `monitor/evaluate.py` in place, with `monitor/policy_cost.py`, the fixed `evals/policy-v2-protocol.json`, and focused evaluator/cost tests. Temporary v1 entry points remain marked for removal in Task 6; no second evaluator module was introduced.

## Delivered

- `build_schedule`, `run_evaluation`, `score_run`, and CLI `plan`, `run`, `score` support smoke/evaluation/showcase. Planning only reads fixtures and derives triggers. Smoke: 4 scenarios/5 triggers; evaluation: 44/67; showcase: 2/5. Evaluation bounds are 67 selection plus 0–67 assessment calls per provider, 134–268 overall before errors/stops. Ordinary calls supply timing; no warm-up or timing-only jobs.
- Protocol pins Jev 1.13.0 and GPT-5.6 Sol/high, seed 42, retries 0, timeout 180, and global concurrency 1. Live authorization is false and numeric caps zero. The queue runs with a conservative 64,000-input-token Jev reservation and dated price verification. Unknown per-attempt metered usage prevents further paid Jev dispatch. Quota stops remain provider-local. Invalid model substitutions are rejected before schedule/run.
- Runs freeze fixture, policy, prompt, model, gold and protocol hashes plus the full dated rate cards before queue execution. Gold is a separate scoring artifact and is never passed to the queue or model request builder. Saved artifacts are `manifest.json`, `gold.json`, `run.sqlite3`, `snapshots.jsonl`, `source-maps.jsonl`, and `metrics.json`; real classifier raw artifacts use the run's `raw` directory.
- Metrics separate selection over 12 policies, conditional assessment with explicit eligible/completed/failure/coverage denominators, common-selected paired results, and end-to-end routing misses, judgment misses, execution gaps and false alerts. Gold-uncertain applicability is separate. Per-policy recall is null without positives; core and eight additional policies have separate summaries. Select-all/select-none baselines, scenario counts, first supported trigger, and detection lag are retained.
- Stage and pipeline reports preserve raw/normalized usage, unknown cache counts, first-attempt and total latency, success/failure counts, selected/assessed sets, question counts, snapshot costs, and a labeled per-1,000-snapshot projection. Pipeline latency samples are snapshots rather than individual stage calls. A disabled/failed CLI run returns an incomplete status and exit code 1.
- Decimal USD strings preserve disjoint U/C/W/O accounting, context multipliers, failed/retried attempt spend, known partial subtotals, missing-field reasons, zero denominators, and distinct Jev/Codex bases. Retry spend per attempted stage request uses unique request IDs. Replay records zero new calls/spend while retaining original attributed cost. Codex subscription dollars always remain null.
- Built-in mock mode is an explicitly labeled deterministic select-none integration baseline that cannot invoke real provider transports. Recorded mode uses the queue's exact-hash/live-provenance validation.

## TDD and validation

Initial RED: 8 cost tests failed because the cost module was absent; 6 evaluator tests failed because the v2 schedule API was absent. GREEN followed implementation. Additional observed RED→GREEN cycles covered mock transport isolation, disjoint input normalization, retry request denominators, replay zero-spend semantics, unknown rate reservations, first-attempt/cache reporting, pipeline latency sample units, empty-stage cost bases, missing frozen snapshots, and default CLI incomplete status.

- `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -v`: 31 tests pass.
- `python3 -m unittest discover -q`: 227 tests pass (no failures or skips).
- `git diff --check`: clean.
- Mock end-to-end smoke: 4 scenarios/5 snapshots, zero new calls for either provider, no gold/rationale in requests, offline `score_run` identical to saved metrics with the real provider boundary forbidden.
- Read-only evaluation plan: 44 scenarios/67 derived triggers; 67–134 calls/provider, 134–268 overall. Largest full selection DecisionRequest is 50,460 UTF-8 bytes; the capped semantic packet excludes question-envelope overhead, as established by Task 2. No live token-limit claim is made from this byte count.

## Rate and usage evidence / limitations

Installed CLI verified with `codex --version`: `codex-cli 0.156.1` (no model call).

- Opened [GPT-5.6 Sol official model documentation](https://developers.openai.com/api/docs/models/gpt-5.6-sol): $4 input, $0.40 cache-read, $20 output per million; cache-write is 1.25× ordinary input; requests above 272K apply 2× input-category and 1.5× output rates to the whole request.
- Opened [official prompt-caching documentation](https://developers.openai.com/api/docs/guides/prompt-caching): cache-write input replaces, rather than adds to, ordinary input pricing.
- Fetched [Jev models documentation](https://docs.typesafe.ai/models.md) with `webcmd web fetch`: $0.042/million input, free output; 64K request/32K state-plus-longest-question context bounds.
- Opened [official non-interactive CLI documentation](https://learn.chatgpt.com/docs/non-interactive-mode): the usage example includes input/cached-input/output/reasoning fields but does not establish the 0.156.1 cache-write inclusion mapping. The adapter retains raw fields and explicit mapping version/status/reason; exact Codex point estimates stay null when semantics or cache fields are unknown. Pure cost-function tests with explicit disjoint categories still produce $0.0438 and $0.05; Jev input-only produces $0.00042.

No paid provider calls, live pilot, credential access, model availability invocation, or held-out benchmark was performed. Live execution still requires explicit authorization/caps and current dated rate verification. v1 compatibility cleanup is reserved for Task 6.

Search summary: official pages above opened via web retrieval; Jev web retrieval initially failed, then `webcmd --version` and `webcmd web fetch --url https://docs.typesafe.ai/models.md` succeeded. No browser session was used. Remaining evidence gap is the exact CLI usage-category semantics, deliberately represented as unknown.

## Fix Round 1

Addressed all five review findings:

1. Rate cards require explicit valid context thresholds and positive finite context multipliers. Missing/invalid metadata produces a null exact estimate with the offending field names; an absent threshold can no longer silently select short-context prices.
2. Offline scoring validates both provider lanes, exactly one selection job and each required dependent assessment job, immutable snapshot/request identities, frozen question definitions, lane/job/result correspondence, attempt inventory, invocation counts, model provenance and accounting totals. Missing, duplicate or inconsistent artifacts fail closed with an `invalid artifact` error. Successful empty selections remain valid; failed calls retain their explicit failed states.
3. Per-1,000-snapshot cost projections include only completed pipelines or successful empty selections. Assessment failures and blocked/undispatched assessments are excluded and counted separately from selection failures.
4. Before queue execution, manifests freeze all 12 question definitions for both selection and assessment, using the actual request builder. The prompt hash covers both stages independently of observed selected sets. Rescoring uses these frozen definitions, rather than current prompt-building code.
5. Valid disjoint input categories retain their computable input subtotal when output usage is missing. The regression vector retains `$0.0338` while the exact total is null with `output_tokens` listed as missing.

RED evidence:

- `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -q`: `Ran 36 tests ... FAILED (failures=21, errors=1)` before fixes. Subtests reproduced silently short-priced missing thresholds, unreported multiplier field names, invalid threshold handling (including a string comparison error), erased input subtotals, accepted missing/corrupt jobs, failed assessments entering projections, and unchanged hashes after assessment-only prompt changes.
- `python3 -m unittest tests.test_policy_evaluate.EvaluationTests.test_rescore_rejects_missing_required_jobs_and_inconsistent_provenance -v`: additional synchronized-corruption regressions failed for a substituted model (`failures=1`), then for a failed result marked completed and inconsistent attempt status (`failures=2`). All copies of invocation/model/accounting data were changed together where appropriate so these tests exercise provenance validation, not merely duplicate-copy comparison.

GREEN and final verification:

- `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -v`, and final focused `-q`: `Ran 36 tests ... OK`.
- Full Python suite, run once after final implementation: `python3 -m unittest discover -q` → `Ran 232 tests in 6.606s ... OK`.
- Full JavaScript suite: `node tests/test_ui.js` → all 12 checks report `PASS`.
- Mock smoke/rescore script with `models.classify` forbidden → `{"status":"ok","scenarios":4,"snapshots":5,"provider_calls":0,"gold_free_requests":true,"offline_rescore_identical":true,"assessment_definitions_frozen":12}`.
- `git diff --check`: clean.

No provider calls were made. Earlier v2 artifacts lacking both-stage frozen prompt definitions are now rejected as incomplete evidence, rather than silently scored under current templates. The previously documented unknown CLI cache semantics remain unchanged.

## Fix Round 2

Removed the error-dependent bypass in offline attempt validation. Every available result envelope, including historical failures followed by a successful retry, now undergoes request/packet/stage identity, configured and observed model, invocation provenance, execution origin and new-call accounting checks. Historical attempt status must agree with its error state. A claimed non-invoked attempt cannot carry positive consumed-token usage.

Valid paid failures remain included in total cost after a later success. The regression retains six invocations, five successful stage requests and `$0.000063` attributed Jev cost (five 100-token successful calls plus one 1,000-token failed call). A valid non-invoked failure retains five invocations and `$0.000021`. Missing dispatched results preserve their positive reservation and make total cost unknown while retaining the known subtotal. Missing result evidence can establish zero calls only for recognized pre-dispatch guard failures. Invalid recorded result provenance now fails scoring closed even when the queue already marked that result failed; raw artifacts remain available.

RED evidence:

- `python3 -m unittest tests.test_policy_evaluate.EvaluationTests.test_failed_paid_attempt_is_charged_after_successful_retry tests.test_policy_evaluate.EvaluationTests.test_legitimate_non_invoked_failure_remains_zero_cost_after_retry tests.test_policy_evaluate.EvaluationTests.test_failed_retry_history_cannot_hide_corrupt_identity_or_paid_invocations tests.test_policy_evaluate.EvaluationTests.test_non_invoked_failure_still_requires_valid_request_identity -v`: `Ran 4 tests ... FAILED (failures=11)`. Valid paid and non-invoked histories passed; wrong request/packet/stage/model provenance, inconsistent invocation counts, synchronized zero-call accounting, missing invocation evidence, inconsistent failed status and a wrong hash on a non-invoked failure were incorrectly accepted.
- Expanded the historical-corruption test with positive usage under claimed zero invocations and a substituted per-attempt observed model; changed the invalid-recording regression to require fail-closed scoring. `python3 -m unittest tests.test_policy_evaluate.EvaluationTests.test_failed_retry_history_cannot_hide_corrupt_identity_or_paid_invocations tests.test_policy_evaluate.EvaluationTests.test_recorded_replay_preserves_original_cost_with_zero_new_calls -q` produced `Ran 2 tests ... FAILED (failures=13)` before implementation.

GREEN evidence:

- `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -q`: `Ran 41 tests in 16.623s ... OK`.
- Full Python suite, run once after implementation: `python3 -m unittest discover -q` → `Ran 237 tests in 40.992s ... OK`.
- `node tests/test_ui.js`: all 12 checks report `PASS`.
- `git diff --check`: clean.

No provider calls were made. The existing CLI usage-semantics limitation remains unchanged.

## Fix Round 3

Removed the missing-result guard-kind allowlist. An error label and synchronized zero-call counters cannot establish non-dispatch: every failed attempt without a result envelope now contributes unknown attributed cost, preserves any positive reservation and known subtotal, and makes the run incomplete. This supersedes Round 2's recognized-guard exception. Complete result envelopes still undergo all provenance/accounting checks, and a valid non-invoked failure remains exact zero.

Stage metrics expose missing-result counts and unknown-dispatch attempts; recorded dispatch counters are explicitly not exact totals when this evidence is absent. Complete-pipeline projections exclude snapshots with missing historical results and report the excluded count independently of final-stage failures.

RED evidence:

- `python3 -m unittest tests.test_policy_evaluate.EvaluationTests.test_missing_result_guard_claims_cannot_erase_historical_cost tests.test_policy_evaluate.EvaluationTests.test_legitimate_non_invoked_failure_remains_zero_cost_after_retry -v` → `Ran 2 tests in 1.403s ... FAILED (failures=5)`. All five forged guard histories were incorrectly status `ok`: mock/live authorization claims, a recorded call-cap claim, live recording-mismatch, and an unexhausted live cap. The legitimate complete non-invoked result passed.

GREEN evidence:

- `python3 -m unittest tests.test_policy_cost tests.test_policy_evaluate -q` → `Ran 42 tests in 18.092s ... OK`. This includes mock smoke, gold-free requests, offline identical rescoring with provider calls forbidden, retry cost inclusion, and complete zero-invocation evidence.
- Full Python suite, run once after implementation: `python3 -m unittest discover -q` → `Ran 238 tests in 41.353s ... OK`.
- `node tests/test_ui.js` → all 12 checks report `PASS`.
- `git diff --check`: clean.

No provider calls were made. Conservative limitation: even a genuine guard failure without a complete result envelope is unknown/incomplete; current persisted guard artifacts cannot independently establish non-dispatch. Recorded replay still incurs no new spend while preserving unknown original attributed cost when evidence is missing.
