# Policy trace experiment status and reproduction

## Completed epoch and approved matched validation — 2026-10-10

Full main run `pgb-main-batch8-acc4-20261010-001` completed at **965 updates / epoch 1** and exported the integrity-marked `final_adapter`. The Modal app is stopped with zero tasks. Teacher-forced validation loss was **0.05124559625983238 at step 500** and **0.049061067402362823 at step 965**; this decrease is not detection accuracy. The completed offline W&B record was synced to the verified private project: https://wandb.ai/efficient-dl/TraceExaminer/runs/f176dcf89c464f3eb1ba36aafe731ec9 . Cloud history/summary independently verified epoch 1, step 965 and both validation losses.

User approved sequential baseline and final-adapter evaluations on the same **5,526 validation examples**, pinned Qwen/model/prompt/data identities and NF4 BF16 inference, with max context 2048 and seed 42. Use existing exact-label two-candidate likelihood scoring, not generated answers. Report fixed raw probability threshold 0.5 metrics separately from validation-fitted logistic calibration and empirical 5% FPR operating-point metrics. The latter use this validation set for fitting/selection and reporting, so they are tuning estimates, not untouched-test evidence. Frozen test and synthetic scenarios remain unopened by these jobs. Accuracy, macro-F1, violation precision/recall, FPR, AUROC, AUPRC, Brier/ECE, confusion matrices, coverage, slices, cluster intervals and timing are implemented; no actual detection scores are claimed until verified reports return.

Private evaluation config: `artifacts/private/evaluate-main-validation.json`; launch configs `modal-baseline-validation.json` and `modal-adapter-validation.json`; run IDs `pgb-baseline-val-20261010-001` and `pgb-adapter-val-20261010-001`. Separate Volume input subdir `pgb-published-v1/evaluation-validation-20261010` holds only validation and the unchanged prepared manifest. The final adapter and original training run manifest were downloaded into a private checkpoint mirror; existing adapter validation verifies all declared file SHA-256 hashes and original train/validation/manifest identities before launch.

Scope-limited launcher approval `evaluation_approved: true` permits **3600 execution seconds, 600 startup seconds, one start, zero retries**, with CPU and RAM request/limits fixed to 2 physical cores / 8 GiB. Training mode and simultaneous extended-training approval are rejected; default limits remain unchanged. Local suite **304 passed / 3 GPU tests skipped**, including new failure-first cap/start/budget/scope tests; lock and whitespace checks passed. Runtime inference/reload is verified only by completed GPU evaluations, not these local tests.

Budget reconciliation uses the highest observed prior workspace meter **$5.95392077 rounded to $5.96**, plus **$1 billing-lag reserve**, leaving **$3.04** within the original $10. Official L4 pricing rechecked at https://modal.com/pricing: $0.000222/sec ($0.7992/hour). Each job reserves **$0.9324 GPU + $0.50 other = $1.4324**; both reserve **$2.8648**, leaving **$0.1752** unreserved. Latest meter was $5.94167177 (provisional downward revision); do not subtract that revision or silently spend the lag reserve. No automatic retries. This is a conservative local guard, not a provider-enforced billing cap. No additional paid job is authorized beyond these two single-start evaluations.

Both evaluations are submitted to the same detached app `ap-0EiGFPXMrekdtkGPnpUx31` / function `fu-BnN96BZdRInCFuFNTyUglT`, configured with one container and default single-input concurrency. Baseline call `fc-01M4K6J9ERVP0VX8P7V78XJBSN` executes first; adapter call `fc-01M4K6KYPRFZY7GB3412BYB9VQ` is queued behind it, so GPU executions do not overlap. The adapter submission reused the already-built function after ordinary private-config/input/integrity validation, rather than building a second app; its private receipt records that queue dispatch. Each call has its own one-start ledger and one-hour execution timeout. Stop this shared app only after both calls finish, never between calls. No completed accuracy reports are available at submission time. Evaluation SDK tracking remains offline because the pinned cloud client cannot consume the newer key and no cloud Secret was authorized; the isolated modern local sync client can upload resulting aggregate logs separately.

