# Modal jobs: local implementation, remote verification pending

## First real launch attempts — 2026-10-10

Subsequent user-authorized attempt `ap-rhII3LsFSEiuCteSSGJGhu` / `fc-01M4JAJXAGSPCN1FFHVFJA8AYH` successfully reached optimizer step 10, stopped at the planned smoke boundary and persisted an integrity-marked checkpoint. Runtime confirmed NVIDIA L4, native BF16, Python 3.12.1/CUDA 12.8 and pinned packages. The result checker reported pending correctly while training ran. The app was stopped only after its completed `stopped` result. Exact metrics and remaining resume/evaluation gaps are in [the experiment report](experiments.md#verified-real-smoke--2026-10-10). No synthetic scenarios were created.

Acquired/prepared pinned PolicyGuardBench and uploaded only manifest/train/validation to `trace-examiner-data` in workspace `tejas-ravishankar`, environment `main`. Three L4 function submissions built the locked Linux/CUDA image successfully. First failed before model loading because Modal's `/data` Volume mount is a provider symlink. A CPU-only metadata probe confirmed that mount layout. Resolve trusted mount roots while rejecting descendant symlinks. Second exposed directory-only validation applied to the `.json` control-ledger filename; corrected construction keeps the filename separate. Third was stopped during diagnosis before training was verified: a pending built-in `TimeoutError` was incorrectly surfaced as `launcher_failed`. The result checker now recognizes both timeout classes. No training loss, model fit or checkpoint completion is established. No fourth attempt was submitted.

All four Apps (three GPU submissions and one CPU probe) are verified stopped. Actual metered usage last observed afterward was $0.05203194; billing can lag. Private launch settings reserve prior attempts' full conservative estimates, leaving $5.32 of the original $10 envelope before the third submission. This is reservation accounting, not a claim of actual spend or a provider-enforced cap. Private receipts retain all App/call IDs. Synthetic scenarios remain deferred until training completes. Latest local verification: 287 tests passed, three actual GPU tests skipped; diff whitespace check passed.

Checked locally on 2026-10-10 with Modal SDK/CLI **1.6.1** and uv **0.8.14**. No image was built, resources looked up, files uploaded, model weights downloaded, online W&B connected, or cloud/GPU job submitted. Local constructors and CLI help establish supported interfaces, not CUDA or cross-container durability.

## Execution boundary and prerequisites

`python scripts/modal_launcher.py` reports `local_only_no_launch`; import, version, help, bundle and preflight do not import Modal or construct cloud handles. The launcher deliberately uses ordinary Python plus the pinned SDK's `App.run(detach=True)` and `Function.spawn()`. The earlier `modal run ...::main` proposal requires a module-global App; this module has no such App and that command is not supported here. Modal still builds and runs the image; no local Docker daemon, VM, publication or deployment is required.

Before any upload/build/launch, obtain explicit authorization and resolve a **pre-existing** Modal account/profile/environment, payment method, usage permissions, private data and checkpoint Volumes, and account budget controls. `configs/modal.json` ships unresolved and unapproved. Create a private approved launch-config file outside the bundle; do not commit credentials or replace approvals just to pass validation. The account field is the operator's account identity attestation; local checks do not contact the provider to verify it. The profile is explicitly selected in memory, including when the SDK was already imported; the implementation uses the pinned SDK's `_set_profile` setter and never edits the user's saved profile configuration.

Resolve all six approval booleans: launch, resources, data scope, public model download, one active writer and budget. `--launch-approved` is additionally mandatory on upload/preflight/launch. Resource creation is separate authorization/setup; `Volume.from_name(..., create_if_missing=False)` and `Secret.from_name(...)` only reference existing resources. An online job requires the approved private W&B project/entity settings and an existing named Secret containing `WANDB_API_KEY`. Local checks validate configuration/privacy and the Secret reference without requiring a key on the submitting machine; ordinary training and tracking still require the actual injected key at runtime. Offline/disabled jobs must omit that Secret; offline records persist for later separately authorized sync. No interactive login belongs in a GPU job.

One paid job at a time is an **operator-enforced account-wide rule**. One active writer per logical run must be enforced before submission/re-submission, including across Apps. `max_containers=1` and default one input per container constrain this App; they are not a distributed Volume lock or cross-App mutex. Atomic ledger files are not such a lock either. Do not submit a second job while the previous App/call may still be active.

Audited prepared data must pass the ordinary training validator: immutable dataset/model/prompt identity, approved usage basis, `training_ready: true`, no pending gates and matching manifest/train/validation hashes. Default configs remain unready. Neither local training preflight nor upload requires or opens `test.jsonl`. Frozen test/custom gold never enters the training data scope.

## Local checks and separate upload

```bash
uv sync --locked --extra cloud
uv run --extra cloud python scripts/modal_launcher.py --version
uv run --extra cloud python scripts/modal_launcher.py --help
uv run --extra cloud python scripts/modal_launcher.py bundle --output-dir /absolute/new/bundle
```

The bundle copies only the explicitly named package Python modules, launcher, `pyproject.toml`, `uv.lock`, and shipped train/smoke/main/evaluation configurations. It excludes hidden files, credentials, arbitrary Python files, raw data, test/gold, other configs, tests, reports, repository metadata and virtual environments. Selected files and package symlinks are rejected; existing nonempty output and source/output overlap are rejected. Config values passed to a job are the separately validated training configuration, not files selected by a whole-project mount.

After approvals, use an audited training config and local prepared input directory:

```bash
uv run --extra cloud python scripts/modal_launcher.py preflight \
  --launch-config /absolute/private/approved-modal.json \
  --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id approved-smoke-001 --launch-approved

uv run --extra cloud python scripts/modal_launcher.py upload \
  --launch-config /absolute/private/approved-modal.json \
  --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id approved-smoke-001 --launch-approved --data-upload-approved
```

Upload is a separate scope and never happens as a launch side effect. It uploads exactly `train.jsonl`, `validation.jsonl`, `split_manifest.json` to the existing private data Volume. `batch_upload(force=False)` refuses overwriting existing files. Partial upload failure is not success; inspect the approved destination before any retry. The manifest contains frozen-test metadata, but no frozen test rows are read or uploaded.

## Image, requested hardware and spend

The official Linux/amd64 base candidate is `pytorch/pytorch@sha256:417bd75df6365104c283ea4c1651fb3530d9eb5a4c2fafa51943cff2a94e6385`, resolved from the official `2.8.0-cuda12.8-cudnn9-runtime` tag. Modal adds **Python 3.12** independently. The image installs uv 0.8.14, then executes `uv sync --frozen --no-dev --python /usr/local/bin/python3.12 --extra training --extra cuda --extra scoring --extra cloud` in `/opt/job`. PATH selects the resulting `/opt/job/.venv/bin` interpreter; the base image's preinstalled torch is not assumed to belong to that interpreter. Only the staged bundle enters image layers; `include_source=False` prevents implicit whole-project source mounts.

Pinned runtime: torch 2.8.0, Transformers 4.56.2, TRL 0.23.1, PEFT 0.17.1, Accelerate 1.10.1, Datasets 4.1.1, Hugging Face Hub 0.35.3, tokenizers 0.22.1, bitsandbytes 0.47.0, W&B 0.22.1, Pydantic 2.11.10 and Modal 1.6.1; all transitives are in the universal lock. Local macOS resolution is not proof of Linux/CUDA installation.

Request: one **L4**, **2 CPU cores**, **8192 MiB RAM**, execution timeout at most **1800 seconds**, startup timeout at most **600 seconds**, application retries **0**, at most **3 durably counted function starts**. Preemption can still restart inputs. Runtime checks require Python 3.12, the pinned dependency versions, one CUDA GPU and native BF16 before model download/loading. Private `/checkpoints/control/<run>-runtime-<start>.json` records actual interpreter/versions/device/CUDA and records model loading as verified only after actual training returns.

The public pinned model/tokenizer revision is `Qwen/Qwen3-4B-Instruct-2507@cdbee75f17c01a7cc42f958dc650907174af0554`. An approved remote job uses `snapshot_download(token=False, max_workers=2)` with an allowlist of safetensors weights/index, model/generation config and tokenizer files. No Python code or pickle model weights are downloaded. The private persistent `/checkpoints/hf-cache` is committed before the ordinary `local_files_only=True`, `trust_remote_code=False` loaders run. Download is inside the execution timeout/start envelope, with 60-second HTTP download/30-second metadata timeouts; no weight download runs locally during implementation.

For every actual launch, present purpose, GPU/CPU/RAM, execution/startup timeouts, start cap, current provider rates, potential charge and remaining envelope. The launch config requires rates checked **today**, a positive separate CPU/RAM/build/storage/network/other allowance and remaining approved funds no greater than $20. At an illustrative $0.80/GPU-hour, three 1800-second executions imply $1.20 GPU compute; including three 600-second startups conservatively gives $1.60, **plus** the explicitly entered other-cost allowance. This is an estimate, not an all-in bill cap or verified current rate. Refresh rates and account controls before launch. Image build time, failures before the function reaches its ledger, cached storage and provider billing semantics cannot be capped by the in-function ledger; include them in the allowance and account budget controls. No higher budget or hardware is implicitly authorized.

## Detached launch and persistent layout

Only after successful local preflight, separately approved upload and confirmation that no other paid job/writer is active:

```bash
uv run --extra cloud python scripts/modal_launcher.py launch --mode train \
  --launch-config /absolute/private/approved-modal.json \
  --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id approved-smoke-001 --receipt /absolute/private/receipts/smoke-start1.json \
  --launch-approved --stop-after-checkpoint 10
```

`--stop-after-checkpoint 10` is only an explicit smoke/resume control for a frozen 20-step smoke config. Omit it on the separately approved fresh-container continuation; retain exactly the same run ID, training config and dataset, and use a new receipt filename. Ordinary uninterrupted runs omit it.

| Path | Contents |
| --- | --- |
| `/data/<approved-subdir>/` | Manifest, train and validation only |
| `/checkpoints/control/<run-id>.json` | Stable run ID, fingerprints, durable start count |
| `/checkpoints/control/<run-id>-runtime-<start>.json` | Actual runtime checks |
| `/checkpoints/runs/<run-id>/` | Ordinary trainer output, manifests, private metrics/coverage, checkpoints, offline SDK segments and final adapter |
| `/checkpoints/hf-cache/` | Private pinned public model/tokenizer cache |

The checkpoint Volume is reloaded before any restart reads. Input validation and verified checkpoint selection precede incrementing/committing the sibling start ledger; increment/commit precedes CUDA checks, downloading, tokenizer/model loading or training. The ledger never makes fresh trainer output nonempty. Missing/mismatching ledger on an advanced run, exhausted count, symlinks or nonempty output with no matching complete checkpoint fail closed. Newest **integrity-verified**, fingerprint-matching checkpoint wins; partial/corrupt saves cannot replace it. Completed matching manifests return the recorded result without another start or model load. One ordinary `run_training(..., persist=checkpoint_volume.commit)` backend handles training; it commits complete checkpoints, periodic metrics and final artifacts after files close.

## Status, results, logs and cancellation

Local CLI help/source verified the commands below; none contacted Modal during implementation. The receipt saves App ID before spawn and call ID afterward, along with explicit profile/environment/account/run identity. Receipt files are never overwritten. If submission fails after App startup, inspect that receipt and App before retrying; a provider failure during image startup may occur before the context yields a recoverable ID. Never infer failure from a disconnected log stream.

```bash
uv run --extra cloud python scripts/modal_launcher.py result --receipt /absolute/private/receipts/smoke-start1.json
uv run --extra cloud modal app info APP_ID --json --profile APPROVED_PROFILE --env APPROVED_ENV
uv run --extra cloud modal app list --json --profile APPROVED_PROFILE --env APPROVED_ENV
uv run --extra cloud modal app logs APP_ID --tail 100 --profile APPROVED_PROFILE --env APPROVED_ENV
uv run --extra cloud modal app logs APP_ID --follow --profile APPROVED_PROFILE --env APPROVED_ENV
uv run --extra cloud modal app stop APP_ID --yes --profile APPROVED_PROFILE --env APPROVED_ENV
```

`result` uses pinned `FunctionCall.from_id(...).get(timeout=0)` and reports pending separately from completed/stopped/error. The SDK also supports `FunctionCall.from_id(CALL_ID).cancel(terminate_containers=True)`; App stop is the documented CLI cancellation for this one-job App. Use the saved explicit IDs, never an inferred app name. App state/logs are diagnosis, not experimental completion; confirm call result and durable manifests/checkpoint integrity/final artifacts. Launcher/remote failures emit sanitized project codes or `launcher_failed`/`remote_job_failed`, not dependency messages or raw evidence. Provider diagnostics may remain visible in authorized App logs.

## Required approved smoke and Task 5 integration

Still pending: build this exact image; confirm selected interpreter/Linux wheel imports/native BF16; run the real pinned model with finite forward/backward losses; measure L4 peak memory/throughput/cost; commit step-10 checkpoint including optimizer/scheduler/RNG; verify a **fresh** container reload and actual continuation to step 20 with the same ledger; verify private metrics/offline records and final adapter reload. Stop before pilot if any gate fails. Do not call a local constructor/fixture result a GPU, model, or durability result.

## Separately approved evaluation

For the approved 2026-10-10 baseline/final-adapter validation comparison, a private launch config may set `evaluation_approved: true`: execution timeout at most 3600 seconds, one start, zero retries, at least $0.50 separate non-GPU allowance, and remaining envelope no greater than $10. This approval is rejected in training mode and cannot coexist with full-epoch approval. CPU and RAM request/limits are both bounded to the configured values. Default evaluation launches remain capped at 1800 seconds. The two jobs run sequentially; neither opens the frozen test set. The private budget ledger reserves both jobs before submission.

Evaluation uses the ordinary real backend, `run_evaluation(config, data_dir, split, output_dir, adapter=None, calibration=None, *, persist=volume.commit)`. Use a separately approved private data Volume/subdirectory holding only the requested split and manifest. `upload --mode evaluate` sends exactly `validation.jsonl` or `test.jsonl` plus `split_manifest.json`, never train, other split, quarantine or custom gold. Data approval, `--evaluation-input-approved` and the independent `--data-upload-approved` are mandatory. A launch never uploads inputs.

Resolve a private copy of `configs/evaluate.json`, an experiment ID and audited data identity. Use separate run IDs for baseline validation, adapter validation, baseline test and adapter test. Validation selects/calibrates on trajectory groups; test uses an approved completed validation bundle, never refits. The 5% empirical FPR target and cluster intervals have finite-sample limits.

```bash
uv run --extra cloud python scripts/modal_launcher.py preflight --mode evaluate --split validation \
  --launch-config /absolute/private/approved-modal.json --config-path /absolute/private/approved-evaluate.json \
  --data-dir /absolute/private/prepared --data-subdir approved/baseline-validation \
  --run-id baseline-validation-001 --launch-approved --evaluation-input-approved
```

The same flags apply to `upload` with `--data-upload-approved`, or `launch` with a new `--receipt /absolute/private/receipts/eval-001.json`. These operations still require fresh existing-resource/account/single-writer/budget/rate approvals. Local `preflight` is configuration/input validation only and cannot establish account, image or hardware readiness. Online tracking uses the existing named Secret; no submitting-machine key is required. Remote evaluation validates injected credentials before runtime/download/loading.

For adapter evaluation, add `--checkpoint-dir /absolute/private/checkpoint-volume-mirror --adapter runs/training-001/final_adapter`. These names are relative to the checkpoint Volume; local mirrored files must pass the same integrity checks before any App/image creation. Remote evaluation repeats checks under `/checkpoints`, and reads only the selected adapter, not arbitrary local uploaded checkpoints. The adapter must have its parent's original `run_manifest.json` and either its complete checkpoint marker or final-export `adapter_manifest.json`. No caller may fabricate a marker for an unverified export.

After explicit model selection, test additionally needs `--split test --calibration runs/baseline-validation-001/calibration.json` (or the selected adapter's own validation run). Put the bundle's exact file SHA256 and `selection_identity` into the private config's `frozen_selection`, with `model_selection_approved: true`. Keep the completed validation run manifest in the checkpoint mirror. Candidate/base/revision/prompt/scorer/data/validation/selection-setting identities must match. Changed context limits or candidate files invalidate the frozen bundle. Baseline and adapter require independent bundles. Frozen-test access remains deferred until this approval and selection; do not repeatedly evaluate during tuning.

Preserve exact original prepared-manifest bytes, including all three split hashes. For this comparison, the adapter's original training manifest/train/validation hashes must match, and frozen selection binds the full manifest plus train/validation/test hashes before test-row access. Validation does not open test rows. Bundles lacking these partition identities are rejected; do not manually rewrite their provenance. Transfer datasets require a separately authorized future workflow.

The remote entry reloads the checkpoint Volume and validates inputs before counting a start, running shared actual CUDA/dependency preflight, committing the pinned public cache and executing the evaluator. Closed private artifacts are committed independently of W&B. The sibling `/checkpoints/control/<run-id>.json` ledger caps starts at three. A matching complete run returns only after every declared result file hash and path verifies, before counting/loading. An interrupted run with nonempty output has no verified resumable evaluation state and fails closed, preserving partial files. Inspect and retain that private run, then obtain a separately authorized new run ID if needed; never clear or overwrite it to reset the ledger. This is not a distributed lock; the operator still serializes all paid jobs.

Completed evaluation writes `report.json`, `predictions.json`, `coverage.json`, `calibration.json`, `resolved_config.json`, local aggregate metrics and `run_manifest.json` with artifact hashes. W&B gets only allowlisted aggregates/fingerprints, grouped by experiment ID. Real measured serial-forward batch latency/throughput/CUDA memory are reported; provider billable runtime is unavailable until independently obtained. Approved real CUDA evaluation, Linux image/NF4 load, actual trained adapter reload and cross-container persistence remain pending local implementation verification.
