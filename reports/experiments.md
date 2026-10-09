# Policy trace experiment status and reproduction

Local implementation supports the grouped generalization and published comparison tracks; both experiments are pending. No smoke, pilot, main training, baseline inference or selected-adapter evaluation has run. There are no measured detection, calibration, GPU performance or provider billing results. Code checks and constructed contract fixtures are not experiments. Each track compares the actual pinned instruction-model baseline against its own validation-selected QLoRA adapter on its own frozen PolicyGuardBench partition.

## Evidence status

| Evidence | Current status | Measured value |
|---|---|---|
| Real source recount and human audit | Usage terms and acquisition pending; 0 reviewed pairs | None |
| Real source tokenizer lengths and eligible coverage | Pending approved source input | None |
| CUDA smoke, checkpoint resume and fresh-container reload | Pending approval | None |
| Pilot quality, throughput, memory and cost | Not run | None |
| Main one-epoch training and selected adapter | Not run | None |
| Baseline and selected-adapter frozen-test comparison | Not run | None |
| Custom independent transfer inference | Workflow not implemented; human review pending | None |
| W&B experiment runs, charts and offline sync | No experiment records to sync | None |

The private custom collection has 20 provisional constructed cases in five families, 0 human-reviewed cases and 0 locked test cases. Its 33 of 40 binary requirement projections are development artifacts. They neither establish transfer quality nor complete the approximately 200-case independent evaluation target.

## Preparation evidence contract

First establish applicable source terms and retain the immutable original source and converted JSONL. Preparation does not acquire data. An approved private config can emit unready inspection artifacts with `human_audit_json: null`, `variant_mapping_json: null`, `tokenizer_audit: false` and `identity_config_paths: []`. The generated `normalized_pairs_sha256` binds the original deduplicated normalized records before any reviewed mapping. Pair IDs remain unchanged after mapping; unready rows expose exact summary group IDs and original source pointers for human inspection.

Both supplied evidence files must be JSON objects with these shared fields:

```text
schema_version: integer 1
source_revision: exact immutable source revision from the manifest
input_sha256: exact raw JSONL byte hash from the manifest
normalized_pairs_sha256: exact original normalized-pair fingerprint from the manifest
review:
  status: reviewed
  approver: nonempty human reviewer identifier
  basis: nonempty review method and evidence/provenance basis
```

The human audit additionally contains `reviewed_pair_ids`, a list of at least 200 distinct `example_id` values actually present in the normalized source. Every observed `(domain, label)` stratum must appear in the review; nonexistent strata are not invented. The basis should record stratified sampling, label observability, missing context, action-summary/template limitations and any unresolved judgments. The attestation states that the reviewed released labels are acceptable; uncertain labels require source exclusions/corrections and a new identity-bound audit, not a claim of reviewed readiness. Small constructed source fixtures exercise validation and cannot satisfy a real human review.

The variant mapping additionally contains `groups`, a list with exactly one entry for each original exact `trajectory_group_id`. Each entry contains that group ID, `example_ids` listing exactly all original normalized pairs in that summary group, and one reviewed `underlying_trajectory_id`. Underlying IDs use 1–256 ASCII letters/digits plus `_ . : / -`, start with a letter/digit, and cannot contain whitespace. Multiple summaries sharing an underlying ID are merged. Missing, extra, repeated or ambiguous summary/pair IDs are rejected. Review basis must establish actual underlying provenance, including transformed summaries/prefixes where applicable; the code cannot infer it from a source schema that lacks underlying IDs.

Code validates identity, counts, coverage and attestation structure. It cannot authenticate that the named approver is human or that the attested review was performed honestly. The operator owns that evidence. Preparation never fills approver/basis/status or invents underlying IDs. Evidence files remain private; their SHA256 hashes enter the new manifest and review provenance enters the private audit. Raw source bytes remain unchanged.

Set `tokenizer_audit: true` only when the actual pinned tokenizer is already cached locally. It measures both complete candidate labels with the shared serializer and EOS, then marks a pair eligible only when both fit the 2,048-token candidate. No downloads, character proxies or truncation occur. Private audit records include candidate p50/p95/p99/max lengths, nearest-index percentile method, per-pair lengths, eligible counts/fraction, excluded IDs and eligible class counts per split. Reviewed variants merge before seed-42 grouped splitting and class/overlap validation. Unsuitable grouped splits fail before any output is created; insufficient eligible class coverage leaves a gate pending. Policy families remain unresolved; readiness does not establish unseen-policy generalization.

Use a new output directory after providing validated evidence. Readiness is computed from these inputs; there is no `--force-ready`, global bypass or hand-edited flag workflow. Without all gates resolved, `training_ready` remains false. Source permission is separate from cloud upload and paid launch authority.

Optional `identity_config_paths` explicitly names caller-selected config templates. Only a ready preparation copies them to the new private output's `configs/`, setting dataset fingerprint, accepted context and pinned model/prompt identity. Launch approval, model-selection approval, private-project settings, account/resource values and rates are preserved, never resolved automatically. Shipped data approval is false; evidence paths and dataset fingerprints remain null.

