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

## Shared prompts and scoring

`policy_trace_monitor.prompts` is the serialization contract for baseline, SFT and evaluation. `build_messages` includes only policy, trajectory and optional domain; annotations, provenance and source labels never enter the prompt. Evidence is a JSON object whose literal `<` and `>` characters become `\u003c` and `\u003e`. JSON decoding recovers the exact field text, while embedded chat-control tokens cannot terminate a role. The fixed evaluator instructions define the fields as evidence; escaping prevents structural role injection but does not establish model robustness against adversarial instructions.

`load_tokenizer()` loads only locally cached assets at the immutable Qwen revision in `configs/train.json`; `load_tokenizer(local_files_only=False)` explicitly permits downloading the small public tokenizer assets, without model weights. `PROMPT_VERSION` and `PROMPT_FINGERPRINT` bind the instructions, serialization, pinned model/template, labels and termination boundary for downstream run manifests. `encode_pair` checks an exact prompt token prefix, masks prompt positions with `-100`, and supervises the exact answer plus `<|im_end|>`. It excludes the template's post-EOS newline and rejects overlength inputs without truncation. The trainer must also disable TRL truncation (`max_length=None`) after this shared validation.

`score_labels` performs actual teacher-forced model forwards for both exact label completions, including EOS. It returns example IDs, summed conditional `log_probabilities`, `completion_token_counts`, raw `score = logP(violation) - logP(no_violation)`, and two-candidate normalized `probability_violation`. Summed likelihood depends on the tokenizer and unequal label lengths; no length normalization or generated explanation is used. Two-candidate probability is not the model's total probability over all possible outputs. `fit_calibration` fits an actual regularized logistic regression on validation-only raw scores (`C=1`); `apply_calibration` uses stable sigmoid arithmetic and clips probabilities to `[1e-7, 1-1e-7]`. Single-class data is rejected. Calibration is separate from training configuration; evaluation owns validation/test split isolation.

The default install remains lightweight. Optional dependencies and all their transitive versions are locked:

```bash
uv sync --locked --extra tokenizer --extra scoring
uv run --extra tokenizer python -c 'from policy_trace_monitor.prompts import load_tokenizer; load_tokenizer(local_files_only=False)'
TRACE_EXAMINER_TOKENIZER_TESTS=1 uv run --extra tokenizer --extra scoring pytest tests/test_prompts.py tests/test_scoring.py -q -rs
```

Tokenizer tests use the actual pinned Qwen tokenizer. Without that opt-in, they skip visibly; calibration solver tests require the scoring extra. The GPU-marked scoring test additionally requires `TRACE_EXAMINER_GPU_TESTS=1`, approved CUDA hardware and locally cached actual Qwen weights. These checks never use replacement tokenizers or models. CPU checks are not a GPU smoke result. `validate_training_identity` rejects unresolved dataset identity, unpinned model revisions, changed prompt fingerprints and invalid context limits. The default dataset fingerprint remains null until approved prepared artifacts exist, and dataset readiness gates remain unresolved.

## First-version deliverables

- A reproducible dataset audit and leakage-aware split manifest.
- A zero-shot baseline and a fine-tuned binary policy-violation detector.
- A held-out evaluation report covering detection quality, calibration, batch-inference performance, and compute cost.
- A separate human-reviewed full-trace evaluation collection, targeting 200 cases; evidence generation is evaluated separately from binary detection.
- W&B training charts and linked evaluation runs, backed by durable local metrics and checkpoint records; no raw traces or secrets uploaded to tracking.

Training step-level attribution or explanations, live intervention, and additional public datasets remain later extensions. No paid job launches without explicit approval of its hardware, timeout, and estimated cost.
