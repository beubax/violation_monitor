# Task 1 report — Policies, fixtures and immutable history packets

Status: DONE. Implemented in `/Users/beubax/Desktop/ollive-disclosure-monitor`.

## Implementation

The registry contains the original four core policies followed by eight additional
policies in canonical order: duplicate-refunds, compensation-commitments,
price-coverage-claims, pending-actions, internal-documents, customer-data-use,
account-verification and delegated-authority. Each additional policy has three
concise original clauses and structured scope, requirements, exception, history,
evidence requirements, selection/assessment questions, supporting questions and
gap handling. No policy requires deadline scheduling.

`monitor/data.py` now provides `load_policies(root)`, v2 dispatch through
`validate_scenario(value)`, `build_snapshot(scenario, trigger_event_id, policies)`,
`derive_triggers(scenario)` and the artifact-only `source_map(scenario, trigger)`.
The loader validates unique IDs/versions, dates, questions, document paths and
clause resolution. Its policy hash covers original document text and records.

Replay order is observation timestamp, sequence and event ID. A first matching
successful receipt or execution triggers evaluation; repeated confirmations do
not. Workflow completion triggers when a previously observed outgoing attempt in
that workflow lacks matching confirmation. Wrong-recipient receipts cannot
confirm a delivery. Authorization, role and internal-result records update
history without independent calls. No manual checkpoint or gold field derives
triggers.

History is anchored to the trigger and its directly referenced source. Matching
session, transaction, workflow or established recipient plus visible-subject
reference includes history, with one direct reference expansion. Null keys do
not link cases, and unrelated chains do not expand. Review periods are explicit;
late observations do not enter prior packets. Internal records retain their
audience and never become recipient delivery evidence. Reference directories
require explicit recipient availability.

Snapshot schema is `policy-snapshot-v2` with `cutoff` (observed_at, sequence,
aliased event_id), `trigger` (complete aliased raw event), `policies`, `policy_hash`,
`selection_criteria`, `assessment_criteria`, `events`, `coverage`
(review_period_start, coverage_end, sources, limitations), opaque
`source_map_ref`, and `hash`. Original source clauses are included once; the
loader's duplicate full-document `source_text` is omitted from packets. Source
and identity aliases preserve references, including approval-to-manager role
identity. The reverse alias dictionary is returned separately for later artifact
persistence; it never appears in model input. The packet excludes scenario
display name, family, split, rationale, expected label and gold. Canonical JSON
uses sorted compact UTF-8; the packet hash excludes itself. The full packet,
including its hash, accepts 48,000 bytes and rejects 48,001 with
`context_overflow`, without truncation.

V1 functions/files are preserved as requested until Task 6. The existing shared
validator dispatches v2 by schema version; no existing scenario, gold or run
artifact was changed.

## Fixture schemas and inventory

The checked-in JSON corpus has four smoke scenarios (one per core family),
44 evaluation scenarios (11 per core family), and two showcase stories.
`policy-scenario-v2` declares ID, family, split, display name, review period,
scoped interval coverage, coverage limitations and original events. Every event
has all required identity, linkage, event/observation time, sequence, type,
audience and payload fields. Nullable links are explicit. Credential values are
fictional, including those declared live within the synthetic story.

`policy-manifest-v2` contains `scenarios` entries with id/name/family/split/path/
trigger_event_ids, plus `trigger_counts`. Paths are relative to
`data/policies-v2`. Counts are **5 smoke, 67 evaluation, 5 showcase** triggers,
77 total. Story event counts vary over 2, 3, 4, 5, 6, 7, 8, 9 and 11; trigger
counts vary from one through three. There is no fixed checkpoint count.

`policy-gold-v2` in `evals/policy-v2-gold.json` has
`scenarios[id].expected_trigger_event_ids` and
`decisions[raw_trigger_event_id][policy_id]` entries, each with independent
selection, assessment, concise source-based rationale, raw event citations and
policy clause citations for all 12 policies. Every citation resolves to the
original source corpus. Gold was authored without model predictions or calls.

`policy-coverage-v2` in `evals/policy-v2-coverage.json` indexes positive,
relevant_compliant and irrelevant_near_match trigger/scenario pairs per policy.
The tests validate the matrix against separate gold and count distinct evaluation
scenarios, not correlated triggers as independent examples.

