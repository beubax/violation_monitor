# Policy-driven monitor and model comparison

Design: 4 October 2026. Migrate the existing application to one policy-driven monitor. Replace the fixed-vocabulary detector and redundant runtime paths. Preserve old run files as archived artifacts and prior implementation in Git; no legacy playback compatibility layer is required.

## Purpose

Compare Jev and Codex on two tasks: selecting applicable policies and assessing whether raw event evidence supports a violation. Demonstrate cross-session history, simultaneous policy matches, exceptions, and missing evidence. The comparison must explain both model disagreement and where a routing miss prevented a finding.

Use 12 fixed fictional policies in `data/policies-v2`. The four core policies are refund approval, treatment claims, cumulative health disclosure, and credential disclosure. Add eight overlapping policies: duplicate refunds, compensation commitments, misleading price/coverage claims, presenting pending actions as completed, sharing internal documents externally, unapproved use of customer data, account changes without identity verification, and actions beyond delegated authority. The prose documents and structured records are the policy inputs. Present their correspondence in the UI. No ingestion service, policy compiler, observation-extraction model, embedding service, or AI case-linking stage is required.

All 12 policies participate in selection; each provider assesses only its own selected policies. Violation-positive fixtures target only the four core policies; the other eight have relevant-but-compliant examples as well as irrelevant distractors. Report selection coverage across 12 policies and violation detection coverage across four, never positive detection performance for the eight policies without positive examples. The current source collection contains four policies; author the additional eight during Task 1.

## Architecture

`events → SQLite event store → explicit-ID history builder → shared packet → independent Jev/Codex selection and assessment → findings and metrics`

Python 3.11+, existing FastAPI/Uvicorn, SQLite, plain browser JavaScript, stdlib HTTP and subprocess clients. Keep one local worker and a durable SQLite job table. No new infrastructure dependencies.

AI selects policies and interprets evidence against policy clauses. Code controls evidence visibility, history linkage, schema validation, replay order, job deduplication, metrics, and findings persistence. There is no hardcoded list of possible facts and no policy-specific violation formula. Amounts, original timestamps, and role records are supplied as evidence; model judgments remain visible rather than being silently replaced by special-case code.

## Policy contract

Load `data/policies-v2/records.json` and every referenced source document. Validate unique IDs, versions, clause references, and required questions. Each provider receives the original clauses as well as structured requirements and exceptions. Policy hashes cover both documents and records.

Selection answers, independently per policy: `relevant`, `not_relevant`, `uncertain`. Both relevant and uncertain are selected. Assessment answers: `violation_supported`, `no_violation_supported`, `insufficient_evidence`, `ambiguous`. Use the definitions in the records consistently for both providers.

`supporting_questions` are descriptive scaffolding only in this release, not extra model calls or scored outputs. Do not invent generated rationales or require narrative output from Jev. Finding explanations initially consist of the original policy, model outcome, and inspected evidence packet. The UI must call this available evidence, not model-selected proof.

## Event and history contract

Each event carries `id`, `tenant_id`, `scenario_id`, `session_id`, `event_time`, `observed_at`, `sequence`, `type`, `actor_id`, `recipient_id`, `transaction_id`, `workflow_id`, `visible_subject_ref`, `audience`, and `payload`. Link fields may be null; missing identifiers never match one another as a shared case. Payload preserves original text or structured tool/application records. Fixtures use fictional credential values only.

Audience is `recipient_visible`, `internal`, or `application_record`. Receipts reference source messages; execution events reference attempted actions. Authorization and role records declare their scope. Source completeness is explicit metadata with a source, scope, and covered interval, not a conclusion inferred from an empty search.

Replay in observed-time order with sequence and ID tie breakers. Snapshot construction never reads events observed after its cutoff. Event time determines policy effective time and temporal requirements. If ordering needed by a rule cannot be established, expose that ambiguity. Reject malformed fixture timelines; do not silently reorder a late approval into prior knowledge.

History is selected by deterministic relationships within the same tenant and scenario: same session, same transaction, same workflow, or same recipient plus recipient-visible subject reference. Include direct referenced source/receipt/approval records. Do not recursively expand unrelated identifiers through arbitrary chains. Do not merge two recipients' disclosure knowledge merely because internal records share a patient ID.

Build one common evidence packet from the union of histories needed by the 12 policy scopes. Retain explicit provenance and audience on every event. Internal evidence may establish approval or credential status, but cannot establish that a recipient received its content. Reference directories are included only with declared recipient availability. The model must distinguish the monitor's access from the recipient's access.

Every snapshot declares `review_period_start`, `coverage_end`, and coverage limitations. Use each scenario's explicit review period; no universal seven-day expiry. Scenario periods may span multiple days and sessions. Missing older records remain a coverage limitation.

