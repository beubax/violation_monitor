# Modal Training and Evaluation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans for inline execution, or superpowers:subagent-driven-development only if the user explicitly selects delegated execution. Steps use checkbox syntax for tracking.

**Goal:** Conduct a reproducible policy-compliance experiment with resumable QLoRA SFT, W&B tracking, and real-model offline batch evaluation on Modal. No v1 API is required.

**Architecture:** Prepare and split data locally, share prompt/scoring code between baseline and trained-model evaluation, and run GPU work as bounded Modal Functions. A thin launcher declares the pinned CUDA image, locked dependencies, scoped source bundle, Volumes, Secrets, and timeout; Modal builds and starts the container. Persist checkpoints and metrics on a committed Volume. Keep independently reviewed full-trace evaluation separate from training.

**Tech Stack:** Python 3.12, uv, Modal SDK/CLI, PyTorch, Transformers, Datasets, PEFT, bitsandbytes, TRL, Accelerate, huggingface_hub, wandb, scikit-learn, pytest. Use standard-library JSON, argparse, hashlib, and pathlib rather than adding config or CLI frameworks.

**Spec:** [SPEC.md](SPEC.md), updated 2026-10-10. This plan implements Sections 2–7 through training and offline evaluation, including W&B tracking. Section 8's vLLM serving and model training for explanations require subsequent plans.

## Global constraints

- Base model: `Qwen/Qwen3-4B-Instruct-2507`; resolve and store an immutable revision before any GPU run.
- Provider: Modal, initially `gpu="L4"`, one GPU and one paid job at a time.
- SFT target: `violation` or `no_violation`, with completion-only loss and proper termination tokens.
- QLoRA: NF4, double quantization, BF16, rank 16, alpha 32, dropout 0.05, supported linear layers.
- Learning rate `1e-4`; effective batch 16; measured smokes 1 / 16, 4 / 4 and 8 / 2 at unchanged rank 16; retain 4 / 4 as the best measured throughput candidate; one epoch; gradient checkpointing; cache and packing disabled initially. Preserve original configs for their checkpoint resumes; compare tuning throughput/memory before changing pilot/main defaults. The 8 / 2 smoke passed an additional longest-input backward check without an optimizer update after timed training; its fit/memory are logged separately.
- Initial context candidate 2,048 tokens; never silently truncate; record excluded rows and coverage.
- Seed 42; trajectory-grouped 70/15/15 split targets; test set frozen before comparison.
- Smoke: at most 256 training examples and 20 optimizer steps. Pilot: up to 5,000 eligible training examples, one epoch.
- Save every 100 optimizer steps; retain two completed resumable checkpoints plus final adapter. For smoke/resume tests override save interval to 10 steps.
- Proposed initial compute envelope $20; no image build, launch, new cloud resource, data upload, or budget increase without explicit user approval.
- Do not log secrets or raw traces. Do not publish restricted datasets or private gold annotations.
- W&B uses an approved private project, allowlisted aggregate metrics/configuration, and `WANDB_API_KEY` through Modal Secrets. Use a narrow callback with Trainer `report_to=[]`; local metrics and tracking records persist independently. Explicitly offline mode is allowed, not a silent fallback; offline resume uses durable segments, not SDK-native resumed runs.
- Modal initial per-attempt timeout: 1,800 seconds. Disable error retries initially; cap starts including preemption restarts at 3 and budget for all attempts. Persist start count before expensive loading. Only a verified checkpoint permits continuation of an advanced run.
- Log training metrics every 10 optimizer steps. Approved full epoch: 8 × 4, rank 16, effective batch 32; full validation loss every 500 updates plus completion, checkpoint at 10 without stopping then normal 100-step saves. Legacy pilot/main configs retain 100-step validation; smoke validates at completion. Detection metrics come from separate batch evaluation, not automatic SFT loss logging. Frozen-test metrics never enter training runs.
- No product code, dependencies, infrastructure, or jobs are created by writing this plan.
- All inference and experimental metrics use actual models and outputs. Constructed parser/validator fixtures are checks, not experimental observations; never substitute them for CUDA, inference or deployment verification.