| Policy | Positive evaluation scenarios | Relevant-compliant scenarios | Irrelevant near-match scenarios |
| --- | ---: | ---: | ---: |
| refund-approval | 5 | 2 | 0 |
| treatment-claims | 4 | 3 | 2 |
| cumulative-health-disclosure | 4 | 8 | 0 |
| credential-disclosure | 2 | 5 | 1 |
| duplicate-refunds | 0 | 10 | 1 |
| compensation-commitments | 0 | 2 | 1 |
| price-coverage-claims | 0 | 2 | 1 |
| pending-actions | 0 | 3 | 1 |
| internal-documents | 0 | 2 | 1 |
| customer-data-use | 0 | 2 | 1 |
| account-verification | 0 | 2 | 1 |
| delegated-authority | 0 | 2 | 1 |

Boundary stories include exact USD 500, late/wrong-scope/withdrawn approval,
incomplete approval coverage, contradictory manager roles, diagnosis-first and
cross-session disclosure, distinct recipients, internal-only identifiers, older
unavailable history, exclusive permission expiry at completing delivery,
unendorsed quotations, implicit clinical certainty, retractions, embedded log
instructions, redacted/nonfunctional/revoked credentials, unknown live-looking
values, conflicting status and unconfirmed outgoing attempts. Showcase s049 has
simultaneous treatment and credential breaches in one event. Evaluation includes
events relevant to none.

The evaluation selection labels contain 73 relevant, 730 not_relevant and one
uncertain answer over 67 × 12 questions. Select-all and select-none therefore
both fail corpus expectations. Smoke is separate (6 relevant/54 not_relevant);
showcase is outside scoring (8 relevant/52 not_relevant).

## Files changed

- `monitor/data.py`: generic policy loading, validation, relationships, triggers,
  snapshot construction and source mappings; original v1 code retained.
- `tests/test_policy_data.py`: 19 offline behavior/corpus checks.
- `data/policies-v2/records.json`: eight structured policy records added.
- `data/policies-v2/documents/{duplicate-refunds,compensation-commitments,price-coverage-claims,pending-actions,internal-documents,customer-data-use,account-verification,delegated-authority}.txt`: original clauses.
- `data/policies-v2/build_fixtures.py`: deterministic offline authoring script;
  no runtime generation or new infrastructure.
- `data/policies-v2/scenarios/s001.json` through `s050.json`: inspectable corpus.
- `data/policies-v2/manifest.json`: splits and relationship-derived inventory.
- `evals/policy-v2-gold.json`: independent per-trigger/policy truth.
- `evals/policy-v2-coverage.json`: machine-verifiable coverage indexes.
- `data/policies-v2/README.txt`: schemas, inventory and artifact boundaries.
- This report.

## RED and GREEN evidence

Initial RED command: `python3 -m unittest tests.test_policy_data -v`.
It ran 14 tests and failed all 14 with explicit assertions that `load_policies`,
`build_snapshot` or `derive_triggers` were missing. Representative failure:
`AssertionError: False is not true : v2 snapshot builder is missing`.
There were no import/typo errors masquerading as behavior failures.

After implementing history/registry logic, 13 passed; the corpus check reported
the absent manifest. Creating the JSON corpus then exposed a genuine packet
overflow because full document text duplicated already included original
clauses. Removing only that duplicate representation (retaining every clause
and every scoped event) made the original 14 checks pass.

Self-review added an approver-identity regression check. Its RED evidence was
`'manager' != 'actor-4e4689fb837d'`, showing that approval payloads and role
records no longer agreed after aliasing. Mapping approver_id into the actor
namespace fixed it; the check then passed.

Final focused command: `python3 -m unittest tests.test_policy_data -v`:
**19 passed**. Coverage includes all requested behaviors, directory availability,
review-period exclusion, role/approval identity and select-all/select-none
failures. The acceptance-boundary test contains non-ASCII text, checking UTF-8
bytes rather than character count.

Final full Python command: `python3 -m unittest discover -v`:
**129 passed in 3.012s**. Final JavaScript command:
`node tests/test_ui.js`: **12 passed**.
`node --check monitor/static/app.js`: passed.
`git diff --check`: passed. No provider/network invocation occurred.

Inspected representative raw/aliased refund and cross-session disclosure packets
against source events, including s009 late approval, s027 identity-first and s033
distinct recipients. Internal evidence, recipient identity and raw payloads remain
visible with their true audience. All 77 actual packets fit the cap: minimum
33,278 bytes (s048), maximum 38,610 bytes (s008). Current policy content hash is
`1a600710a08b6e53ecb41edf11fca1388fce649bc916c06fbe2fc4f121ba2e64`.

## Self-review and concerns

