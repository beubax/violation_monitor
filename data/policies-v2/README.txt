Synthetic policy input/output examples
======================================

These fictional Northstar Care policies and their structured representations were
authored together by the project assistant for an interview prototype. They are
not real organizational policies, legal guidance, or output from an implemented
ingestion pipeline. No ingestion model was run to produce them.

documents/ contains the example inputs. records.json contains the corresponding
example outputs. The records are drafts pending human review. Each requirement
and exception cites a clause in its source document.

This collection is separate from the existing clinic-p1-v1 fixtures and runtime.
The existing application does not load these records yet. They define the
proposed policy-driven comparison; they do not replace the old benchmark gold.

Demo: open a source document beside its record, show the requirements and
exceptions, then explain that the proposed evaluator receives both original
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
actual question/state supplied to either model.

Outcomes describe the policy at the evaluated event, using the available evidence.
They do not establish legal liability. Historical findings are not rewritten by
later permission or retraction. Corrections and additional evidence can produce
new, explicitly linked assessments.

No fixture labels, expected incidents, fixed fact vocabulary, model predictions,
provider-specific hints, or numeric confidence thresholds appear in these records.
