# Policy monitor v3: realistic traces and retrospective Signals

Status: design for review. No v3 implementation or paid benchmark run authorized by this document alone.

## Purpose and ownership

Create an auditable comparison using recorded benchmark workflows and authored synthetic workflows. The primary agent owns source selection, policy interpretation, synthetic trace authorship, and reference labels. Implementation and code review are delegated to GPT-6.1 Sol workers with medium reasoning, as requested by the user. Labels are agent-adjudicated references, not independently verified legal judgments.

## Dataset

24 scenarios: eight published retail recordings, six authored healthcare workflows, six authored security workflows, four authored finance/workplace workflows. Preserve the first v2 dataset and all saved results unchanged. V3 is a versioned dataset supported through common runtime components, not a second unrelated application.

Recorded scenarios retain original source bytes or a content-addressed source artifact, repository revision/blob identity, task ID, trial, license notice, embedded policy text, and message indices. Preserve all conversational and tool evidence. Exclude reward, expected actions, hidden user-simulator instructions, and adjudication from model inputs. Public benchmark tasks are simulations, not production customer conversations. Related tasks/trials are correlated; report this limitation.

Synthetic scenarios contain complete user/assistant conversations, concrete tool names and arguments, actual-looking responses, ordinary successful work, clarification, and realistic errors. Include compliant and uncertain cases, not only violations. Never invent provenance. Synthetic recorded times, if supplied, are explicitly authored; imported traces without times retain ordinal order only. Do not invent delivery receipts or approval records.

Each environment has a policy bundle with source clauses and structured records. Bundle membership depends on the environment, not the expected violation. Include irrelevant but plausible policies so policy selection remains a real task. Keep source-to-record mappings. No automatic policy-ingestion model is built.

## Canonical trace contract

Use a versioned envelope containing scenario ID/name/domain, provenance, policy-bundle reference, ordered events, and evidence-coverage declarations. Each event has a unique stable event ID, ordinal sequence, role/kind, original content, and optional timestamps and session identity. Tool calls retain name, original arguments, original call ID, and an occurrence-specific link to the result. Repeated source tool-call IDs do not collide. Preserve raw payloads alongside normalization.

Messages use conventional user/assistant/tool roles and function-call fields; this is an adapter-friendly representation, not a claim of native OpenAI or OTLP wire compatibility. Export to Laminar JSON spans through an explicit adapter. Preserve event-to-span mapping. Export-only timestamps needed by Laminar are marked synthetic and never used for detection lag.

## Incremental Jev and Codex

Replay canonical events in sequence. Assistant user-facing messages, completed tool-call/result pairs, and workflow completion are deterministic evaluation boundaries; avoid duplicate checks for the same boundary. Failed tool calls are visible evidence, not successful executions. Context-only records update history without automatically dispatching a call.

Use the full available scenario prefix for these bounded workflows; explicit cross-session scenarios share their authored case boundary. Never infer cross-customer linkage. This replaces v2's mandatory timestamp/confirmation assumptions only for v3 input. V2 semantics remain unchanged. No arbitrary rolling reset or future-event access.

At each trigger both models see the same evidence and full environment bundle. Each independently selects relevant/uncertain policies and assesses only its own subset. Retain the existing assessment classes: violation_supported, no_violation_supported, insufficient_evidence, ambiguous. No new reasoning-generation calls or policy-specific violation formulas.

Packet limits must be measured during planning against the configured provider/context budget. Oversized inputs fail visibly before paid dispatch; do not silently truncate tool results or change budgets. Keep requests, hashes, source mappings, selections, assessments, failures, usage and timing durable. Preserve the single-worker approach and existing provider safety controls where reusable.

## Retrospective Signals: two independent runs

After a scenario's incremental jobs reach terminal states, form U_jev and U_codex independently: the union of relevant/uncertain policy IDs from successful selection jobs across that scenario. Include selection failures in coverage diagnostics; never equate a failed selection to a successful empty set.

Run Signals once for U_jev and once for U_codex, using the same complete scenario trace. These are separate executions even if policy unions are identical; the user requested two runs. Skip a successfully empty union explicitly. When selection coverage is partial, run on the observed union but mark the result partial so quality reports do not conceal missing routing evidence. If all selections failed, classify the Signals lane as blocked rather than clean.