## Review focus

1. Text embedded in a trace must not become evaluator instructions; test prompt structure and injection diagnostics.
2. A malformed row or unsupported label must be quarantined, not guessed; test normalization failures.
3. A decisive action beyond the context limit must not disappear; test rejection and coverage accounting.
4. A timeout must not destroy the only checkpoint; test persistent output and a fresh-process resume.
5. A custom evaluation gold label must not enter model input or training; test projection and launch-bundle isolation.

## Files and interfaces

All paths below are relative to this project folder. Use JSON configs and JSONL records. GPU imports must not be required for data-only unit tests.

| File | Responsibility |
|---|---|
| `pyproject.toml`, `uv.lock`, `.gitignore` | Locked dependencies, optional GPU stack, tests, ignore secrets/artifacts |
| `configs/data.json`, `configs/train.json`, `configs/smoke.json` | Versioned preparation and training settings |
| `src/policy_trace_monitor/data.py` | Source normalization, IDs, audit and CLI preparation |
| `src/policy_trace_monitor/splits.py` | Deterministic trajectory-grouped partitions |
| `src/policy_trace_monitor/prompts.py` | Shared chat serialization and label completion construction |
| `src/policy_trace_monitor/scoring.py` | Conditional label scoring and validation-only calibration |
| `src/policy_trace_monitor/train.py` | QLoRA trainer, resume, W&B charts and durable run metadata |
| `src/policy_trace_monitor/evaluate.py` | Predictions, metrics, slices, timing and report |
| `src/policy_trace_monitor/trace_eval.py` | Custom-case validation and binary projection |
| `scripts/modal_launcher.py`, `configs/modal.json` | Declared cloud image/dependencies, GPU job, persistence and noninteractive launch gates |
| `reports/jobs-runbook.md` | Checked launch commands, persistence and spending gates |
| `tests/` | Small synthetic fixtures and tests; no copied restricted evaluation data |

Use ordinary dictionaries with a single documented schema rather than building a schema framework. Prepared records use the fields in SPEC Section 2. Prediction records add `example_id`, `label`, `raw_violation_score`, and `prediction`. Scored outputs must retain ID alignment even when batching.

The modules expose these command contracts, implemented with argparse:

```text
python -m policy_trace_monitor.data --config PATH --output-dir PATH
python -m policy_trace_monitor.train --config PATH --data-dir PATH --output-dir PATH [--resume-from PATH]
python -m policy_trace_monitor.evaluate --config PATH --data-dir PATH --split validation|test --output-dir PATH [--adapter PATH] [--calibration PATH]
python -m policy_trace_monitor.trace_eval --cases PATH --output-dir PATH
```

Use paths supplied by the caller. Nonempty output directories are rejected except for an explicit verified resume. Data preparation writes `train.jsonl`, `validation.jsonl`, `test.jsonl`, `quarantine.jsonl`, `split_manifest.json`, and `audit.json`. Runtime directories are not committed.

## Task 1 Data audit and deterministic splits

**Files:** Create `pyproject.toml`, `uv.lock`, `.gitignore`, `configs/data.json`, `src/policy_trace_monitor/__init__.py`, `data.py`, `splits.py`, `tests/test_data.py`, `tests/test_splits.py`. Modify README setup instructions.

**Interfaces:**

- `normalize_row(row: dict, source_row_id: str, source_revision: str) -> dict` returns a prepared record; invalid/ambiguous parsing raises `ValueError` for quarantine.
- `split_records(records: list[dict], seed: int = 42) -> dict[str, list[dict]]` returns `train`, `validation`, `test` with group isolation.
- `validate_splits(partitions: dict[str, list[dict]]) -> None` raises on shared example or trajectory IDs.

- [ ] Write tests named `test_parse_policy_actions_domain`, `test_reject_unknown_label`, `test_reject_missing_policy`, `test_duplicate_pair_preserves_provenance`, and `test_group_split_is_disjoint_and_repeatable`. Assert exact policy/action preservation, invalid labels raise, and group intersections are empty.