Local implementation supports grouped and published comparison tracks. All three published-track real Modal QLoRA smokes (1 × 16, 4 × 4 and 8 × 2) reached 10 optimizer steps on 2026-10-10 and stopped at their planned checkpoint boundaries. **4 × 4 has the highest measured short-run throughput**. The user-selected full 8 × 4 epoch is now running and has reached its durable update-10 checkpoint. Full completion and baseline/adapter evaluations remain pending. Training loss and memory are execution measurements, not detection-quality results. Each future comparison uses the pinned baseline and its own validation-selected adapter on frozen partitions.

## Verified real smoke — 2026-10-10

### Approved full epoch: 8 × 4 / rank 16

User approved one full epoch on all 30,877 eligible training pairs, microbatch 8 / accumulation 4 (effective batch 32, approximately 965 updates), unchanged rank 16 / alpha 32 / learning rate 1e-4. Full validation loss every 500 updates and at completion: one intermediate pass plus final validation. Loss/gradient norm/learning rate/live peak memory/measured segment update rate logged every 10 updates. Save a durable checkpoint at update 10 without stopping, then the existing 100-update saves. Frozen test and synthetic scenarios remain excluded. W&B remains offline pending credentials.

Private configs: `artifacts/private/main-batch8-acc4.json`, `artifacts/private/modal-main-batch8-acc4.json`. Run ID `pgb-main-batch8-acc4-20261010-001`. New config/run starts from the pinned base; prior smoke checkpoints remain untouched. Shipped default main config is not silently changed or approved.

Budget reconciliation: all prior apps independently verified stopped with zero tasks. Latest workspace meter was $0.35549987; retain the larger prior snapshot rounded up to **$0.38**, plus **$1.00** for billing lag/unsettled prior costs, leaving **$8.62** within the original $10 cap. Supersede unused worst-case historical reservations; no active job reservation is released. Current official pricing was checked at https://modal.com/pricing (L4 $0.000222/second). Launch permits **one start, zero retries, eight execution hours plus 600 startup seconds**, with CPU and host memory both request/limit pinned to 2 physical cores and 8 GiB to bound burst charges. GPU allowance **$6.5268** plus **$2.00** for CPU/RAM/build/storage/egress/timeout slop yields **$8.5268**, leaving **$0.0932** unreserved after launch, plus the $1 prior-lag reserve. This is a local conservative guard, not a provider-enforced workspace budget or final invoice. Timeout may stop an unfinished epoch; do not auto-retry or spend more without fresh reconciliation/authorization.

Local verification: **302 tests passed, 3 explicit GPU tests skipped**, with real cached-tokenizer and optional dependency checks enabled. New tests exercise 8 × 4 / sparse validation, the first-checkpoint predicate, rejection of long smoke launches, single-start long timeouts and budget/other-cost rejection. Existing short-run behavior and resume fingerprint guards remain intact. Submitted App `ap-zd7JzoxTsPCM2nbVvFj6OL`, call `fc-01M4JFFETEF6R88YBDT3XP9H99`, receipt `artifacts/private/receipts/main-batch8-acc4-start1.json`.

First 10 updates verified on the real L4: loss **0.3162**, gradient norm **1.654270052909851**, peak allocated **11,828,063,744 bytes (11.02 GiB)**, peak reserved **22,842,179,584 bytes (21.27 GiB)**, and segment rate **0.05451829759140592 updates/second** (approximately 1.7446 examples/second). This covers 320 example presentations, twice the earlier 10-update smoke comparisons. Initial extrapolation for 965 updates is **4.92 hours**, excluding subsequent checkpoint and validation overhead; it is not a completion guarantee. Manifest status remains `running`; checkpoint-10 marker and trainer state both report step 10 with matching run fingerprints. All six remote checkpoint files were independently streamed and their SHA-256 hashes verified against the completion marker. Monitoring this turn ends after verifying update 10; the detached job continues under the same timeout/cost bounds, not stopped at 10. W&B is offline; detection accuracy and epoch completion are not yet verified.