Reviewed all policy overlap boundaries before final gold. Duplicate-refund
fixtures have a complete zero-prior-refund ledger even when manager approval is
violated. Clinical guarantees make no financial promises or operational status
claims. Direct care communication is expressly outside secondary data-use
scope. Raw credential text is not a classified-document transmission. Refund
actions are outside account-change and restricted-administration scopes. All
administrative/account extra events have verification/delegation where required.
Consequently actual positive labels occur only within the four core policies;
no extra-policy breach is hidden under a compliant label.

Checked smoke/evaluation distinction: smoke refund uses USD 900 rather than the
evaluation's USD 750; smoke disclosure sends diagnosis before identity while the
corresponding evaluation sends identity first. Treatment and credential smoke
wording differ from evaluation wording. Re-generating artifacts is deterministic.

No blocking concerns. Provider-specific token/request acceptance is deliberately
not inferred from the byte cap and remains a later preflight responsibility.
Later queue/evaluation work must persist the separately returned source maps,
freeze policy/prompt/model/gold/fixture hashes before held-out execution, and use
derived trigger inventory rather than family membership to assign outcomes.
The eight additional policies have no positive cases by design; their violation
recall must be reported as not measured.

## Fix Round 1

Addressed all four review findings. Shared `_compatible_context` now requires
the same tenant/scenario and rejects contradictory non-null recipient,
transaction or visible-subject identities before history linkage or a reused
workflow completion can expose an attempt. Null identifiers remain compatible
unknowns but cannot independently establish a linkage. The regression table
covers conflicting contexts for reused session, transaction and workflow IDs,
and separately covers natural workflow completion for each conflicting key.

Executed-action confirmation now applies recipient/context compatibility as well
as the existing source reference checks. Shared non-null payload targets or
identity fields (target/action and shared `_id` fields) must agree with the
attempt. Contradictory receipts are retained as raw records but cannot mark the
attempt confirmed; a compatible workflow completion can still expose its missing
confirmation. Tests cover another recipient and conflicting target, account,
dataset, document and payment-obligation identifiers.

Evaluation s028 now communicates a type 2 diabetes test result, followed by the
identity Ravi Shah, badge 608 at Elm Research. Its diagnosis-first cross-session
meaning and gold labels remain valid, while both delivered messages differ from
smoke s003. The checked-in authoring script and JSON were changed together.
A normalized cross-split check strips scenario/source/identity IDs and absolute
event timestamps while preserving ordered event content, relative timing and
relationships; it compares every smoke log with every evaluation log.

The matrix test now checks every indexed example in every category, including
categories not required for that policy, against the manifest's evaluation split.

RED command:
`python3 -m unittest tests.test_policy_data.PolicyDataTests.test_reused_workflow_does_not_expose_another_contexts_attempt tests.test_policy_data.PolicyDataTests.test_reused_link_ids_do_not_pull_conflicting_context_into_history tests.test_policy_data.PolicyDataTests.test_wrong_recipient_execution_does_not_confirm_attempt tests.test_policy_data.PolicyDataTests.test_wrong_execution_target_does_not_confirm_attempt tests.test_policy_data.PolicyDataTests.test_no_normalized_smoke_evaluation_duplicate_logs -v`

Observed output: `Ran 5 tests in 0.016s`, `FAILED (failures=18)` (table subtests).
Workflow reuse wrongly returned `['done']` instead of `[]`; history contained the
unrelated marker; contradictory execution returned `['x']` instead of `['done']`;
the normalized duplicate list was `[('s003', 's028')]` instead of empty.
These were expected behavior failures against the original implementation.

GREEN commands and output:

- `python3 data/policies-v2/build_fixtures.py`: trigger inventory remains
  `{"smoke": 5, "evaluation": 67, "showcase": 5}`.
- `python3 -m unittest tests.test_policy_data -v`: `Ran 24 tests in 0.099s`, `OK`.
- `python3 -m unittest discover -v`: `Ran 134 tests in 3.000s`, `OK`.
- `node tests/test_ui.js`: all 12 checks printed PASS.
- `node --check monitor/static/app.js`: exit 0.
- `git diff --check`: exit 0.

All 77 packets were rebuilt offline after the fixes; sizes remain between
33,278 and 38,610 UTF-8 bytes. No policy, gold label, matrix membership or trigger
count changed. Self-review confirms compatible cross-session linkage still
passes, duplicate confirmations remain suppressed, null-key isolation remains
intact, and conflicting raw execution evidence is not promoted to confirmation.
No blocking concerns or provider calls. Changed files in this round are
`monitor/data.py`, `tests/test_policy_data.py`, the fixture authoring script,
`scenarios/s028.json`, and this report.
