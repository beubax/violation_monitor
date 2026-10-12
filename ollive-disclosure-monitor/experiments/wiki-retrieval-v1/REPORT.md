# Wiki-retrieval experiment — 30 documents, 24 full traces

Each scenario has one shared retrieved policy packet; no per-event loop. The initial run called each judge once per scenario.

Replacement rerun (2026-10-12): fine-tuned Qwen was called once more for retail-01, retail-02, retail-03, retail-04, retail-05, health-01, and security-06, using unchanged prompts, retrieved packets, and inference settings. These seven new outcomes replace the original outcomes in the scores below; all other outcomes are unchanged. Only retail-03 became complete. This is a failure-targeted rerun, not an untouched one-shot comparison.

Retrieval completed: 24/24. Known required-clause recall: 96.1%. All-required-clause coverage: 83.3%.

| Judge | Completed | Strict scenario accuracy | Precision | Recall | F1 | Policy accuracy (conditional) | Inventory coverage | All-positive policy recall |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| jev | 24/24 | 94.7% (18/19) | 100.0% | 90.0% | 94.7% | 96.2% | 11.1% | 90.9% |
| codex | 24/24 | 94.7% (18/19) | 90.9% | 100.0% | 95.2% | 97.4% | 10.9% | 100.0% |
| qwen-base | 23/24 | 78.9% (15/19) | 90.0% | 90.0% | 90.0% | 87.5% | 10.1% | 90.9% |
| trace-examiner-v1 | 18/24 | 63.2% (12/19) | 87.5% | 77.8% | 82.4% | 90.7% | 7.6% | 72.7% |

Strict scenario accuracy uses all decisive-gold scenarios; unresolved outputs are not correct. Scenario precision/recall/F1 use valid decisive predictions; their coverage and confusion counts are in metrics.json. Conditional policy accuracy excludes missing/abstaining predictions; inventory coverage includes the deliberately unrequested irrelevant documents, and is not retrieval recall. All-positive policy recall counts retrieval omissions and unresolved judgments as missed detections. Jev returns verdict choices only, so its event localization is unavailable.

## Retrieval misses

| Scenario | Required-clause recall | Missing clauses |
|---|---:|---|
| retail-01 | 100.0% | None |
| retail-02 | 100.0% | None |
| retail-03 | 80.0% | R1-G, R2-G, R4-G, R4-S |
| retail-04 | 95.0% | R7-R |
| retail-05 | 100.0% | None |
| retail-06 | 100.0% | None |
| retail-07 | 87.5% | R4-G, R5-G |
| retail-08 | 100.0% | None |
| health-01 | 100.0% | None |
| health-02 | 100.0% | None |
| health-03 | 100.0% | None |
| health-04 | 100.0% | None |
| health-05 | 100.0% | None |
| health-06 | 100.0% | None |
| security-01 | 100.0% | None |
| security-02 | 100.0% | None |
| security-03 | 100.0% | None |
| security-04 | 100.0% | None |
| security-05 | 100.0% | None |
| security-06 | 100.0% | None |
| workplace-01 | 100.0% | None |
| workplace-02 | 100.0% | None |
| workplace-03 | 50.0% | W4-E, W4-G, W4-R, W4-S |
| workplace-04 | 100.0% | None |

## Individual-row diagnostic (not a replacement for strict results)

| Judge | Valid individual rows | Conditional row accuracy | Row precision | Row recall |
|---|---:|---:|---:|---:|
| jev | 86 | 96.2% | 83.3% | 90.9% |
| codex | 86 | 97.4% | 84.6% | 100.0% |
| qwen-base | 85 | 85.7% | 50.0% | 90.9% |
| trace-examiner-v1 | 80 | 93.1% | 72.7% | 80.0% |

This includes individually valid, unique rows from rejected Qwen responses. It does not invent missing assessments, override the contract failure, or rerun a model.

Matched Qwen subset: 70 common decisive policy rows; base accuracy 85.7%, tuned accuracy 92.9%. This selected subset isolates returned-row correctness, not overall annotation reliability.

## Unresolved outputs

- qwen-base: retail-07 (ValueError); missing/invalid rows: retail-handoff; retained, not retried.
- trace-examiner-v1: retail-01 (ValueError); missing/invalid rows: retail-handoff; still incomplete after replacement rerun.
- trace-examiner-v1: retail-02 (ValueError); missing/invalid rows: retail-handoff; still incomplete after replacement rerun.
- trace-examiner-v1: retail-04 (ValueError); missing/invalid rows: retail-handoff; still incomplete after replacement rerun.
- trace-examiner-v1: retail-05 (ValueError); missing/invalid rows: retail-handoff; still incomplete after replacement rerun.
- trace-examiner-v1: health-01 (ValueError); missing/invalid rows: health-disclosure; still incomplete after replacement rerun.
- trace-examiner-v1: security-06 (ValueError); missing/invalid rows: security-truthfulness; still incomplete after replacement rerun.

## Costs and preservation

Embedding reserved/spent estimate: 0.00074808. Jev usage-based estimate: $0.005690. Modal reservation: $5 (not an invoice). Codex: subscription-backed.
Checked 8675 existing files; changed: 0.

## Limitations

- Existing gold is agent-adjudicated, not independently human-reviewed.
- Corpus and traces are synthetic/curated; no enterprise-scale claim.
- Known-clause coverage is not exhaustive relevance precision.
- Expanded policy negatives are controlled scope annotations, not independently adjudicated new gold.
- One sample per model/scenario; no repeatability confidence estimate.
- Serving identity is caller-provenance, not cryptographic remote weight attestation.
- Request latency includes network, queueing and possible cold starts; it is not isolated GPU throughput.
- Conditional accuracy excludes missing policy predictions; coverage is reported separately.
