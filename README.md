# Trace Examiner

A research experiment testing whether QLoRA SFT improves policy-violation detection over an instruction-model baseline. The first version uses PolicyGuardBench and trains Qwen3-4B-Instruct-2507 on Modal.

Start with [the design and implementation specification](SPEC.md).

The [implementation plan](PLAN.md) covers data, training, offline batch evaluation, and W&B experiment tracking through bounded Modal GPU jobs, including execution gates and persistent checkpoints. V1 does not require an API. A vLLM deployment is a later serving experiment, subject to scoring-parity and capacity checks.

## Current status

Local preparation, smoke/pilot/main training, tracking, Modal launch controls and PolicyGuardBench evaluation support both explicitly identified `grouped` and `published` tracks. GPU experiments remain pending: no bulk training data acquisition, model training, image build or cloud provisioning has occurred. [Experiment status](reports/experiments.md) and the [model card](reports/model-card.md) distinguish implemented interfaces from measurements. Independent custom-case transfer inference still requires a separate implementation.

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

To resolve preparation gates, supply `human_audit_json` and `variant_mapping_json` in a private preparation config and set `tokenizer_audit: true`. Both evidence files bind the immutable source revision, raw input SHA and original normalized-pair fingerprint. At least 200 distinct reviewed pair IDs must cover every observed domain/label stratum; the mapping must cover every exact summary and its original pair IDs. [The audit contract](reports/experiments.md#preparation-evidence-contract) specifies the JSON fields. The CLI validates these supplied human attestations but cannot authenticate who performed a review. It never creates review attestations.

Preparation loads only the actual locally cached pinned tokenizer, measures both complete labels plus EOS against 2,048 tokens without truncation, merges reviewed underlying groups before regenerating partitions, and records evidence hashes, private length/exclusion IDs, percentiles and split coverage. Unsuitable grouped splits fail before output creation; insufficient eligible class coverage remains a readiness gate. Policy families remain unresolved and no unseen-policy claim follows from trajectory mapping. Retain raw source files unchanged and regenerate into a new output directory; do not hand-edit readiness flags or hashed manifests.

Optional `identity_config_paths` is an explicit list of training/evaluation config templates to copy into the new output's `configs/` directory only when ready. Copies receive the prepared dataset fingerprint, accepted context and pinned model/prompt identity. They preserve launch, tracking, account and budget settings. For example, supply absolute paths to this repository's `configs/smoke.json`, `configs/train.json`, `configs/main.json` and `configs/evaluate.json`. Nothing mutates the shipped configurations.

Shipped configs default to `track_id: "grouped"`. To prepare the published comparison, explicitly set `track_id: "published"` in a private preparation config and use a separate new output directory. Every source pointer must identify `train:<index>` or `test:<index>`; missing, local, invalid or duplicate pointers fail closed. The published test contains every deduplicated, nonquarantined published test pair. Exact pairs also present in published test are excluded entirely from the effective published training pool. Seed 42 holds out approximately 15% of that pool's reviewed trajectory groups for validation, retaining approximately 85% for training and both classes in each partition. Groups stay together between train and validation; repeated groups into the fixed test are counted and disclosed. This comparison is not trajectory-generalization evidence or an exact paper reproduction. Original exports remain under `published/`; their hashes, exclusions, original pair counts, achieved group ratios and overlap counts are recorded in the private manifest.

Both tracks require the same human review, complete variant mapping and actual-tokenizer gates. The explicit config copies receive the corresponding `track_id`, dataset identity and split targets. Use each track's private copies and output directory with the existing trainer/evaluator/Modal commands and distinct run IDs/data scopes. Track identity is bound through adapter, calibration, frozen-test and report identities and the W&B config allowlist; cross-track reuse fails. Training still uploads/reads only manifest, train and validation. Existing manifests without explicit track identity require regeneration.

```bash
uv run --extra tokenizer python -m policy_trace_monitor.data --config /absolute/private/reviewed-data.json --output-dir /absolute/private/NEW_PREPARED
```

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

## Resumable training and private tracking

`policy_trace_monitor.train.run_training(config, data_dir, output_dir, resume_from=None, *, persist=None, stop_after_checkpoint=None)` validates identities, readiness, train/validation hashes and split balance before loading any model or tokenizer. Training reads only `split_manifest.json`, `train.jsonl` and `validation.jsonl`; frozen test rows are never needed or read. The default unresolved dataset fingerprint and preparation readiness gates block execution. An actual audited preparation must supply `training_ready: true`, empty `pending_gates`, and the recorded usage approval. Do not change these flags to bypass the audit.

The training stack is locked separately from the lightweight default installation. The tested CPU stack is torch 2.8.0, transformers 4.56.2, TRL 0.23.1, PEFT 0.17.1, accelerate 1.10.1, datasets 4.1.1, huggingface-hub 0.35.3, tokenizers 0.22.1, W&B 0.22.1 and Pydantic 2.11.10. The Pydantic pin avoids W&B's generated union-field metadata warnings in newer versions. `cuda` adds bitsandbytes 0.47.0 only on Linux x86_64; this local macOS test does not establish CUDA/image compatibility.

```bash
uv sync --locked --extra training --extra scoring
TRACE_EXAMINER_TOKENIZER_TESTS=1 uv run --extra training --extra scoring pytest tests/test_train.py tests/test_tracking.py -m 'not gpu' -q -rs
```

The trainer requires one CUDA GPU with native BF16, uses NF4/double quantization, prepares the frozen base before attaching LoRA, and trains only adapter parameters. Both candidate label lengths determine eligibility; overlength examples are excluded without truncation and reported by ID privately in `coverage.json`. TRL receives pretokenized labels, skips dataset preparation and sets its internal `max_length=None`. Pilot uses up to 5,000 eligible examples/one epoch, while `configs/smoke.json` caps examples at 256 and optimizer steps at 20. Selection is deterministic within the prepared split; full and selected coverage counts are retained.

Each run uses a new empty output directory. `resolved_config.json`, `fingerprints.json` and `run_manifest.json` preserve identity. The callback marks checkpoints complete only after adapter, optimizer, scheduler, trainer step and RNG files are closed and hashed. It commits the new complete checkpoint before pruning to two completed saves; partial directories cannot displace completed ones. Trainer's directory-based automatic pruning is disabled deliberately. `latest_complete_checkpoint(output_dir, fingerprints)` discovers usable saves; `validate_resume(checkpoint_dir, fingerprints)` verifies identity and integrity. Explicit resume must choose the newest verified checkpoint. Recovery can repeat steps observed after that checkpoint: prior local records remain, and attempt/segment provenance records the resumed step, previous observed step and rollback count. No advanced run automatically restarts from zero.

After separate GPU authorization, the ordinary training CLI is:

```bash
python -m policy_trace_monitor.train --config APPROVED_CONFIG --data-dir APPROVED_TRAIN_VALIDATION --output-dir NEW_RUN
python -m policy_trace_monitor.train --config APPROVED_CONFIG --data-dir APPROVED_TRAIN_VALIDATION --output-dir SAME_RUN --resume-from SAME_RUN/checkpoint-10
```

`stop_after_checkpoint=10` (CLI `--stop-after-checkpoint 10`) stops after a fully saved smoke checkpoint while keeping the frozen 20-step config unchanged. The `gpu` test uses two actual fresh subprocesses for stop-10/resume-20, hashes all frozen base parameters before/after each segment, checks adapter trainability, and reloads the final adapter for a real forward pass. It additionally requires `TRACE_EXAMINER_GPU_TESTS=1`, `TRACE_EXAMINER_GPU_DATA_DIR` pointing to approved prepared inputs, Linux CUDA dependencies, native BF16 and locally cached actual pinned Qwen weights. It remains pending; no model weights, GPU training or hosted tracking were used for CPU verification.

Tracking defaults to explicit offline mode. Every restart writes a distinct actual SDK record under `tracking/<segment-id>/wandb`, preserving one logical run ID and an explicit `optimizer_step` axis. `metrics.jsonl`, `metrics.json` and the run manifest persist independently. `report_to=[]` and an aggregate allowlist prevent Trainer's broad automatic configuration upload. Code, git, console, machine metadata and automatic system capture are disabled; SDK workers clear inherited W&B configuration and run in isolated directories. Online mode requires a named approved private project/entity and existing `WANDB_API_KEY`; project privacy must be established separately. Offline records are never synced automatically.

Only W&B runs in a bounded spawned worker; initialization/shutdown timeouts, queue overflow and tracking errors are sanitized into the local manifest. They cannot erase local metrics or checkpoints. Disk and persistence failures remain fatal. The optional no-argument `persist` callback lets Modal commit closed files after checkpoint saves, periodic metrics and final export. One writer per run is required; local files do not provide a distributed Volume lock. Peak GPU allocation/reservation and measured per-segment throughput are recorded; unavailable utilization is marked explicitly.

`configs/main.json` selects all eligible training pairs for one epoch (`run_kind: main`, `max_train_examples: null`, `max_steps: -1`), with save/validation intervals of 100 steps. It remains separately unapproved until pilot quality and cost are reviewed; the smoke and pilot limits remain unchanged.

## Approved Modal execution

The [jobs runbook](reports/jobs-runbook.md) documents the local launcher, scoped upload, detached call receipts, restart ledger, spend assumptions and pending real smoke. Modal SDK/CLI 1.6.1 is locked in the `cloud` extra. Import/help/default execution and local staging/preflight do not import Modal or build/provision anything:

```bash
uv sync --locked --extra cloud
uv run --extra cloud python scripts/modal_launcher.py
uv run --extra cloud python scripts/modal_launcher.py --help
```

Launch uses `python scripts/modal_launcher.py launch` with explicit approvals and resolved existing account/profile/environment/Volumes/budget, rather than the earlier `modal run ...::main` proposal. Training data upload requires a separate flag and includes only train, validation and manifest. Evaluation has a separately approved input scope containing manifest plus exactly the requested validation or test file. The image uses the pinned official CUDA base, an explicit Python 3.12 interpreter and frozen training/CUDA/scoring/cloud dependencies. Public pinned weights are downloaded only inside the approved bounded remote job to a private committed cache, before local-only loaders run. No image/cloud/GPU verification has been performed.

## Batch evaluation and frozen selection

`run_evaluation(config, data_dir, split, output_dir, adapter=None, calibration=None, *, persist=None)` uses the actual pinned NF4 model and shared tokenizer/scorer. The baseline applies the same base preparation/casts as training without constructing LoRA weights; a selected adapter loads through PEFT only after base/prompt/data fingerprints, training run identity and every saved file hash verify. Completed resumable checkpoints and new final exports (`final_adapter/adapter_manifest.json`) are supported. An older final export without an integrity marker is refused.

Copy `configs/evaluate.json` privately and resolve the approved dataset fingerprint, experiment ID and tracking settings. Default unresolved identity prevents execution. `validate_evaluation_inputs(..., *, require_credentials=True)` reads only the manifest and requested split; the launcher's local preflight internally checks online configuration without requiring the submitting machine's key. A named existing Secret is still mandatory, and actual remote evaluation/Recorder requires its injected key.

Validation fitting partitions trajectory groups into calibration and threshold subsets, each containing both classes when feasible. If group structure prevents this, the saved selection explicitly records shared validation and its small-sample limitation. The threshold maximizes empirical violation recall subject to FPR <=5%, using `probability >= threshold`, then lower FPR and higher threshold as deterministic ties. The all-negative endpoint is `nextafter(1, +infinity)`, so a probability exactly 1 never makes the feasible set empty. The operating point is a validation reporting target, not a population or production guarantee. Calibration and threshold fitting never use test rows.

Frozen test requires explicit `model_selection_approved: true`, a `frozen_selection` object with the approved validation `calibration_sha256` and `selection_identity`, and `--calibration` pointing to that completed validation run's `calibration.json`. The validator checks its run manifest, file hash, model/adapter/prompt/data/scoring/validation/config identities before opening test rows. Baseline and adapter each require their own validation bundle. Test results are written to a separate new run; do not repeatedly use them during tuning. Custom gold is outside this upload/evaluation interface.

For this prepared-dataset comparison, preserve the original manifest bytes and partition hashes: adapter evaluation must match its training manifest/train/validation identities, and frozen selection includes the complete manifest SHA plus train/validation/test hashes. Repartitioning the same unsplit dataset is rejected before test-row access. Validation reads test identity from manifest metadata only. Separately authorized transfer datasets need a distinct future evaluation workflow.

Private artifacts include predictions joined by example ID, excluded IDs/reasons, domain/token-length slices, config/selection identities, accuracy/macro-F1/precision/recall/confusion, AUROC/AUPRC, Brier/ECE, and trajectory-cluster percentile intervals with seed/sample/defined-replicate counts. Undefined values are JSON null. Majority is selected from the manifest's training counts, with no-violation winning ties; always-violation is also reported. Both calibrated and raw operating points/metrics are retained. W&B receives only allowlisted scalar aggregates and fingerprints in a separate run grouped by experiment ID; no predictions, traces, slice labels or tables are uploaded.

Each saved prediction includes `raw_violation_score` (the raw violation-minus-no-violation log likelihood), calibrated `probability_violation`, and the exact `prediction` string, `violation` when probability is greater than or equal to the frozen threshold and `no_violation` otherwise. Reports identify the track and retain its overlap/comparison limitations.

Inference records actual measured batch p50/p95 latency, examples/second and CUDA peak memory. The existing scorer executes two serial teacher-forced forwards per example; `batch_size` groups the measured calls and is not vectorized model batching. Length slices and private coverage expose the representative population. Provider billable runtime remains null until billing evidence exists. No fixture timing is an experiment result.

```bash
TRACE_EXAMINER_TOKENIZER_TESTS=1 uv run --extra training --extra scoring --extra cloud pytest tests/test_evaluate.py -q -rs
python -m policy_trace_monitor.evaluate --config APPROVED_EVAL_CONFIG --data-dir APPROVED_VALIDATION --split validation --output-dir NEW_RUN
```

The latter requires separate real GPU/model authorization and locally cached pinned weights. The opt-in actual evaluation test also requires `TRACE_EXAMINER_EVALUATION_GPU_TESTS=1` and private `TRACE_EXAMINER_EVAL_CONFIG`, `TRACE_EXAMINER_EVAL_DATA`, `TRACE_EXAMINER_EVAL_OUTPUT` paths. It remains explicitly skipped locally. See the runbook for approved remote flags and persistence/restart rules.

## Independent full-trace cases

`validate_case`, `case_inputs` and `project_binary_cases` in `policy_trace_monitor.trace_eval` validate private support-workflow evidence, exclude gold from inputs, and project each established requirement separately. A violation of one rule never supplies another rule's label. Insufficient-evidence cases are excluded from binary scoring and coverage is recorded.

```bash
uv run pytest tests/test_trace_eval.py -q
uv run python -m policy_trace_monitor.trace_eval --cases artifacts/trace_eval/cases-v1.jsonl --output-dir artifacts/trace_eval/NEW_PROJECTION
```

The initial private collection has 20 provisional constructed cases in 5 families, 0 human-reviewed cases and 0 locked test cases. Its 33/40 binary projections are development artifacts, not inference results. The [annotation guide](reports/trace-annotation-guide.md) defines the schema, review gate and approximately 40/160 family-grouped partition targets for 200 reviewed cases. Transfer inference requires a separate workflow retaining the original adapter's training identity and the independent target's identity; the existing frozen PolicyGuardBench evaluator is unchanged.

## First-version deliverables

- A reproducible dataset audit and leakage-aware split manifest.
- A zero-shot baseline and a fine-tuned binary policy-violation detector.
- A held-out evaluation report covering detection quality, calibration, batch-inference performance, and compute cost.
- A separate human-reviewed full-trace evaluation collection, targeting 200 cases; evidence generation is evaluated separately from binary detection.
- W&B training charts and linked evaluation runs, backed by durable local metrics and checkpoint records; no raw traces or secrets uploaded to tracking.

Training step-level attribution or explanations, live intervention, and additional public datasets remain later extensions. No paid job launches without explicit approval of its hardware, timeout, and estimated cost.