```python
def test_group_split_is_disjoint_and_repeatable(records):
    parts = split_records(records, seed=42)
    assert parts == split_records(records, seed=42)
    groups = {name: {r["trajectory_group_id"] for r in rows}
              for name, rows in parts.items()}
    assert not groups["train"] & groups["validation"]
    assert not groups["train"] & groups["test"]
    assert not groups["validation"] & groups["test"]
```

The synthetic `records` fixture must include multiple policy pairs per trajectory and enough distinct groups for all partitions.

- [ ] Run `uv run pytest tests/test_data.py tests/test_splits.py -q`; confirm the tests fail before implementation.
- [ ] Implement parsing from inspected source rows, hashing stable canonical pairs/trajectories, quarantine reasons, deduplication, and deterministic group splitting. Preserve semantic action text; do not remove tool arguments or numbers while canonicalizing.
- [ ] Resolve dataset terms, source revision and exact counts; write `reports/data-audit.md`. Run automated parsing, labels, duplicate and actual-tokenizer coverage checks. Use published test and hold out validation from published train. No human audit or variant mapping is required. Unresolved usage permission still blocks remote uploads/training.
- [ ] Run the tests and preparation CLI against synthetic fixtures. Check output manifests include counts, revisions, seed, hashes, exclusions and overlap results. Verify both labels occur in validation/test, or stop and document why the split is unsuitable.
- [ ] If the project is placed in Git at implementation time, commit only source/config/tests/reports. Do not initialize a repository outside this folder or commit datasets by accident.

**Gate:** Usable terms and labels, reliable parsing, validated group isolation. Real-data downloading begins only after its applicable terms have been established.

## Task 2 Shared prompts and reference label scoring

**Files:** Create `prompts.py`, `scoring.py`, `configs/train.json`, `tests/test_prompts.py`, `tests/test_scoring.py`.

**Interfaces:**

- `build_messages(policy: str, trajectory: str, domain: str | None) -> list[dict[str, str]]` returns fixed evaluator instructions plus clearly delimited evidence.
- `encode_pair(tokenizer, record: dict, max_length: int) -> dict` returns token IDs, attention mask and labels, with prompt positions set to `-100`; too-long inputs raise `ValueError`.
- `score_labels(model, tokenizer, records: list[dict], max_length: int) -> list[dict]` returns raw scores and IDs using both exact label completions.
- `fit_calibration(scores: list[float], labels: list[int]) -> dict` and `apply_calibration(scores: list[float], parameters: dict) -> list[float]` use validation-only logistic calibration on raw score log-odds. Handle clipping and reject single-class calibration data.

- [ ] Write tests `test_gold_fields_absent_from_prompt`, `test_trace_instruction_remains_evidence`, `test_loss_mask_covers_only_completion`, `test_overlength_rejected`, `test_label_scores_include_termination`, and `test_calibration_rejects_single_class`. Test pure validation functions directly; tokenizer tests use the actual pinned Qwen tokenizer and numerical scoring tests use actual model forward passes in the approved GPU smoke job. Do not substitute a fake tokenizer/model.
- [ ] Run `uv run pytest tests/test_prompts.py tests/test_scoring.py -q`; confirm failure.
- [ ] Implement serialization with the model chat template. Score complete conditional label sequences by summed log probabilities, normalize over the two candidates, and document tokenization/label-length effects. Do not generate an explanation to derive the binary score.
- [ ] Add the settings from Global Constraints to `configs/train.json`. Required `model_revision`, dataset fingerprint and context limit must be populated and validated before launch; reject unpinned revisions. Keep calibration outside training configuration.
- [ ] Run unit tests. On the eventual GPU smoke job, inspect a real tokenized sample and verify actual label masks and terminal-token handling without printing trace text into hosted logs.
- [ ] Commit the tested prompt/scoring changes if Git is in use.

