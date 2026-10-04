# Policy monitor

A local synthetic comparison of Jev and Codex: each model selects from 12 fictional policies, then assesses only its own relevant or uncertain selections against the same raw event history. Python controls history visibility, durable jobs, validation and scoring; there is no fixed fact vocabulary or policy-specific violation formula.

Live calls are disabled by default. There are no measured v2 model-performance results in this handoff. Gold is **author-reviewed/provisional**, with no independent human adjudication; provenance is in `evals/policy-v2-protocol.json` and [the review notes](evals/policy-v2-review.md). Old runs remain [legacy archives](LEGACY.md), unsupported by the new runtime.

## Setup and offline checks

Use Python 3.11+ and Node for UI tests. Run one local server worker.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -v
node tests/test_policy_ui.js
node --check monitor/static/app.js
.venv/bin/python -m uvicorn monitor.app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Policies are inspectable without a run or credentials. Replay opens saved v2 runs; GET, refresh, stepping and animation make no calls. Findings open available raw evidence and policy clauses without narrative generation. [DEMO.md](DEMO.md) gives exact event stories and presentation limits.

## Dry-run, scoring and replay

These plans read fixtures and build every packet without credentials or provider transport:

```sh
python3 -m monitor.evaluate plan --split smoke
python3 -m monitor.evaluate plan --split evaluation
python3 -m monitor.evaluate plan --split showcase
python3 -m monitor.evaluate score --run runs/YOUR_V2_RUN
```

`score` uses the run's frozen gold and policy registry (`policies.json`), validates manifest hashes and the schedule's source-map binding to each snapshot, and checks saved answers, invocation provenance, findings and their visible history. End-to-end credit requires a persisted finding; missing or inconsistent findings are artifact errors. It never dispatches or reads mutable fixture/policy sources. New runs include schedule and rate-card hashes; older incomplete v2 artifacts without these frozen inputs cannot be rescored and are left untouched. CLI commands are `plan`, `run`, `score`; obsolete oracle/dev/test/timing commands are retired. Commands report JSON; invalid inputs exit 2, and incomplete executions exit 1. Outputs must use a new directory.

For an offline UI plumbing sample, run this from the repository with a fresh output path:

```sh
python3 - <<'PY'
import copy
from pathlib import Path
from monitor.evaluate import _read, run_evaluation
protocol = copy.deepcopy(_read(Path('evals/policy-v2-protocol.json')))
protocol['execution'].update(mode='mock', live_authorized=False, call_cap=20)
run_evaluation(protocol, 'showcase', Path('runs/v2-mock-showcase'))
PY
```

This built-in mock selects no policies. It demonstrates packets, empty-selection states and routing misses, not positive findings or model accuracy. It cannot be used as a recorded real-provider source. Tests exercise positive findings with explicitly synthetic responses; no real v2 recording is claimed here.

For a real recorded replay, open an existing supported v2 run, choose its scenario, and use **Explicitly execute a new run → Recorded real results**, selecting that source run. Exact current fixture/policy/question/request hashes and original live invocation provenance are required. The UI copies the original cost attribution separately; the replay makes zero new provider calls. Failed, missing, mock, altered or incompatible sources are refused. Merely opening a saved run does not create a replay job.

## Policy input and evidence

In Policies, inspect `documents/refund-approval.txt` beside its record from `data/policies-v2/records.json`. REF-2 requires a verified manager's prior transaction-scoped approval for a refund above USD 500; the structured `requirements` cites REF-2, the USD 500 exception cites REF-3, and `evidence_requirements` names execution, scope, ordering and completeness. Both the original clauses and record enter model requests. `supporting_questions` are explanatory scaffolding, with no extra calls or scored answers. This is authored source/record correspondence, not an ingestion-service demonstration.

Events retain original payloads, timestamps, audience and explicit tenant/scenario/session/transaction/workflow/recipient/visible-subject IDs. Observed time, sequence and ID establish replay order. First matching delivery/execution confirmations trigger evaluation; workflow completion exposes an unconfirmed outgoing attempt as a gap. Approvals, roles and internal results only update history. Missing IDs never link cases; internal access does not imply recipient knowledge. Review periods are scenario-specific, with explicit coverage limitations and no universal expiry.

