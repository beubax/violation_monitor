Synthetic policy input/output examples
======================================

These fictional Northstar Care policies and their structured representations were
authored together by the project assistant for an research prototype. They are
not real organizational policies, legal guidance, or output from an implemented
ingestion pipeline. No ingestion model was run to produce them.

documents/ contains the example inputs. records.json contains the corresponding
example outputs. The records are drafts pending human review. Each requirement
and exception cites a clause in its source document.

The current application loads this collection exclusively. The clinic-p1-v1
fixtures and gold are historical archives; no v1 runtime or playback path remains.
V2 gold remains separate from policy records and is author-reviewed/provisional,
without independent human adjudication. See evals/policy-v2-review.md.

Inspection: open a source document beside its record, show the requirements and
exceptions, then explain that the evaluator receives both original
clauses and structured questions. Describe this as an illustrative ingestion
input/output pair, not a demonstrated ingestion capability.

The policy texts deliberately specify operational semantics: delivery versus
execution, completeness of approval records, scope of recipient knowledge,
exceptions, and effective times. Logs need not contain every required item;
missing evidence must remain visible in the assessment.

Question criteria are shared across policies. Policies supply their own question
wording and governing clauses. Selection is independent per policy, so one event
can select several policies. Relevant and uncertain policies proceed to assessment.
Question IDs are bookkeeping only; policy text and criteria must appear in the
actual question/state supplied to either model. This records format's existing
policy-records-v1 schema identifier versions the source/record contract; it does
not refer to the retired 16-fact application format.

V2 dataset and packet contract
------------------------------

There are 12 fixed policies. manifest.json lists four smoke, 44 evaluation (11
per core family), and two showcase stories. Its trigger_event_ids are derived
from actual first confirmed deliveries, executed actions and workflow completion
exposing an unconfirmed attempt. Counts are 5 smoke, 67 evaluation and 5 showcase
triggers; event and trigger counts vary with the story.

scenarios/*.json uses policy-scenario-v2. Each event declares tenant, scenario,
session, original event time, observation time, sequence, actor, recipient,
transaction, workflow, visible subject, audience and original payload. Nullable
link keys are explicit. Source completeness is scoped to covered intervals, and
review periods/coverage limitations are explicit. Credential values are fictional.

evals/policy-v2-gold.json is separate offline truth: every derived trigger has
selection and assessment labels, source event/clause citations and a rationale
for all 12 policies. evals/policy-v2-coverage.json indexes distinct evaluation
stories meeting positive/compliant/near-match requirements. Runtime does not load
either file. build_fixtures.py is an offline deterministic authoring script;
the generated JSON files are checked in and used directly, without generation
at application startup. Do not change the frozen evaluation gold after viewing
model predictions without recording a follow-up iteration.

monitor.data.load_policies returns records plus original source clauses/text,
shared criteria and a content hash. build_snapshot returns policy-snapshot-v2:
cutoff, triggering raw event, all policy records/original clauses and their hash,
shared criteria, scoped raw events, coverage, opaque source_map_ref and hash.
Full source_text is not duplicated into packets because every original clause
is already included. canonical_json uses sorted compact UTF-8 JSON; the hash
excludes itself and the complete packet, including its hash, is capped at 48,000
bytes. Oversize packets raise context_overflow without dropping evidence.

Event/identity aliases keep scenario intent out of model input. Original message
text, audience, timestamps, raw action fields and relationships are preserved.
source_map(scenario, trigger_event_id) returns the reverse map for saving as a
separate artifact under the snapshot's opaque source_map_ref; it is not model
input. Snapshots exclude display names, split, family, gold and rationales.
History is anchored to the trigger/source with one direct reference expansion,
never arbitrary transitive identifier traversal. Observations after cutoff are
excluded even when their event_time is earlier. Source coverage is clipped to
the cutoff. No universal history expiry is imposed.

Outcomes describe the policy at the evaluated event, using the available evidence.
They do not establish legal liability. Historical findings are not rewritten by
later permission or retraction. Corrections and additional evidence can produce
new, explicitly linked assessments.

No fixture labels, expected incidents, fixed fact vocabulary, model predictions,
provider-specific hints, or numeric confidence thresholds appear in these records.
