# Trace Examiner

A research experiment testing whether QLoRA SFT improves policy-violation detection over an instruction-model baseline. The first version uses PolicyGuardBench and trains Qwen3-4B-Instruct-2507 on Modal.

Start with [the design and implementation specification](SPEC.md).

The [implementation plan](PLAN.md) covers data, training, offline batch evaluation, and W&B experiment tracking through bounded Modal GPU jobs, including execution gates and persistent checkpoints. V1 does not require an API. A vLLM deployment is a later serving experiment, subject to scoring-parity and capacity checks.

## Current status

Implementation in progress. No training data has been downloaded, models trained, or infrastructure provisioned. Public metadata checks and local code/test development do not establish experiment results.

## First-version deliverables

- A reproducible dataset audit and leakage-aware split manifest.
- A zero-shot baseline and a fine-tuned binary policy-violation detector.
- A held-out evaluation report covering detection quality, calibration, batch-inference performance, and compute cost.
- A separate human-reviewed full-trace evaluation collection, targeting 200 cases; evidence generation is evaluated separately from binary detection.
- W&B training charts and linked evaluation runs, backed by durable local metrics and checkpoint records; no raw traces or secrets uploaded to tracking.

Training step-level attribution or explanations, live intervention, and additional public datasets remain later extensions. No paid job launches without explicit approval of its hardware, timeout, and estimated cost.