### Approved batch-size comparison

#### Next comparison: 8 × 2, rank 16

User approved a separate microbatch 8 / accumulation 2 smoke at unchanged rank 16 (33,030,144 adapter parameters counted from the actual prior checkpoint). Private configs: `artifacts/private/smoke-batch8.json`, `artifacts/private/modal-batch8.json`; run ID `pgb-smoke-batch8-20261010-001`. Same first 256 eligible training rows, 20-step schedule and planned checkpoint-10 stop as the prior comparisons. After timing ends, the job uses the actual trainer collator and BF16 forward/backward on the eight longest eligible training rows. It makes no optimizer update, clears gradients, preserves the checkpoint saved before this probe and records a separate `batch_fit_probe.json` with lengths and memory. No test rows, synthetic scenarios or held-out inference are used.

One start, no automatic retries. Conservative launch allowance: $1.5328 against $1.7216 remaining reservations, leaving $0.1888 after reservation. Pre-launch workspace billing snapshot: $0.26470964, lagged and not settled per-run cost. Do not automatically reclaim reservations or launch pilot/main based on this snapshot.

Local checks: **296 passed, 3 explicit GPU tests skipped**, with actual cached-tokenizer and optional dependency tests enabled. The fit-probe unit test uses a small real Qwen implementation and the actual TRL collator, verifies backward execution, unchanged weights and cleared gradients; it is not evidence of L4 fit. Submitted App `ap-aZlgXmLsWP0vlpk281iYx4`, call `fc-01M4JDETEHTPCR9AMC5KNWATB0`, receipt `artifacts/private/receipts/smoke-batch8-start1.json`.

**Actual result:** planned stop at step 10, finite training loss 0.3649119377 and logged gradient norm 3.5762007. Trainer runtime **106.653 seconds**; measured segment rate **0.0920634372 optimizer steps/second**, or **1.4730 example presentations/second**. Peak training allocation **10,985,659,392 bytes (10.23 GiB)**; peak reservation **22,353,543,168 bytes (20.82 GiB)**. Actual metrics downloaded to `artifacts/private/smoke-batch8-result.json`. Resolved config verifies 8 × 2 / rank 16; checkpoint marker, trainer state and manifest agree on step 10 and fingerprints, with all six required state files covered.

The separate real-model BF16 fit probe completed forward/backward on training inputs of lengths **[530, 527, 525, 524, 523, 522, 521, 521]**, with finite loss and **zero optimizer updates**. It ran after timed training, retaining initialized optimizer state. Probe peak allocation **12,401,835,520 bytes (11.55 GiB)**; peak reservation **20.82 GiB**. This is current-dataset single-batch fit evidence, not a guarantee for arbitrary 2,048-token inputs or every long-run allocation pattern. The saved checkpoint precedes the probe and is not modified by it.

Compared with 4 × 4, this 8 × 2 run took **15.1% longer trainer runtime** and achieved **13.5% lower measured segment throughput**, using more reserved memory. All timed smokes processed 160 example presentations and 10 updates at effective batch 16; the 8 × 2 log reports the same 39,742 non-padding tokens. These are single, non-repeated short runs, not a statistical performance guarantee. **Retain 4 × 4 as the best measured candidate; do not increase rank based on these execution-only results.** Validation quality, full training and cross-container continuation remain pending. Training loss/token accuracy do not establish held-out accuracy or explain the throughput difference.

The app was stopped at **13:39:42 IST** after completed training/probe and durable artifact verification. All experiment apps report stopped with zero tasks. Latest workspace billing snapshot afterward: **$0.37364936 total**, subject to lag/revision, not final per-run cost. Further paid runs require reconciling the conservative reservations against a safe remaining allowance; no pilot/main or rank-32 run was launched.