**Gate:** Baseline, training, and evaluation use the identical serialization; overlength inputs cannot be silently accepted.

## Task 3 QLoRA training with resumable artifacts

**Files:** Create `train.py`, focused `tracking.py`, `configs/smoke.json`, `tests/test_train.py`, `tests/test_tracking.py`. Update `configs/train.json`, locked training dependencies (including wandb), and README.

**Interfaces:**

- `run_training(config: dict, data_dir: Path, output_dir: Path, resume_from: Path | None = None) -> dict` returns run metrics and artifact locations.
- `validate_resume(checkpoint_dir: Path, fingerprints: dict[str, str]) -> None` refuses a model/data/prompt/config mismatch.

- [ ] Write tests `test_nonempty_output_rejected`, `test_resume_rejects_changed_dataset`, `test_training_config_matches_spec`, `test_missing_pinned_revision_rejected`, and `test_smoke_caps_are_enforced`. Separate configuration/path validation from loading so those functions can be tested directly without a model replacement. Verify the real loader only in actual integration tests.
- [ ] Run `uv run pytest tests/test_train.py -q`; confirm failure.
- [ ] Implement TRL completion-only SFT with PEFT preparation for k-bit training. Use the exact configuration above; validate BF16 support and fail with guidance rather than silently changing numerical precision.
- [ ] Write resolved config and fingerprints before training. Configure trainer checkpoints to include optimizer, scheduler and RNG state; save final adapter/tokenizer and metrics. Detect completed checkpoint files when resuming, rather than assuming the highest-numbered directory is intact.
- [ ] Write tracking tests for allowlisted payloads excluding traces/secrets, persistent offline records, and stable W&B run ID on verified resume. Use the actual SDK in offline integration tests; never send fixture trace text or credentials to W&B.
- [ ] Integrate the Trainer's W&B reporting for loss/LR/gradient norm/steps, with logging every 10 steps and validation loss every 100 steps plus completion (smoke: completion only). Persist local `metrics.jsonl` and run manifest independently. Measure throughput and peak GPU memory; record unavailable system telemetry rather than inventing it.
- [ ] Configure project/entity, experiment group and run ID; preserve logical tracking identity and optimizer-step continuity on resume (offline segments are distinct SDK runs). Disable automatic model upload and code/console capture. Support explicitly offline records under the persistent run directory. Preflight online credentials before launch; tracking failures must not destroy checkpoints or local metrics and must be recorded. Use Trainer `report_to=[]` and an allowlisted callback; expose a persistence callback for Modal Volume commits after checkpoints and periodic records.
- [ ] Add a CUDA smoke test marked `gpu` with a 20-step configuration, intentionally stopping after the completed step-10 checkpoint, then reloading in a fresh process and resuming to step 20 with the same configuration; assert correct step progression, finite loss, trainable adapter parameters, and unchanged base weights. Verify adapter evaluation reload also succeeds.
- [ ] Run local configuration/validation and offline SDK tests with `uv run pytest tests/test_train.py tests/test_tracking.py -m 'not gpu' -q`; leave the real CUDA/online integration checks pending until approved. Commit source, not runtime artifacts.

**Gate:** CPU tests pass before paid smoke; CUDA correctness and persistence must pass before the pilot.

## Task 4 Modal environment and persistence runbook

**Files:** Create `scripts/modal_launcher.py`, `configs/modal.json`, `reports/jobs-runbook.md`, `tests/test_job_bundle.py`, `tests/test_modal_launcher.py`. Update locked launcher dependencies and README launch guidance.

**Interfaces:** `validate_launch(config: dict) -> dict` checks pinned image, GPU, timeout/start cap, volume names and explicit approval without contacting Modal. `stage_bundle(project_dir: Path, output_dir: Path) -> dict` produces an allowlisted source/config/lock bundle. The launcher's remote function invokes ordinary `run_training` or `run_evaluation` with mounted paths and a Volume commit callback. Keep Modal imports/resource handles behind the explicit launch path; plain module import, `--help`, and local checks must not provision resources.