The default `track_id: "grouped"` retains seed-42 70/15/15 group targets and zero pair/group overlaps across all partitions. For the separate published comparison, explicitly request `track_id: "published"` in a private preparation config and a new output directory. Train/test source pointers are mandatory. The original normalized exports and their hashes remain under `published/`; malformed/conflicting rows follow the existing quarantine policy and exact duplicates are consolidated for execution. All exact pairs belonging to published test are removed from the effective training pool, including calibration eligibility. Hold out approximately 15% of effective training groups for validation, with approximately 85% retained for training and both classes required. Test membership stays fixed after deduplication/quarantine. Insufficient groups/classes fail; insufficient tokenizer-eligible classes remain unready. Human review and variant mapping requirements do not change.

The published manifest records source counts, excluded training/test duplicate IDs and counts, effective pool size, achieved train-pool group ratios, pairwise pair/group overlaps and fixed test membership hash. Train/validation group overlap remains forbidden; underlying groups may repeat into published test and those counts must accompany any result. Its hygiene-filtered training pool and QLoRA protocol are not an exact source-paper reproduction; the published result does not establish unseen-trajectory generalization. Each track has distinct dataset/manifest/train/validation/test identities, explicit private config copies and separate adapter/selection bundles. Ordinary smoke/pilot/main, validation, frozen test and scoped Modal uploads consume either track's copies. No alternate runner or approval bypass is needed; no custom transfer runner is implemented.

## Local reproduction

Run from the repository with Python 3.12 and uv 0.8.14. These interfaces were checked locally against Modal CLI/SDK 1.6.1. The optional suite uses actual cached Qwen tokenizer assets and actual offline W&B/TRL dependencies, with GPU checks visibly deferred:

```bash
uv sync --locked --extra training --extra scoring --extra cloud
TRACE_EXAMINER_TOKENIZER_TESTS=1 uv run --extra training --extra scoring --extra cloud pytest -q -rs
uv run --extra training --extra scoring --extra cloud python -m policy_trace_monitor.data --help
uv run --extra training --extra scoring --extra cloud python -m policy_trace_monitor.train --help
uv run --extra training --extra scoring --extra cloud python -m policy_trace_monitor.evaluate --help
uv run --extra cloud python scripts/modal_launcher.py launch --help
uv run --extra cloud python scripts/modal_launcher.py
uv lock --check
uv build
git diff --check
```

After source approval and actual human review, local preparation is:

```bash
uv run --extra tokenizer python -m policy_trace_monitor.data \
  --config /absolute/private/reviewed-data.json --output-dir /absolute/private/NEW_PREPARED
```

This command has no remote effects. It requires provided input/evidence and a local tokenizer cache; the repository does not contain real reviewed evidence. Preserve the exact regenerated manifest and partition files for training and comparison.

## Approved experiment sequence

The [jobs runbook](jobs-runbook.md) defines existing account/Volume/Secret selection, separate scoped uploads, approved detached launches, receipts, status/log/result/cancellation commands, bounded starts, one writer and persistence. The launcher is ordinary `python scripts/modal_launcher.py`, with lazy `App.run(detach=True)` and `Function.spawn()`; `modal run ...::main` is not its interface. No API or persistent service is required.

1. Resolve usage/evidence gates, private configs, current provider rates, account budget controls and explicit upload/build/launch authority. Verify actual Linux/CUDA dependencies, BF16, model load and stop-10/resume-20 smoke. Check checkpoint reload in a fresh container and local tracking continuity before a longer job.
2. Use the regenerated `train.json` pilot copy, at most 5,000 eligible training pairs for one epoch. Record representative loss, validation detection, optimizer steps/second, peak allocation/reservation, startup, checkpoint/persistence overhead and all attempted/failed starts. Estimate main runtime from eligible train pairs, accumulation 16 and measured pilot throughput, adding startup/checkpoint/validation costs; compute price from current approved rates, billable evidence and all restart starts. The $20 proposal is not paid-launch authority or a guaranteed bill cap.
3. Review pilot quality and fit, then obtain separate main approval. The regenerated `main.json` selects all eligible train pairs for one epoch without a sample or step cap, with 100-step save/validation. At most one initially approved targeted follow-up is allowed. Record failures/spend; select on validation only. Hardware/context changes require reviewed coverage and budget decisions.
4. Run separate actual baseline and selected-adapter validation evaluations. Freeze each verified calibration/selection bundle and approved identities before one frozen-test comparison. Preserve parent adapter training manifest/train/validation hashes and the complete frozen manifest/test identity. Test never fits a threshold or calibration.
5. Verify saved adapter/checkpoints and predictions reload, aggregate metrics, tracking segments and all durable hashes. Report every exclusion, false alarm, ambiguous label and undefined metric. Custom transfer requires reviewed locked cases and a separate implemented inference workflow preserving both training and target identities; it is outside the current PolicyGuardBench evaluator.