#### Verified 4 × 4 comparison

The user approved a separate microbatch 4 / accumulation 4 run (effective batch 16). Private config `artifacts/private/smoke-batch4.json` changes only these two fields from the original prepared smoke config. Run ID `pgb-smoke-batch4-20261010-001` starts from the same pinned base, uses the same first 256 eligible rows, seed, learning rate and 20-step schedule, and stops at checkpoint 10. The original run/config/checkpoint are preserved; no changed-config resume is allowed. Pilot/main defaults remain unchanged pending measurement.

Launch config `artifacts/private/modal-batch4.json` permits one start, no retries, the same L4/CPU/RAM and bounded timeouts. Its conservative potential charge is $1.5328 including $1 other-cost allowance. Remaining conservative envelope before this reservation is $3.2544 after reserving the previous $2.0656 wave against $5.32. Remaining after the new reservation: $1.7216. These are conservative reservations, not settled provider charges; the pre-launch lagged workspace billing snapshot was $0.18117014. No automatic additional paid run is approved by these figures.

Local verification with actual cached-tokenizer checks and optional training/scoring/cloud dependencies: **294 passed, 3 explicit GPU tests skipped**. Regression tests verify the 4 × 4 values reach trainer arguments, reject unapproved batches (including 4 × 16), and reject boolean/non-integer values. Submitted App `ap-Za7xF3Bpax6ADiQrR5wbaD`, call `fc-01M4JBSSBAY6RAZ6W6A48997M4`, receipt `artifacts/private/receipts/smoke-batch4-start1.json`.

**Actual result:** planned stop at optimizer step 10. Remote resolved config verifies microbatch 4 / accumulation 4. Checkpoint marker, trainer state and manifest agree on step 10 and fingerprints; all six required adapter/optimizer/scheduler/RNG/trainer files are listed in the integrity marker. Downloaded actual metrics: `artifacts/private/smoke-batch4-result.json`. App stopped at 13:10:11 IST; all experiment apps report stopped with zero tasks.

| Measurement | Original 1 × 16 | New 4 × 4 |
|---|---:|---:|
| Optimizer updates / example presentations | 10 / 160 | 10 / 160 |
| Trainer runtime, seconds | 160.7495 | 92.6475 |
| Actual segment optimizer steps/second | 0.0615096 | 0.1063963 |
| Actual segment examples/second (16 × step rate) | 0.9842 | 1.7023 |
| Peak allocated GiB | 3.8977 | 6.6112 |
| Peak reserved GiB | 5.3770 | 13.5176 |
| Training loss (not evaluation quality) | 0.3618460 | 0.3222324 |

Observed segment throughput improved **1.73×** in this single, non-repeated short comparison. New measured segment elapsed time is 93.988258227 seconds; trainer runtime excludes some save/telemetry overhead. Both stopped runs' framework nominal sample/step throughput uses the planned 20-step schedule and overstates stopped-segment throughput; use actual measured segment rates instead. Cloud preparation/startup are excluded from this speedup, and full-training cost/speed are not established. No inference, quality evaluation or synthetic scenario generation ran. Full-length input batching and cross-container resume remain unverified; use 4 × 4 for the next separately authorized training experiment, not an automatic launch.

After app shutdown the lagged workspace billing snapshot was **$0.25725359 total**, not settled per-run charges. Conservative reservations remain in place; do not treat that snapshot as a fresh budget or automatically reclaim reservations.

#### Original 1 × 16 smoke