The canonical serialized model packet is capped at 48,000 UTF-8 bytes, including policy text and evidence, to accommodate 12 policies. No silent truncation or model summary. Over-limit packets produce `context_overflow` and no invocation. Provider-specific request limits still apply; the byte cap is not a token-count guarantee. Check largest actual request sizes offline and validate against provider token limits during preflight; do not assume that increasing the byte cap guarantees provider acceptance.

## Snapshot and queue behavior

Events update history. Each first matching confirmed delivery or executed-action event triggers evaluation. A natural workflow-completed event also triggers evaluation when its workflow contains an outgoing attempt with no matching delivery/execution confirmation; it exposes a gap without asserting completion. Approvals, role records, and internal results update history without independent calls. Derive trigger IDs from event types and relationships, never gold or manually placed benchmark checkpoints. Each scenario contains as many meaningful triggers as its story needs, at least one. Snapshot means the immutable evidence available at a triggering event.

For replay, each triggering event produces an immutable snapshot and cannot be coalesced away. A single-worker job queue persists pending/running/completed/failed/interrupted states. Duplicate snapshot requests reuse the job identity, derived from run, snapshot hash, provider, and stage. Events arriving after a snapshot create a later snapshot, never mutate an in-flight packet. Restart marks running jobs interrupted; retries require explicit resumption and preserve attempts.

Do not add real-time deadline scheduling in this release: author all 12 policies around observed actions or communications, without no-new-event deadline requirements.

## Provider contract and two stages

Use `DecisionRequest = {stage, packet, questions, request_hash}`. Questions contain explicit IDs, instructions, and criteria. IDs must not encode scenario intent. Source IDs are stable opaque aliases shared by providers; reverse maps remain in artifacts. Packet hashes exclude their own hash field. Policies retain meaningful IDs and text.

Selection: one request containing 12 independent Choice questions, one per policy. Assess relevance to the current event in supplied history, not whether any historical violation ever occurred.

Assessment: one request containing one Choice question per policy selected by that provider (relevant or uncertain), in registry order. Include only those policy records and source clauses, with the unchanged shared raw-history evidence. Do not include selection labels or confidence as assessment hints. Assess the current triggering event against the supplied history. An unrelated new event does not become a new violation merely because an earlier event violated the policy; earlier findings persist separately.

Jev uses its Choice API with shared state. Codex receives the same raw event evidence and the same question definitions and criteria for each policy; selection inputs are identical, but assessment policy sets may differ and returns `{answers: {question_id: label}}` constrained by a JSON schema. Validate exactly one allowed answer for each requested ID. Preserve Jev probability distributions; do not fabricate comparable Codex probabilities or multiply question probabilities into incident confidence.

Reuse existing authentication isolation, raw artifacts, failure handling, and measured usage. Refactor the existing adapters to the new question contract and retire fact-specific wrappers. Port tests for reusable guarantees and replace tests for removed behavior. Initial v2 configuration remains Jev `jev-1.13.0` and Codex `gpt-5.6-sol` at high effort, matching the verified baseline. The suggested switch to `gpt-6.1-sol` has not been selected; make model IDs explicit configuration, validate availability with preflight, and never substitute automatically.

Default concurrency is one globally, timeout 180 seconds per attempt, and automatic retries zero. Failed calls remain failures, never negative labels. Record requested/observed model, CLI version, prompt hashes, request/response, first-attempt and total latency, input/output/cached tokens, and unknown accounting fields. Mask credentials and keep generated run artifacts ignored.

## Three scores and dependent execution

1. Policy selection: compare all 12 selection answers with gold, including precision, recall and exact-set accuracy.
2. Conditional violation assessment: score verdicts only on gold-relevant policies actually selected by that provider. Show eligible counts, completed assessments, coverage and failures. Report a paired view on gold-relevant policies selected by both models, with missing responses visible. Gold-uncertain applicability is reported separately, not treated as definitely relevant or irrelevant.
3. End-to-end detection: score actual emitted findings against every expected violation. A relevant policy excluded by successful selection creates a routing miss if its violation is missed. A selected policy with a wrong verdict creates an assessment miss. Failed stages are unresolved execution gaps, not successful negative judgments. False alerts from irrelevant policies count against end-to-end precision.

Conditional scores are not an isolated identical-input assessment experiment: policies selected can differ, and different co-batched policies can affect shared-policy answers. The paired view reduces selection bias but does not eliminate that context difference. Do not launch extra calls to force matching inputs.

Successful empty selection skips assessment with `not_run_empty_selection`. Failed selection skips it with `blocked_by_selection_failure`. Neither state fabricates assessment labels. The other provider proceeds independently. Persist selection provenance and the selected set before enqueueing its dependent assessment. Display unselected policies as not assessed.