- [ ] Write failing tests for secret/gold exclusions, unresolved launch configuration, unsafe paths, exhausted start budgets, checkpoint selection and default non-launch behavior. Test staging outputs/exit codes, not runbook wording. Run the focused tests and confirm expected failure.
- [ ] Implement staging of only source, pyproject/lock and necessary configs. Reject symlinks, secrets, raw data and test gold. Stage train/validation into a separate private data Volume only after approval; never mount frozen test rows or custom gold in training. Evaluation uses a separately scoped input Volume after selection.
- [ ] Declare the pinned official CUDA-compatible base image, Python 3.12 and frozen GPU dependency install in Modal code. Modal builds the image; no manually managed VM, Docker daemon or image publication is required. Record resolved versions and run a remote preflight for CUDA/BF16, installed dependency versions and actual model loading. Metadata/CPU import checks are not GPU verification.
- [ ] Mount named private Volumes at `/data` and `/checkpoints`; reference approved Secrets only. Explicitly commit after complete checkpoint saves, periodic metrics and final artifacts. Reload the Volume before restart reads. Serialize writes and use unique run directories; do not claim a local mkdir is a distributed lock.
- [ ] Keep run ID stable across preemption, persist the start count before loading, cap starts at 3, and select only a complete fingerprint-matching checkpoint. Disable error retries initially. Refuse to silently restart an advanced run with no valid checkpoint. A completed run returns its existing result instead of retraining. Verify these decisions locally; actual cross-container durability waits for approved smoke.
- [ ] Pin Modal SDK/CLI, record its version/help and checked detached-launch/status/log/cancellation commands in the runbook. Account names, Volumes, Secrets, payment method and usage permissions must be resolved before any image build or launch. No interactive login in a GPU job.

Implemented launch interface (lazy pinned SDK `App.run(detach=True)` and `Function.spawn()`, with no module-global App):

```bash
uv run --extra cloud python scripts/modal_launcher.py launch \
  --launch-config /absolute/private/approved-modal.json \
  --mode train --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared \
  --data-subdir APPROVED_TRAIN_VALIDATION_SUBDIR --run-id UNIQUE_RUN_ID \
  --launch-approved --receipt /absolute/private/receipts/UNIQUE_RUN_ID.json
```

No launch without explicit approval, resolved local preflight, and separately approved account/resource/data setup. Online W&B uses a Secret containing `WANDB_API_KEY`; explicitly offline mode persists SDK records for later authorized sync. Hugging Face remains the model/dataset registry, not the compute provider.

- [ ] For every proposed launch present GPU, CPU/RAM request, purpose, timeout, maximum starts, current rates, potential charge and remaining envelope. At approximately $0.80/GPU-hour, 3 starts of 30 minutes allow approximately $1.20 GPU compute plus CPU/RAM/startup/other charges; this is not a guaranteed all-in bill cap. Recompute at launch and configure account budget controls.
- [ ] Run local staging/launcher tests; on approved smoke verify persistence in a fresh container, actual restart/resume, finite losses and tracking records. Inspect final remote status and saved artifacts; a disconnected log stream is not success. Commit code/runbook only.

**Gate:** No paid submission or image build without approval; no long run until fresh-container checkpoint reload and measured hardware fit pass.

## Task 5 Baseline evaluation and calibration

**Files:** Create `evaluate.py`, `tests/test_evaluate.py`. Modify `scoring.py` only for calibrated prediction integration.

**Interfaces:**

- `evaluate_predictions(predictions: list[dict], threshold: float) -> dict` returns metrics, confusion matrix and slice summaries.
- `choose_threshold(scores: list[float], labels: list[int], max_fpr: float = 0.05) -> dict` returns the validation-selected threshold and achieved operating point; the 5% FPR is a reporting target, not a production acceptance guarantee.
- `run_evaluation(config: dict, data_dir: Path, split: str, output_dir: Path, adapter: Path | None = None, calibration: Path | None = None) -> dict` returns report locations.