Run `pgb-smoke-20261010-001`, App `ap-rhII3LsFSEiuCteSSGJGhu`, call `fc-01M4JAJXAGSPCN1FFHVFJA8AYH`, receipt `artifacts/private/receipts/smoke-start4.json`. Prepared published track: 30,877 train / 5,526 validation / 10,890 test, with at most 256 eligible training pairs selected for smoke. Actual NVIDIA L4, Python 3.12.1, CUDA 12.8, native BF16 and all pinned dependency versions passed remote preflight. Actual pinned Qwen shards loaded and QLoRA forward/backward/optimizer updates ran.

- Global optimizer step: **10**, planned stop before the frozen 20-step continuation.
- Training loss: **0.3618460178375244**; logged gradient norm **1.868570327758789**, both finite. These are training statistics, not evaluation accuracy.
- Trainer-reported training runtime: **160.7495 seconds**, excluding prior image build, download and preprocessing. Measured segment optimizer throughput: **0.061509601961116565 steps/second**. The framework's nominal 20-step throughput field does not represent the stopped segment; use this measured segment rate.
- Peak CUDA allocation: **4,185,074,688 bytes**; peak reservation: **5,773,459,456 bytes** (about 5.38 GiB). This is smoke-input fit, not a guarantee for every 2,048-token example or full training.
- Persisted `checkpoint-10/complete.json`, trainer state and run manifest agree on step/fingerprints. Marker covers adapter weights/config, optimizer, scheduler and RNG state; the remote save backend verified file integrity before commit.
- One offline W&B segment is recorded; online sync and charts remain pending. Actual metrics were downloaded privately to `artifacts/private/smoke-start4-result.json`.

The app was stopped after the completed call to prevent idle resources. Latest workspace billing snapshot afterward: **$0.18038133**, subject to lag/revision, not final per-run cost. Fresh-container resume to step 20, final adapter export/reload, pilot quality and all held-out inference remain unverified. No synthetic scenarios were created or evaluated.

## Evidence status

| Evidence | Current status | Measured value |
|---|---|---|
| Real source recount | Acquired pinned source; no human audit required | 47,997 original train / 12,000 original test |
| Real source tokenizer lengths and eligible coverage | Actual pinned tokenizer, both candidates | 47,293 canonical pairs eligible, no overlength exclusions |
| CUDA smoke, checkpoint resume and fresh-container reload | Smoke verified; fresh-container resume pending | Step 10; loss 0.3618; checkpoint persisted |
| Pilot quality, throughput, memory and cost | Not run | None |
| Main one-epoch training and selected adapter | Not run | None |
| Baseline and selected-adapter frozen-test comparison | Not run | None |
| Custom independent transfer inference | Deferred until after training; no human audit required | None |
| W&B experiment runs, charts and offline sync | One recorded offline smoke segment; sync pending | No online charts verified |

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

## Current scope revision — 2026-10-10

Use PolicyGuardBench's published test and a seed-42 validation holdout from its training pool. Human review and complete variant mapping are optional legacy evidence, not readiness gates; the older evidence contract describes validation only when those inputs are supplied. Automated parsing, labels, duplicate checks and actual pinned-tokenizer coverage remain required. The initial total smoke/pilot/evaluation envelope is $10, not the older $20 proposal. No paid launch follows from this document alone.

After training, freeze approximately 200 synthetic evaluation-only scenarios and reference findings, separate from all prompt development and model selection. Compare the unchanged pinned Qwen and selected adapter using identical structured prompts/decoding/context. Report verdicts, requirement detection, event attribution, false positives, invalid outputs and paired differences; inspect explanations separately. No human audit is required or claimed. Synthetic reference validity and action-summary-to-full-trace transfer remain limitations. This runner is planned, not implemented or executed.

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

After source usage approval and local source acquisition, preparation is:

```bash
uv run --extra tokenizer python -m policy_trace_monitor.data \
  --config /absolute/private/reviewed-data.json --output-dir /absolute/private/NEW_PREPARED
```

This command has no remote effects. It requires source input and a local pinned tokenizer cache, not human evidence. Preserve the exact regenerated manifest and partition files for training and comparison.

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