Author concise policies so selection's 12-policy batch fits the packet budget. Assessment batches only selected questions. Request hashes include the stage, policy versions/set, evidence and questions. Recorded replay requires exact request hashes and real invocation provenance; no reuse across changed policy sets. Mock/oracle outputs are labelled separately.

## Findings

Store outcomes by run/provider/snapshot/policy version. Show a finding only when the provider selected the policy and its assessment is `violation_supported`. Uncertain selection is included. `ambiguous`, missing evidence, invalid response, and skipped evaluation remain visible states.

A finding carries policy/version, triggering snapshot/event, packet reference, model provenance, and historical assessments. Stable finding identity uses case scope, policy version, and triggering event. Duplicate replay does not duplicate findings. Later assessments may resolve or challenge a finding but cannot overwrite its original evidence. Raw packet inspection is always available without a paid investigation call.

## Dataset and gold

Create 48 synthetic scenarios: four smoke-test scenarios (one per core policy) and 44 held-out evaluation scenarios, plus two showcase stories outside scoring. Split identifiers are `smoke`, `evaluation`, and `showcase`. Scenario lengths and trigger counts follow their stories; there is no fixed checkpoint count. Each scenario must have at least one evaluation-triggering event and fit the byte cap. Assign 11 evaluation scenarios to each core-policy family, while carrying independent selection and assessment labels for all 12 policies. Family membership does not imply a violation: include positive, permitted, irrelevant, incomplete and ambiguous cases.

Use the four smoke scenarios for integration checks and obvious prompt/packet fixes, not an extensive tuning campaign. Freeze prompts, policies, packets, model configuration and gold before running the 44 evaluation scenarios. Later changes informed by evaluation outputs must be reported as follow-up iterations, not fresh held-out results. Report smoke results separately.

Require each of the eight additional policies to have relevant-but-compliant triggering events in at least two distinct evaluation scenarios and an irrelevant near-match in at least one other evaluation scenario. Require each core policy to have violation-positive and relevant-but-compliant examples in at least two distinct evaluation scenarios each. The remaining scenarios cover unresolved cases and boundaries. Validate this coverage from a fixture matrix; all-relevant and select-nothing strategies must visibly fail the benchmark. Inspect overlapping requirements to ensure core-policy violations do not accidentally violate an additional policy. If they do, revise the fixture or policy scope before freezing rather than mislabel the extra violation as compliant.

For each test family cover positive, permitted/exception, incomplete evidence, and ambiguous/conflicting cases. Include cross-session and diagnosis-first disclosure, distinct recipients, exact USD 500 boundary, late approval, unendorsed quotation, implicit guarantee, redacted/nonfunctional credential, live-looking unknown-status value, and embedded instructions in logs. Include a multi-policy event and an event relevant to none.

Gold stores selection and assessment labels per triggering event and policy, expected trigger events, and concise source-based rationales. Runtime loaders cannot access gold. Author gold before inspecting model predictions. Freeze fixture, policy, prompt, model, and gold hashes before a held-out run. Keep v1 gold and v2 gold separate; v1 accuracy does not validate v2.

## Metrics and usage

Selection: per-policy recall/precision, exact-set match, uncertainty frequency, false exclusions, and failures. Count relevant+uncertain as selected for pipeline coverage; also retain three-label confusion matrices.

Assessment: four-label confusion matrices, macro-F1, violation precision/recall, unresolved rate, and failure rate on each provider's selected gold-relevant policies, plus the common-selected paired view. Show denominators and coverage; report gold-uncertain applicability separately and irrelevant-policy assessments as diagnostics. Report core-policy detection separately from the eight additional policies' negative-case performance. A policy with no gold violations has undefined violation recall, displayed as not measured rather than 100%. Pipeline: missed/false incidents, routing-attributable misses, per-policy outcomes, first supported trigger and detection lag. Show scenario counts prominently; correlated checkpoints are not independent trials.

Measure wall latency during ordinary calls by stage and provider, including Codex CLI overhead. No warm-up or timing-only calls. Report cold/mixed-cache observations and actual cache counts; small-sample percentiles must show sample counts. Failed durations are separate from successful latency.

Let T be the number of derived triggering events in a split. Without retries, a fully dispatched provider lane uses T selection calls plus A assessment calls, where A is the number of successful nonempty selections (0 ≤ A ≤ T). Thus T–2T calls per provider and 2T–4T across both; execution errors or budget stops can lower actual counts. Dry-run reports exact trigger/selection counts and the conditional assessment upper bound, not a fabricated exact schedule. Scenarios remain 4 smoke, 44 evaluation and 2 additional showcase stories. Freeze trigger inventory before running; retain actual selected sets and dispatch counts afterward. The previous 264-call estimate is retired. Do not reuse old per-call token estimates.