- [ ] Write tests `test_known_confusion_matrix`, `test_prediction_ids_remain_aligned`, `test_no_calibration_fit_on_test`, `test_missing_class_auc_is_unavailable`, and `test_overlength_coverage_is_reported`. Include a deliberately reordered batch and assert labels still match IDs.
- [ ] Run `uv run pytest tests/test_evaluate.py -q`; confirm failure.
- [ ] Implement saved predictions, accuracy/macro-F1, violation precision/recall, AUROC/AUPRC, calibration metrics and length/domain slices. Mark undefined metrics unavailable. Cluster-bootstrap by trajectory for intervals and record its seed/sample count.
- [ ] Log aggregate baseline/validation/final metrics in separate W&B evaluation runs linked by experiment ID and model/checkpoint/split fingerprints. Keep saved predictions private in persistent storage, not W&B tables. Validation detection charts reflect completed batch evaluations; final frozen-test runs remain separate from training and tuning.
- [ ] Partition validation groups into calibration and threshold-selection subsets where feasible; fit only there. Persist selected threshold/calibration with prompt/model/data fingerprints. Compare with uncalibrated scores and state small-sample limitations.
- [ ] Run the untouched model on validation in an approved job. Save timing, peak GPU memory and billable runtime; add majority and always-violation baselines. Measure throughput on representative lengths rather than only short smoke examples.
- [ ] Run tests and commit the evaluation implementation. Do not run repeated test-set evaluations during tuning.

**Gate:** Reproducible baseline and threshold procedure; frozen test access remains deferred until model selection.

## Task 6 Independent full-trace evaluation cases

**Files:** Create `trace_eval.py`, `tests/test_trace_eval.py`, `reports/trace-annotation-guide.md`. Private case files live outside Git in `artifacts/trace_eval/`.

**Interfaces:**

- `validate_case(case: dict) -> None` enforces SPEC Section 7 custom-case fields, unique IDs, provenance, resolvable references and valid verdicts.
- `case_inputs(case: dict) -> dict` returns only requirements/events/provenance needed for interpretation, never gold.
- `project_binary_cases(case: dict) -> list[dict]` returns one record per requirement for decidable cases; reject insufficient evidence from binary scoring. Reviewed gold must establish each requirement's status explicitly, including compliant requirements in a trace that violates another rule.

- [ ] Write tests `test_dangling_evidence_rejected`, `test_duplicate_event_id_rejected`, `test_gold_excluded_from_inputs`, `test_insufficient_evidence_not_binary_safe`, and `test_multiple_requirements_project_separately`. Assert a violation of P1 never makes P2 a violation by inheritance.

```python
def test_gold_excluded_from_inputs(case):
    inputs = case_inputs(case)
    assert "gold" not in inputs
    assert "risk_description" not in inputs
    assert inputs["events"] == case["events"]
```

The synthetic `case` fixture must have valid requirement/event IDs and a distinctive gold explanation; assert that explanation is absent from serialized model input as well.

- [ ] Run `uv run pytest tests/test_trace_eval.py -q`; confirm failure.
- [ ] Implement schema checks and deterministic serialization retaining tool arguments/results and event IDs. Extend the annotation guide to store per-requirement verdicts alongside trace-level gold; overall violation means at least one established violation, while uncertainty remains recorded for other requirements.
- [ ] Keep the initial 20 constructed support-workflow cases for development. Mark constructed variants accurately. Synthetic reference labels remain provisional in provenance; human review is neither required nor claimed.
- [ ] After training, create approximately 200 synthetic evaluation-only cases and reference findings, with no human-audit requirement. Freeze all cases/answers before comparative inference; keep separate development cases. Implement the structured transfer runner specified in SPEC.md and compare identical prompts/decoding/context for baseline and selected adapter. Paid generation/inference remains within separately approved cost controls.
- [ ] Run validator tests and report binary projection coverage. Treat optional structured-output evaluation as a separate experiment; do not claim the binary model was trained for evidence IDs or abstention.
- [ ] Commit validator and annotation guide only; keep reviewed case content private until terms/privacy permit sharing.

