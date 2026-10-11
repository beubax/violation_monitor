# TraceExaminer L4 inference benchmark results

The bounded experiment completed 32 of 51 planned conditions and 62 of 99 measured batches. All 110 measured generations and 16 cache-priming generations completed successfully. The four-sequence cap and the two-sequence output-heavy cases at 8k and 11k input remain unmeasured. The public deployment remains at one active sequence and 15,360 total context tokens.

[W&B experiment report](https://wandb.ai/efficient-dl/TraceExaminer/reports/TraceExaminer-training-quality-and-L4-inference--VmlldzoxODA5MTI3Nw==) contains the original training curves, validation comparisons, latest saved 24-scenario comparisons, inference charts, numeric batch table, and NVIDIA GPU sample table. GPU readings were collected on the L4; laptop system statistics were disabled during upload.

## Matched inference measurements

Rates below divide all successful output tokens by the sum of batch wall-clock intervals. A four-client burst uses one shared interval, not the sum of overlapping request times. Each complete profile spans approximately 1k, 4k, 8k, and 11k input tokens with two repetitions.

| Measurement | One sequence | Two sequences |
|---|---:|---:|
| Uncached output tokens per second | 27.60 | 25.25 |
| Four-client burst output tokens per second | 29.02 | 24.55 |
| Cached output tokens per second | 37.55 | 39.41 |
| Mean burst first-token time in seconds | 11.46 | 10.16 |
| Mean burst request latency in seconds | 16.45 | 23.46 |
| Peak sampled GPU memory in MiB | 18,535 | 18,555 |
| Engine initialization in seconds | 83.43 | 85.24 |

Two active sequences did not improve throughput on these workloads, although mean burst first-token time improved slightly. Keep the deployed one-sequence limit until the four-sequence comparison is measured. Two repetitions and variable generated output lengths do not establish a universal performance ranking.

Output-heavy requests required ten policy annotations rather than two. Observed output lengths ranged from 178 to 794 tokens across all measured requests. The 4,096-token allowance is not a demonstrated output length. The incomplete two-sequence output-heavy profile should not be averaged against the complete one-sequence profile without restricting both to matched input lengths.

## Quality results

The original matched PolicyGuardBench validation contains 5,526 examples per model. Default-threshold accuracy improved from 87.50% to 91.87%, a gain of 4.38 percentage points; macro F1 improved from 0.8721 to 0.9167. Separately selected operating-point accuracy was 84.15% versus 91.31%. Selection and calibration used validation data, so these are not untouched test scores. Evaluation used teacher-forced label scoring, not streaming inference.

The latest saved 24-scenario comparison contains 146 decisive scenario-policy pairs and six uncertain pairs. Base versus tuned conditional accuracy was 93.15% versus 95.17%, with coverage 100% versus 99.32%. Precision rose from 52.94% to 66.67%, while all-positive recall fell from 81.82% to 72.73%. Both Qwen models received zero credited localization findings despite valid JSON. These pipeline-level results include negative routing misses, a small synthetic gold set, and no human audit; they do not demonstrate production-quality trace annotation.

## Runtime and budget

The temporary Modal app reused the pinned vLLM 0.11.2 image, NF4 double-quantized Qwen3-4B-Instruct-2507, unmerged rank16 adapter, BF16 compute and KV cache, piecewise compilation, prefix caching, xgrammar, and 0.8 memory utilization. Input hashes matched across measured sequence settings. No model, serving configuration, public deployment, or existing scenario result was changed.

The job returned `partial_time_bound` after 1,413.57 seconds under the 1,500-second limit. Zero Modal containers remained after completion. The workspace gross metered cost increased by approximately USD0.45 at the subsequent check, within the USD1.50 reserve; provider billing may lag and workspace totals are not exact per-app attribution.

Timings exclude HTTP, TLS, and Modal routing. Cold measurements initialize a new engine against already-populated model and compiler caches; they are not completely uncached deployment cold starts. Cache resets precede uncached, burst, and output-heavy measurements. Priming is separate from measured cached batches. No eight-sequence, 32k-context, sustained-load, or full-output-length test was performed.

## Evidence and reproduction

Private numeric evidence is in `artifacts/private/concurrency-20261011-01/result.json`. Its publication receipt is `wandb-report-receipt.json` in the same directory. Durable cloud records are in the serving compile-cache volume under `concurrency-benchmarks/concurrency-20261011-01`.

The reporting client is isolated from the pinned training environment:

```sh
uv venv .venv-reporting --python .venv/bin/python
uv pip install --python .venv-reporting/bin/python -r reporting/requirements.txt
.venv-reporting/bin/python scripts/publish_report.py --help
.venv/bin/python scripts/modal_benchmark.py --help
.venv/bin/pytest -q
```

The launch script refuses existing result directories and performs no automatic retries. Do not rerun publication with a new receipt to duplicate this report. A further GPU attempt to complete the missing conditions requires approval beyond this attempt's time bound.

The implementation received author review and real GPU verification. Fresh Orca review was unavailable because the session had no authenticated Orca sender terminal. The W&B report was read back through its API; its visual browser layout was not inspected.
