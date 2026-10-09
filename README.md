# Trace Examiner

A research experiment testing whether QLoRA SFT improves policy-violation detection over an instruction-model baseline. The first version uses PolicyGuardBench and trains Qwen3-4B-Instruct-2507 on Modal.

Start with [the design and implementation specification](SPEC.md).

The [implementation plan](PLAN.md) covers data, training, offline batch evaluation, and W&B experiment tracking through bounded Modal GPU jobs, including execution gates and persistent checkpoints. V1 does not require an API. A vLLM deployment is a later serving experiment, subject to scoring-parity and capacity checks.

## Current status

Implementation in progress. No training data has been downloaded, models trained, or infrastructure provisioned. Public metadata checks and local code/test development do not establish experiment results.

## Local setup and preparation

Local data preparation is implemented and tested with constructed parser fixtures. [The data audit](reports/data-audit.md) records the inspected schema, source revision, and unresolved terms and evaluation gates.

Install [uv](https://docs.astral.sh/uv/), then run from this folder:

```bash
uv sync --locked
uv run pytest -q
uv run python -m policy_trace_monitor.data --config configs/data.json --output-dir artifacts/prepared
```

The default Python 3.12 installation contains no GPU libraries. The last command deliberately fails with `usage_approval_required` until applicable source terms have been verified and an approval basis recorded in `usage_approval`. It performs no network acquisition. GPU dependencies and Modal execution are handled separately.

After approval, provide immutable UTF-8 JSONL containing the upstream `instruction`, `input`, and `output` fields. Retain the original source files separately. When converting the published JSON files, add `source_row_id` as `train:<zero-based-index>` or `test:<zero-based-index>`; this preserves published split membership. Paths in the config resolve relative to its directory. `source_revision` must be an immutable 40-character repository revision; seed defaults to 42. Inputs without a source pointer receive `local:<line-index>` and cannot support published-split comparisons.

Preparation refuses a nonempty output directory. It preserves action arguments, numbers, and whitespace, normalizing newline encoding only. Unsupported labels, malformed rows, and conflicting duplicate labels are quarantined by pointer and reason without copying raw text into logs. Exact duplicate pairs retain all source pointers. Original published membership is saved separately under `published/`; the main partitions group identical action-summary text independently of policy and domain, target 70/15/15 by group, and require both labels in all partitions.

Artifacts are `train.jsonl`, `validation.jsonl`, `test.jsonl`, `quarantine.jsonl`, `split_manifest.json`, and `audit.json`. Manifests record immutable input/config/output hashes, source revision, seed, counts, label balance, grouping, exclusions, and checked intersections. stdout contains small structured TOON results or error codes; it never prints raw examples. JSON/JSONL artifacts remain local and ignored by Git.

Exact action-summary isolation does not prove isolation of augmented or otherwise transformed versions of an underlying run. The manifest remains `training_ready: false` until a reviewed variant mapping, a stratified human audit, and lengths measured with the actual pinned model tokenizer establish eligibility. Character counts or fixture tests are not token measurements or evaluation results.

## First-version deliverables

- A reproducible dataset audit and leakage-aware split manifest.
- A zero-shot baseline and a fine-tuned binary policy-violation detector.
- A held-out evaluation report covering detection quality, calibration, batch-inference performance, and compute cost.
- A separate human-reviewed full-trace evaluation collection, targeting 200 cases; evidence generation is evaluated separately from binary detection.
- W&B training charts and linked evaluation runs, backed by durable local metrics and checkpoint records; no raw traces or secrets uploaded to tracking.

Training step-level attribution or explanations, live intervention, and additional public datasets remain later extensions. No paid job launches without explicit approval of its hardware, timeout, and estimated cost.