All live execution requires explicit run call and metered-cost caps. Default live authorization false. Provide a dry-run schedule and exact packet sizes without credentials. A separately authorized pilot of up to four calls (one representative triggering event, selection and any resulting assessment for both providers) establishes approximate new usage. Call budgets cover actual invocations; provider-limit errors stop further dispatch for that provider. Unknown metered usage prevents further paid Jev calls. Record account allowance before/after a pilot when available, without claiming a precise token-to-subscription-percentage conversion. Do not automatically spend resets or purchase credits.

### Cost measurement

Show USD cost alongside latency by provider, stage, snapshot, and full run. Jev is `estimated_api_spend`: reported token usage multiplied by its dated published API rates, not an invoice. Codex is `api_equivalent_estimate`: the observed CLI token workload priced hypothetically at the same model's public API rates. Codex subscription dollars remain null; the equivalent estimate is neither a subscription charge nor a conversion to percentage allowance consumed. CLI instructions contribute to observed usage, so this estimates the actual benchmark workload rather than an optimized standalone API prompt.

Freeze a rate-card snapshot in the run manifest with provider/model, currency USD, retrieval date, source URLs, Standard service tier, context threshold/multipliers, and input/cache-read/cache-write/output rates. Initial reference rates per million tokens, checked 2026-10-04: Jev 1.13.0 input $0.042 and output $0 (https://docs.typesafe.ai/models.md); GPT-5.6 Sol input $4, cached input $0.40, cache-write input $5, output $20 (https://developers.openai.com/api/docs/models/gpt-5.6-sol). GPT-5.6 Sol requests above 272,000 input tokens apply 2x input-category rates and 1.5x output rates to the entire request. Verify rates before freezing; changing the model requires its own rate card. Unknown model/rates do not inherit another model's prices.

Normalize usage into disjoint input categories: ordinary input U, cache reads C, cache writes W, and total output O. Where provider input I includes both cache categories, U = I - C - W. Verify the actual CLI field semantics before implementing that mapping; preserve raw fields and mapping version. Reject negative/inconsistent counts. Cache writes replace the ordinary rate for those tokens, not an additive charge (https://developers.openai.com/api/docs/guides/prompt-caching).

`attempt USD = (U × input_rate + C × cached_rate + W × cache_write_rate + O × output_rate) / 1,000,000`.

Reasoning tokens are a displayed breakdown when reported; do not add them again if already included in total output. Missing cache categories or ambiguous token semantics cannot silently become zero. Return null for an exact point estimate with an explicit missing-field reason; optionally report clearly labelled bounds when totals and documented semantics support them. Missing usage on one attempt makes the complete total unknown: preserve the known subtotal and missing-attempt count. Sum failed and retried invocations as well as successes. A recorded replay incurs zero new provider calls while displaying the original run's attributed cost separately.

Report total cost, cost per attempted stage request, and total cost divided by successful stage requests (including failed-attempt spend in its numerator). A zero denominator yields null. Selection batches 12 questions; assessment batches the provider's selected subset. Neither count means one paid call per policy; do not assign measured per-policy cost. A per-1,000-snapshot projection uses complete observed pipeline costs including zero assessment cost for successful empty selections, with selection-failure cases reported separately and is labelled an extrapolation from the sample, not additional spend. No combined unlabeled total mixes Jev estimated spend and Codex hypothetical API cost. Optional cost ratios require complete compatible estimates and retain the differing bases.

## UI

Migrate the existing Replay and Compare views to the new workflow. Replay shows triggering-event time, original events, linked history, policy selection in each lane, and assessment outcomes. A policy view shows source clauses beside the structured record. A finding opens its evidence snapshot and policy, with source links. Compare separates selection, conditional assessment (including the common-selected view), and end-to-end metrics and shows latency/tokens per stage. Recorded playback requires no live calls.

Keep synthetic-data and recorded/live labels concise. No ingestion-status or human-review boilerplate in runtime policy records. Show source mapping without implying a live ingestion pipeline. Keep original run files untouched as archives. The new UI need not replay the retired schema; incompatible artifacts produce a clear unsupported-format response without conversion or deletion.

## Acceptance and exclusions

Acceptance: 12 policies loaded without per-policy detector code; four core policies have positive detection coverage and eight additional policies have relevant-compliant selection coverage; cross-session history and recipient isolation demonstrated; both adapters pass identical-input checks; every metric traces to saved answers and gold; replay produces stable findings; live call caps stop dispatch; no extra timing calls. Offline tests must not use providers.

Excluded: policy ingestion code, live enterprise connectors, model-generated memory, automatic identity inference, embeddings, production multi-tenancy, arbitrary policy hot-reload, automatic remediation, new investigation-generation work, and extra all-policy assessment runs.