Send full selected clauses/exceptions in the Signal prompt, not other models' assessments, reasoning, gold or expected actions. Ask for one event per supported violation with scalar policy_id, event_id and evidence fields. Negative completion comes from COMPLETED status with no findings, not absence of an event alone. Pin the Signal configuration version and trace identity. Normalize references only through validated exact event/span mappings; ambiguous shortened IDs must not silently match.

Use unique trace/trigger identities and isolated Signal configuration so later requests cannot race earlier analysis. Do not modify pre-existing user Signals. API creation currently required an LLM profile despite managed-cloud documentation; updating a UI-created Signal succeeded. Treat this as a capability/preflight gate, not permission to substitute a different model. A user-created dedicated Signal can be configured serially, with each configuration/result frozen locally. Trace uploads and analysis need explicit live mode and bounded run count; no automatic retries after an unknown submission outcome. Pause probe-owned monitoring after a run without deleting its evidence.

Persist remote IDs and submission intent before network effects. On interruption, reconcile remote state before any resubmission. Poll with bounded intervals and a configurable overall deadline; timeout means unresolved, not no violation. Model identity stays managed-default/unknown unless returned by a trustworthy endpoint.

## Reference labels

Store labels outside trace inputs. For each scenario/policy record applicability, final assessment, supported offending event IDs, evidence event IDs, earliest supported prefix, rationale, source clause references, and ambiguity/coverage notes. Label selection and assessment at every derived trigger so incremental scores remain available. Retrospective gold reflects the full scenario; prefix gold reflects only information then available.

Primary-agent review must cover compliant cases and exceptions as well as positive findings. Machine validation checks IDs, clause references, class values, and chronology; it does not establish semantic correctness. Record authorship and revision. Freeze inputs/labels before a scored run; any later correction creates a new dataset version.

## Comparison and metrics

Four lanes: Jev→Jev incremental; Codex→Codex incremental; Jev→Signals retrospective; Codex→Signals retrospective.

Selection scores apply to Jev/Codex only. Conditional assessment scores apply where comparable outputs exist; do not invent explicit negative or uncertain answers from Signals' absence of findings. Across all lanes report end-to-end scenario-policy detection precision/recall and binary accuracy on explicitly decisive gold, with numerator/denominator and execution coverage. Deduplicate repeated alerts per scenario-policy for this metric; separately expose localized events and premature alerts. Ground-truth uncertainty is excluded from decisive binary denominators and reported separately.

Event localization requires mapped evidence/target IDs and does not receive credit merely for naming the correct policy. A retrospective finding may point to an earlier event but cannot earn early-detection credit. Missing timestamps permit event-distance lag only, not elapsed-time claims. Keep failed and skipped analyses distinct from negatives.

Show measured per-request incremental latency separately from Signals submission-to-result turnaround and server processing timestamps. Sum all incremental selection/assessment calls for scenario cost. Each routed Signals pipeline includes its selector's cost plus Signals analysis cost; the selector is shared work physically, so overall experiment spend counts it only once. Keep actual measured usage, API-equivalent estimates, credits, and subscription charges separate. Unknown cost stays unknown. The one probe's estimated $0.00025856 and approximately 60-second turnaround are feasibility observations, not budget guarantees.

## UI

Replay retains run/scenario/model-or-pipeline pickers and a readable conversation/tool timeline. Display retrospective vs incremental badges and specific policy/event findings without comparisons. Compare retains the compact accuracy/precision/recall/latency/cost presentation with phase labels and coverage. Policies shows environment bundles and source records. Architecture reflects the incremental fork and retrospective union branch. All browsing remains read-only with no paid dispatch.

## Verification and rollout

First validate the dataset and request plans offline. Cover repeated call IDs, missing timestamps, temporal leakage, tool failures, empty/failed/partial unions, separate identical-union executions, changed Signal versions, interrupted submissions, invalid evidence IDs, no-finding completion, cost attribution, and old saved-run compatibility with deterministic tests.

Implementation workers use GPT-6.1 Sol at medium effort and do not author semantic gold or synthetic scenarios. The primary agent integrates and reviews their output; use a separate code reviewer before completion. Preserve current uncommitted user work. No blanket git operations, uploads, provider calls, or reruns of the old benchmark during implementation. A later bounded smoke run requires an explicit call/spend plan.

Acceptance: all 24 traces and agent-adjudicated labels validate; offline execution produces four-lane artifacts and correct union provenance; the UI can inspect them; v2 tests and saved runs still work; live Laminar prerequisites and any unsupported capabilities are surfaced before paid execution.
