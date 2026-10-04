# Task 5: Policy, replay and comparison UI

Status: implemented and verified offline.

## Changes

- Replaced the existing FastAPI and browser flow with `/api/policies`, `/api/scenarios`, GET `/api/runs`, GET `/api/runs/{id}`, and explicit POST `/api/runs`. Removed benchmark/investigation endpoints and the retired UI; no parallel v1 playback path remains.
- Kept one durable local UI job reservation. GET reads run SQLite databases in read-only mode, frozen source maps, and saved metrics. Unknown/unsupported archives return explicit errors without migration, deletion, or file writes. Pending writes remain pending; stored provenance maps are hash-checked.
- Added a narrowly scoped deterministic `scenario_id` filter and in-memory recorded-input handoff to the existing evaluator. Recorded POST validates saved exports against the database, original live invocation provenance, models/effort, current snapshot and question hashes before reservation. It performs zero new provider calls. Saved-run inspection requires no credentials or POST.
- Live POST requires actual JSON authorization, a positive integer call cap and positive finite metered USD cap. Browser-origin restrictions and the evaluator's global worker/budget accounting remain in force. Offline verification replaces only provider boundaries.
- Replay shows the exact original triggering event, event/observed times, audience, linked raw history, source mapping, twelve policy answers per lane, selected-only assessments, not-assessed policies, empty/failed stage states, durable jobs/attempts, and finding histories at the selected cutoff. Findings open their original evidence snapshot and policy. Poll generations prevent stale timers, late responses and earlier-frame overwrites.
- Policies show original clauses beside structured records. Evidence is labeled available evidence, never model-selected proof or citations. All dynamic content uses DOM text rendering.
- Compare separates selection, conditional assessment with eligible/completed/coverage denominators, common-selected assessment and its co-batching caveat, and end-to-end routing/assessment misses, false alerts and execution gaps. Scenario/trigger counts are prominent. Core/additional policy metrics, uncertainty diagnostics, first supported triggers and detection lag remain inspectable.
- Provider/stage filters choose visible measurements without changing run denominators. Stage, snapshot and pipeline views expose request/question/set counts, successful/failed latency, tokens/cache usage, cost totals and accounting details. Jev is Estimated API spend; Codex is API-equivalent estimate with null subscription charge. Unknown values, known subtotals and missing attempts stay explicit. Full original source-run metrics and rate cards are frozen separately for recorded-run attribution, including failures/retries. Projection remains a labeled sample extrapolation; no per-policy billing is introduced.

## Verification

- TDD RED: new API tests failed on absent policy/run-list endpoints, v1 response formats, missing budget fields and archive handling. New UI tests failed against the retired lane schema. Further regression checks reproduced authorization coercion, current-question hash drift, missing provenance validation, and polling that remained at an empty frame.
- GREEN: `python3 -m unittest discover -q` — 245 tests passed. The first full-suite attempt exposed five obsolete v1 API failures; those tests were removed after their reusable guarantees were ported to `tests/test_policy_app.py`.
- `python3 -m unittest tests.test_policy_app -q` — 10 API tests passed.
- `node tests/test_policy_ui.js` — 10 UI behavior checks passed; `node --check monitor/static/app.js` and `git diff --check` passed.
- Ego Browser inspected the served app with ignored `runs/task5-ui-review-mock` artifacts, explicitly mode `mock`: exact trigger, audience/source inspection, both empty-selection lanes and not-assessed policies. The evidence dialog exposed raw snapshots locally. Browser screenshot capture timed out; semantic inspection succeeded. No live provider calls were made.

## Self-review and handoff

- Archived source files remain untouched; the API's read-only test compares every original artifact byte before/after inspection.
- Original full-run attribution is labeled with its own scenario sample, separate from this scenario's replay dispatch counts. Exact Codex costs may remain null when CLI input/cache semantics are unavailable, as required by the accounting contract.
- Replaced `tests/test_ui.js` and the retired `APIJobTests` with migrated behavioral coverage. Task 6 should update any remaining documentation that cites those old commands and retire the remaining temporary engine/evaluator/provider code and tests.
- No implementation blocker. Live provider availability/authentication is intentionally untested by this offline task.

## Fix Round 1 — RED/GREEN review regressions

- Live/recorded isolation: RED reproduced both a valid populated source causing `source_manifest` access after fake live execution and an invalid source causing a completed live workload to be marked failed. The UI regression also caught `source_run_id` in live POST bodies. GREEN sends the source selector only in recorded mode, ignores any supplied source in live backend requests, and gates all original attribution writes on recorded mode. A separate recorded UI check confirms source forwarding still works without live authorization.
- Partial artifact publication and polling: RED showed a partial active `source-maps.jsonl` returning HTTP 400, and a transient UI poll error leaving zero retry timers. GREEN treats unreadable source maps and original-attribution artifacts as pending only while the durable UI job is running. The UI retains the error notice and retries network/server failures for the selected active run; a recovered response clears the notice. Pending artifact responses continue polling. Completed/archive HTTP 400 corruption remains visible and does not retry as pending.
- Frozen snapshot completeness: RED showed that deleting a scheduled SQLite snapshot returned HTTP 200 with completed metrics. GREEN validates the entire frozen schedule against the saved database inventory before returning any inactive archive, including when inspecting another scenario. Missing snapshots are tolerated only during active construction. Completed and interrupted incomplete archives return an explicit incomplete/corrupt error.
- Focused checks: `python3 -m unittest tests.test_policy_app -q` — 13 tests passed; `node tests/test_policy_ui.js` — 14 checks passed.
- Full verification: `python3 -m unittest discover -q` — 248 tests passed; `node --check monitor/static/app.js` and `git diff --check` passed. Test database connections are explicitly closed. No live provider calls were made; only the classifier boundary was replaced for live-mode regressions.
- Concerns: none outstanding for these three review findings. Live availability/authentication remains outside offline verification.