One immutable shared snapshot includes all 12 policies for selection. Each lane independently proceeds with its selected subset; failures and empty selection stay distinct. Successful findings require both selection and `violation_supported` assessment. Later messages can add assessments but cannot rewrite a finding's original evidence. Replay reveals a finding at its triggering snapshot, never before it.

## Dataset, measurements and limits

| Split | Scenarios | Derived triggers T | Calls per provider | Calls across both |
|---|---:|---:|---:|---:|
| Smoke | 4 | 5 | 5–10 | 10–20 |
| Evaluation | 44 | 67 | 67–134 | 134–268 |
| Showcase, outside scoring | 2 | 5 | 5–10 | 10–20 |

A complete lane uses T selection calls plus A conditional assessment calls, 0 ≤ A ≤ T. Failures/budget stops can lower counts. No warm-up, repeated timing, deadline scheduler or extra all-policy assessment experiment is scheduled. Scenario and trigger lengths vary.

All 12 policies have selection coverage. Violation-positive detection is measured only for refund approval, treatment claims, cumulative health disclosure and credential disclosure. The other eight have relevant-compliant examples and irrelevant near-matches, with violation recall **not measured**. Conditional assessment uses each model's selected gold-relevant policies; the common-selected paired view still has possibly different co-batched policy context. End-to-end scoring separates routing misses, assessment misses and unresolved execution gaps. Gold-uncertain applicability is separate. Correlated triggers are not independent trials.

The largest current snapshot is 38,610 UTF-8 bytes; the largest serialized selection model packet is 37,516, below the 48,000-byte cap. Largest selection DecisionRequest/Jev HTTP body/Codex stdin are 50,460/50,510/50,546 bytes. A hypothetical all-12 assessment at that trigger is 55,332/55,381/55,418 bytes; actual assessment uses only each lane's selections. Codex schema files add 1,592 selection or 2,144 all-policy assessment bytes. These are bytes, not token guarantees; CLI-added instructions are not included. Provider context limits and configured model availability still require preflight before live execution.

The read-only [pilot proposal](evals/policy-v2-pilot-manifest.json) covers `s001-e05`, at most four calls: one selection per provider and each provider's conditional assessment. Authorization remains false and the metered cap zero; it has not run. A dollar budget proposal waits for authorized v2 pilot measurements, including allowance before/after where available. Old token estimates do not transfer.

Jev remains `jev-1.13.0`; Codex remains `gpt-5.6-sol`, high effort. One global worker, 180-second attempt timeout and zero automatic retries are fixed in the protocol. Explicit live authorization, call cap and metered-cost cap are required. Provider limits stop that lane; unknown Jev metered usage stops further paid calls. Credentials stay in the environment; requests/artifacts redact keys. Codex uses isolated cwd, ChatGPT login, read-only/ephemeral execution and disabled tools, discovered skills, plugins and user configuration. No secrets are sent through model questions.

Cost labels have different meanings: Jev `estimated_api_spend` uses reported usage and a dated rate card, not an invoice; Codex `api_equivalent_estimate` is hypothetical API pricing of CLI workload, not a subscription charge. Subscription dollars remain null. Unknown cache/category semantics keep exact cost null with a known subtotal and missing-attempt counts. Costs include failed attempts, never invent measured per-policy cost, and are shown by stage/snapshot/run alongside original latency and raw usage. Verify rate cards before live freezing.

Successful request latency sums measured provider-attempt durations across explicit retries, including earlier failed work. Failed-attempt durations are also reported separately; first-attempt latency comes from the original attempt. Pipeline latency sums that provider work and excludes idle time between manual resumes. Missing durations exclude a snapshot from complete latency samples (`latency_complete: false`). Interrupted reservations retain unknown usage/cost and keep scoring incomplete after resumption; interrupted live Jev work continues to block paid dispatch.

Supported API: `GET /api/policies`, `GET /api/scenarios`, `GET /api/runs`, `GET /api/runs/{id}?scenario_id=...`, and explicit `POST /api/runs`. Cross-origin browser writes are rejected. Restart interrupts abandoned jobs; retries require explicit resumption. This is a single-user localhost prototype, not a public service.