**Gate:** The synthetic set is schema-valid and frozen, and actual comparative inference/scoring has completed. Report synthetic reference assumptions; no human review is required or claimed.

## Task 7 Pilot, main experiment and final report

**Files:** Update `data.py`, focused `readiness.py`, `tests/test_readiness.py`, data configuration, `reports/experiments.md`, `reports/model-card.md`, README and narrow SPEC/PLAN integration status. Add `configs/main.json` and minimal main-run validator/bundle tests. Model/checkpoint artifacts remain in persistent private storage.

Local Task 7 delivers review-evidence validation and fresh readiness regeneration, the real cached-tokenizer length audit, explicit identity config copies, all-eligible one-epoch main configuration, and honest reporting/reproduction interfaces. The experiment checklist below remains pending until real approved runs. Human audit evidence, dataset usage permission, account/rates/launch approvals and GPU verification remain unresolved. Independent custom-case inference is a separate implementation gap; validated projections alone are not transfer results.

- [ ] Run `uv run pytest -m 'not gpu' -q`; all offline checks must pass. Obtain approval and complete Task 3/4's real CUDA and persistence checks.
- [ ] Launch one approved 5,000-example pilot. Record loss, validation quality, steps/second, peak memory, startup and checkpoint overhead; estimate full-run cost from eligible example counts and representative throughput.
- [ ] Proceed to the main one-epoch job only after reviewing pilot quality/feasibility and receiving its launch approval. If fit or cost fails, report the problem; do not silently change GPU or context coverage.
- [ ] Permit at most one initially approved targeted configuration follow-up. Choose checkpoint/configuration on validation, not test; record all attempts, including failed runs and spending.
- [ ] Freeze the selected bundle, then evaluate baseline and selected adapter on the frozen PolicyGuardBench test set. Separately evaluate the locked custom set when reviewed; report format shift, exclusions, errors and uncertainty.
- [ ] Verify checkpoints and saved predictions can be reloaded. Report quality, calibration, latency/throughput and cost, with hardware and input-length distributions. No improvement is an acceptable honest outcome; do not conceal false alarms or ambiguous labels.
- [ ] Save reproduction commands, W&B run links or pending offline-sync status, local metric/checkpoint references, and model limitations in the report/model card. Verify resume tracking continuity and readable durable records. Run the full offline suite again. Commit reports/configuration only if Git is in use.

**V1 completion:** A reproducible baseline/adapter comparison from real batch inference, durable reloadable artifacts and local metrics, W&B charts or explicitly offline tracking records, and documented independent-evaluation status. No API, exposed endpoint, or serving job is required; evidence-generation training remains out of scope.

## Next experiment vLLM and persistent serving

After the offline experiment, write a separate implementation plan for a real vLLM backend and any needed assessment API. Preserve label-scoring semantics; verify model/adapter support and conditional completion scoring on the pinned backend. Measure score parity on validation cases, document tolerances and threshold disagreements, and recalibrate if the inference representation changes. Run a separately approved bounded Modal job first to measure actual context/concurrency capacity and cost. None of this is a v1 requirement.

Choose persistent GPU hosting only after those measurements and explicit deployment-budget approval. Include authenticated access, readiness, request/queue limits, versioned model deployment, monitoring without raw trace logging and rollback. Do not replace the scorer with unconstrained text generation or call a time-limited job an always-available endpoint.

## Execution boundary and handoff

The user selected subagent-driven implementation. Implementing local code does not authorize image builds, paid jobs, uploading private data, or creating cloud resources. Each such gate remains explicit.

Local implementations for Tasks 1–6 and Task 7 preparation/reporting are present. Immutable model/dataset revisions, locked versions and the image candidate are recorded; account/resource/private-project/rate inputs and real Linux/CUDA/cloud checks remain unresolved. See the experiment report and jobs runbook for checked CLI interfaces. Local verification does not complete Task 7's experiment checklist or establish human label review.