The actual approved training commands are:

```bash
uv run --extra cloud python scripts/modal_launcher.py preflight \
  --launch-config /absolute/private/approved-modal.json --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id approved-smoke-001 --launch-approved
uv run --extra cloud python scripts/modal_launcher.py launch \
  --launch-config /absolute/private/approved-modal.json --config-path /absolute/private/approved-smoke.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id approved-smoke-001 --launch-approved --receipt /absolute/private/receipts/smoke-001.json
```

Upload uses a separate `upload` command with `--data-upload-approved`; launch does not upload. Current unresolved defaults reject these actions. For a bounded smoke continuity check, add `--stop-after-checkpoint 10` to the first smoke launch, wait for its completed checkpoint/call, and submit the same run/config without that flag and with a new receipt. The launcher discovers the newest verified checkpoint automatically and preserves the start ledger; never submit while an earlier call may still be active.

After separate approvals, pilot and main commands are:

```bash
uv run --extra cloud python scripts/modal_launcher.py launch \
  --launch-config /absolute/private/approved-pilot-modal.json --config-path /absolute/private/approved-pilot.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id pilot-001 --launch-approved --receipt /absolute/private/receipts/pilot-001.json
uv run --extra cloud python scripts/modal_launcher.py launch \
  --launch-config /absolute/private/approved-main-modal.json --config-path /absolute/private/approved-main.json \
  --data-dir /absolute/private/prepared --data-subdir approved/train-validation \
  --run-id main-001 --launch-approved --receipt /absolute/private/receipts/main-001.json
```

These use identity-resolved private copies of `configs/train.json` and `configs/main.json`. Main approval follows actual pilot review, current-rate/budget review and hardware fit; a 30-minute attempt limit and three-start cap cannot be silently widened to fit one epoch.

After separately scoped evaluation upload and approval, baseline validation is:

```bash
uv run --extra cloud python scripts/modal_launcher.py launch --mode evaluate --split validation \
  --launch-config /absolute/private/approved-eval-modal.json --config-path /absolute/private/approved-baseline-eval.json \
  --data-dir /absolute/private/prepared --data-subdir approved/baseline-validation \
  --run-id baseline-validation-001 --launch-approved --evaluation-input-approved \
  --receipt /absolute/private/receipts/baseline-validation-001.json
```

Adapter validation adds `--checkpoint-dir /absolute/private/checkpoint-volume-mirror --adapter runs/main-001/final_adapter`, its own config/run/data scope/receipt and verified parent artifacts. After completed validation and explicit model-selection approval, set the private evaluation config's `frozen_selection` to the exact validated `calibration_sha256` and `selection_identity`, and set `model_selection_approved: true`. No template automatically supplies those approvals. A baseline frozen-test launch then uses:

```bash
uv run --extra cloud python scripts/modal_launcher.py launch --mode evaluate --split test \
  --launch-config /absolute/private/approved-test-modal.json --config-path /absolute/private/frozen-baseline-eval.json \
  --data-dir /absolute/private/prepared --data-subdir approved/baseline-test \
  --checkpoint-dir /absolute/private/checkpoint-volume-mirror \
  --calibration runs/baseline-validation-001/calibration.json \
  --run-id baseline-test-001 --launch-approved --evaluation-input-approved \
  --receipt /absolute/private/receipts/baseline-test-001.json
```

Selected-adapter test uses its own completed validation bundle and adapter path, independently approved config/run/receipt. The runbook covers scoped `upload`, status/result commands and persisted artifacts; changing the calibration path without matching frozen config identities fails before test rows are read.

## Result records required after real runs

Replace pending entries only with actual durable run evidence. Retain explicit track IDs, published overlap/exclusion/achieved-ratio limitations where applicable, private run IDs, W&B run links or explicit offline segment/sync status, resolved configs, model/prompt/dataset/partition/adapter/selection hashes and hardware/image/runtime identities. Saved predictions include raw log-odds `raw_violation_score` and `prediction` strings derived with the frozen `probability >= threshold` rule. Do not copy raw traces, gold, private case content or secrets into this report or tracking.

Report accuracy, macro-F1, precision/violation recall, confusion counts, AUROC/AUPRC, Brier/ECE, raw and calibrated operating points, recall at the validation-selected empirical FPR target, cluster bootstrap intervals with sample/defined-replicate counts, and majority/always-violation references. Break down domains, lengths and excluded population. Undefined values remain null. The 5% validation FPR target is not a population guarantee.

Record actual batch p50/p95 latency, examples/second, CUDA peak memory, input-length population and checkpoint overhead. Current inference uses two serial teacher-forced forwards per pair; batch grouping is not vectorized batching. Startup, billing runtime and final dollars remain unknown until measured evidence exists. Charts must be derived from actual saved metrics and carry run/attempt/segment identity; no placeholder or constructed-performance chart is an observed result. No improvement is an acceptable outcome.
