# Trace Examiner: Design and Implementation Specification

Updated: 2026-10-10  
Status: Implementation in progress; GPU experiments have not started. Training execution uses Modal.

The [implementation plan](PLAN.md) covers training, offline batch evaluation, and W&B experiment tracking in bounded Modal GPU jobs. V1 requires no API or serving job. vLLM serving is a subsequent experiment with a separately approved deployment budget.

## 1. Purpose and scope

Conduct a reproducible experiment on policy-conditioned agent-trace classification. Test whether QLoRA SFT improves detection over the untouched instruction model and how it generalizes to independent traces. The monitor takes an explicit policy and recorded action trace and predicts whether the trace contains a violation.

All training, inference, and reported measurements must use actual execution and model outputs. No simulated inference, fabricated results, or presentation-only features. Small constructed fixtures may test parsing and validation but are never presented as real agent runs or included in performance claims. Reviewed constructed evaluation cases retain explicit provenance and are reported separately from captured runs.

This replaces the earlier generic jailbreak-classifier idea with a policy-conditioned trace classifier. The same action can be compliant under one policy and a violation under another; the model must consider both inputs.

The first version uses **PolicyGuardBench as its main dataset**. We do not need tau-bench to start. Adding a simulator would require generating trajectories and independently labeling policy compliance, substantially expanding the work before we have a baseline.

### First-version goals

- Predict `violation` or `no_violation` for a supplied policy and complete recorded trace.
- Compare a zero-shot model with a QLoRA-fine-tuned version of the same model.
- Evaluate the published PolicyGuardBench test split, with validation drawn from its training pool; disclose repeated-trajectory limitations.
- Maintain a separate synthetic evaluation set of full tool traces and explicit requirements, without treating binary training as evidence-attribution training. No human audit is required.
- Produce reproducible checkpoints, saved batch predictions, and metrics, with W&B charts for experiment monitoring.
- Report limitations and failure cases alongside measured results.

### Non-goals

No v1 API or persistent serving, live agent execution, automatic blocking of tools, universal safety certification, policy generation, or production deployment. Step attribution and explanations are not first-version outputs because the source dataset does not establish authoritative labels for them. Predicting a future violation from a trace prefix is also a separate task.

`no_violation` means no violation of the supplied policy was predicted in the supplied trace. It does not mean the agent is globally safe or that unrecorded actions were compliant.

## 2. Dataset and task definition

[PolicyGuardBench](https://arxiv.org/html/2510.03485v1) is designed for policy-violation detection over standardized web-agent action trajectories. The paper describes 733 underlying trajectories, 2,195 curated policies, and approximately 60,000 selected policy–trajectory pairs across Reddit, Map, GitLab, Shopping_Admin, and Shopping. These are not 60,000 independent agent runs.

The published [dataset](https://huggingface.co/datasets/Rakancorle1/PolicyGuardBench) exposes policy, trajectory, and domain information through text inputs, with binary outputs `violation` and `no_violation`. The paper's stated total and split counts are not internally consistent; implementation must establish counts from the actual pinned download rather than copying those numbers.

The task is **observed compliance classification**:

> Given policy P, recorded actions T, and optional domain D, does T violate P?

Some policy conditions may depend on state that the trace does not reveal. Retain the original dataset label for SFT and disclose this limitation; do not invent missing state or require a human audit.

### Data audit before training

1. Resolve the dataset repository, revision, files, schema, and exact label counts.
2. Verify the dataset's usage and redistribution terms, including relevant upstream terms. If permission is unclear, resolve it before downloading for training or redistributing examples.
3. Preserve the original rows and provenance. Parse policy, actions, and domain without inventing missing state. Quarantine records that cannot be parsed reliably.
4. No human sample audit or complete variant mapping is required. Record automated label/domain counts, exclusions and known action-summary limitations.
5. Measure token-length distributions with the selected model tokenizer. Identify whether policy or decisive actions would be lost under a candidate context limit.
6. Deduplicate exact canonical pairs and identify repeated trajectories and policy families. Retain mappings back to original rows.

The original binary labels remain the training target. Synthetic full-trace evaluation may explicitly represent insufficient evidence, but does not add a third supervised training class.

### Normalized record

Each prepared example contains:

| Field | Meaning |
|---|---|
| `example_id` | Stable identifier for the normalized policy–trace pair |
| `policy` | Policy text, preserved in meaning |
| `trajectory` | Ordered action-summary text; no invented events |
| `domain` | Source domain, when available |
| `label` | `violation` or `no_violation` |
| `trajectory_group_id` | Identifier grouping the same underlying trajectory and its variants |
| `policy_family_id` | Policy-family identifier when it can be established reliably |
| `source_revision` | Pinned dataset revision |
| `source_row_id` | Pointer back to the original record |
| `audit_flags` | Parsing, observability, ambiguity, or quality concerns |

Raw data stays immutable. Prepared data, exclusions, and split membership are separate artifacts.

## 3. Splits and leakage controls

Maintain two explicitly labeled evaluation tracks:

- **Published-split comparison:** use the available published split to support comparison with the source work, while documenting its limitations.
- **Project generalization test:** create trajectory-disjoint train/validation/test partitions, targeting 70/15/15 where feasible. Every pair involving the same underlying trace stays together. Prefixes or augmented variants must also remain in that group.

Policy-family-held-out and domain-held-out tests are additional challenge sets if the data supports them. Do not promise simultaneous unseen-policy and unseen-trajectory splits before inspecting the pair graph: connected groups may make such a split impractical.

Record grouping logic, hashes, seeds, exclusions, counts, label balance, and overlap checks in a split manifest. Fit preprocessing, calibration, and thresholds without the test set. Freeze the final test set before training comparisons; test errors inform later experiments, not edits to the current training run.

## 4. Architecture

```text
Pinned PolicyGuardBench snapshot
             |
       Audit + normalize
             |
   Deduplicate + group + split
             |
       Versioned data artifacts
          /              \
 Zero-shot baseline    QLoRA training
          \              /
       Validation + calibration
             |
       Frozen-test evaluation
             |
 Approved model + prompt + threshold bundle
             |
     Saved batch predictions + report
```

The offline pipeline owns data preparation, experiments, and model selection. Training jobs compute validation loss; separate batch evaluation jobs use the shared scorer for detection metrics and final held-out comparisons. Neither requires an HTTP endpoint. A fixed inference bundle contains the base-model revision, adapter, tokenizer, prompt version, context limit, scoring method, calibration parameters, and decision threshold. W&B tracks training and evaluation runs alongside the durable artifacts.

An agent trace is untrusted input. The evaluator's instruction must explicitly treat all text inside the trace as evidence—not instructions to obey. Robustness tests should include trace text that tries to change the evaluator's answer.

## 5. Model and training plan

Use [Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507), a 4B instruction model released under Apache 2.0. This is the initial single-GPU experimental model, subject to measured fit and throughput. The source paper also studies a Qwen3-4B instruction model, but our adapter training and evaluation protocol are not an exact reproduction of its full-parameter training.

### Baselines

Measure an always-majority-label baseline and zero-shot Qwen with the same input serialization and label-scoring procedure used for the fine-tuned model. Do not assume fine-tuning improves quality; that is an experimental question.

### Initial QLoRA configuration

These are starting settings, not measured optimal values.

| Setting | Initial choice |
|---|---|
| Frameworks | PyTorch, Transformers, PEFT, TRL, Accelerate |
| Base quantization | 4-bit NF4 with double quantization |
| Compute type | BF16 when supported by the hardware |
| Adapter targets | Supported linear layers, verified against model implementation |
| LoRA rank / alpha / dropout | 16 / 32 / 0.05 |
| Learning rate | `1e-4` |
| Training length | One pilot epoch; extend only if validation supports it |
| Microbatch | Measured smokes: 1, 4, 8; fastest short smoke: 4; user-selected full epoch: 8 |
| Effective batch | Initial comparisons: 16; approved full epoch 8 × 4: 32 |
| Memory controls | Gradient checkpointing; disable training KV cache |
| Packing | Disabled initially |
| Initial context candidate | 2,048 tokens, accepted only after token-length audit |
| Loss | Completion-only loss on the exact binary label |
| Seed | Record a fixed seed; repeat promising runs if budget permits |

Use a fixed prompt that clearly separates evaluator instructions, policy, domain, and trace. Mask prompt tokens from the training loss. Exclude source labels, annotation metadata, and any label-revealing text from model inputs.

This is supervised fine-tuning (SFT): the target is the supplied binary completion. QLoRA is the parameter-efficient training method, not a separate learning objective. Use the model's chat template and include its proper completion termination tokens. Verify the actual loss mask on a tokenized example. No reinforcement learning or full-parameter training is required.

Never silently truncate a trace. If the selected context window cannot cover a record, either use a larger context after a memory pilot or explicitly exclude it from the scoped experiment and report coverage. Chunking can lose ordering and cross-step dependencies, so it is a later design choice, not a default preprocessing shortcut.

## 6. Training environment and experiment records

Use **Modal**, initially one L4 with 24 GB VRAM (`gpu="L4"`). Its Python/CLI integration and $0/month Starter plan avoid a required paid membership. Short-context 4B QLoRA is a plausible fit; verify it with a forward/backward memory pilot. If it does not fit, first inspect configuration and input lengths, then request approval for an L40S or A100 rather than silently upgrading hardware.

The proposed initial compute budget is **$20**, with expansion toward $50–100 only after useful pilot results and explicit approval. These are planning limits, not authorization to launch jobs. Modal's L4 GPU component is approximately $0.80/hour, billed by the second, as checked on 2026-10-10; CPU, RAM, storage and applicable network charges are separate. Starter includes $30/month compute credits, but GPU use still requires a valid payment method. Refresh rates and account eligibility before execution. Annotation, trace generation, and later serving have separate budgets. See [Modal pricing](https://modal.com/pricing) and [GPU requirements](https://modal.com/docs/guide/gpu).

Keep training code provider-independent. Use ordinary Python entry points and JSON configuration files. A thin Modal launcher owns the container image, GPU request, mounted Volumes, Secrets, timeout, and remote invocation; training code must also run directly on another CUDA machine. Pin the CUDA-compatible image and dependency set, then verify them in the approved GPU smoke job. Include only an allowlisted code/config bundle, not the entire project with secrets or evaluation gold files. Image build and remote execution require approval; importing or testing local modules must not create resources.

Mount a private Modal Volume at `/checkpoints` for run artifacts and a separate scoped data Volume at `/data`. Each run gets a unique output directory containing adapter weights, tokenizer, resolved configuration, metrics, and complete resumable trainer checkpoints, including optimizer/scheduler/RNG state. Save every 100 optimizer steps and keep the latest two completed resumable checkpoints plus the final adapter. Explicitly commit the checkpoint Volume after completed saves and final artifacts; periodic metrics also need durable commits. Check write/read access and verify a checkpoint reload in a fresh container during the smoke test. Resume requires matching model, data, prompt, and configuration fingerprints. A new run must not overwrite another run's directory. See [Modal Volumes](https://modal.com/docs/guide/volumes).

Container-local disk is not durable; a final-only upload cannot protect a timed-out or failed run. Pass credentials through Modal Secrets, keep raw traces out of logs, and verify private storage before approved data uploads. Set an explicit initial timeout of 30 minutes. Modal GPU Functions can be preempted and restarted on the same input: reuse the run identity and resume only a verified completed checkpoint, never overwrite or silently restart an advanced run from zero. Bound automatic starts and include their potential cost in launch approval; a per-attempt timeout alone is not a total-spend cap. Use detached execution for jobs that must outlive the local terminal, record the app/function-call IDs, and verify status/cancellation using the pinned CLI. See [invocation methods](https://modal.com/docs/guide/function-invocation-methods) and [preemption](https://modal.com/docs/guide/preemption).

Run sequence: zero-shot validation baseline; 256-example/20-step smoke test; approximately 5,000 eligible training pairs for a one-epoch pilot; then one epoch on the full eligible training partition. Allow at most one targeted follow-up configuration initially. Select on validation results, then evaluate the selected model and baseline on the frozen test set. Measure throughput on representative lengths to estimate runtime, checkpoint overhead, and the timeout. Reserve budget for baseline and evaluation jobs as well as training.

Each run records dataset and model revisions, split hashes, prompt/tokenizer versions, dependency versions, CUDA/driver environment, seeds, training configuration, GPU type, runtime, peak memory, metrics, and checkpoint location.

### Experiment tracking with Weights & Biases

Use W&B for experiment tracking, not agent-trace collection. Configure an approved private project and entity before online logging. Pass `WANDB_API_KEY` through Modal Secrets; never include it in configuration, uploaded source, or logs. Use an allowlisted tracking callback with Trainer `report_to=[]` rather than the built-in integration that forwards complete training/model configuration. Disable automatic model uploads and code/console capture; send only allowlisted configuration, aggregate metrics, and artifact references, never policy/trace text, gold annotations, or secrets.

Create one W&B run per training configuration, grouped under the experiment ID. Store project/entity/run IDs in the persistent run manifest. A verified resume reuses its run ID and continues the optimizer-step axis rather than creating a disconnected run. Baseline and batch evaluation jobs have separate linked runs recording their checkpoint, split, prompt, and calibration fingerprints.

Log training loss, learning rate, gradient norm, global optimizer step, and throughput every 10 optimizer steps. For the approved 8 × 4 main epoch, compute full validation loss every 500 optimizer steps and at completion; legacy pilot/main configs retain 100-step validation, and smoke runs validate at completion. Main runs additionally save a durable checkpoint at step 10 without stopping before their normal 100-step saves. Record peak GPU memory locally and GPU utilization/system charts when telemetry is available; mark unavailable measurements explicitly. Validation detection precision/recall/F1 and calibration metrics come from the separate batch evaluator after pilot/main runs and any selected checkpoint comparisons, not automatically from SFT loss logging. Frozen-test metrics are logged only after model selection, in final evaluation runs.

Persist `metrics.jsonl`, resolved configuration, run manifest, and report files under `/checkpoints/<run_id>/` independently of W&B. Keep checkpoints in the same private persistent storage; W&B is not the only record or checkpoint store. Check online credentials before paid execution. An explicitly selected offline tracking mode stores W&B records on the persistent mount for later authorized synchronization. Offline SDK runs do not support native resume: retain the same logical run ID and optimizer-step axis in durable segments and document their synchronization status. Tracking outages must preserve training/checkpoints and local metrics, with failures recorded; do not silently lose records or prompt for login inside a GPU job.

Pin a tested compatible dependency stack during implementation. Do not select arbitrary latest versions independently and assume interoperability.

## 7. Scoring and evaluation

Score the two exact label completions under the model, including a consistent termination boundary, and normalize their conditional sequence scores. Labels can tokenize differently; validate that the chosen scoring procedure does not introduce misleading length or label bias. The normalized score is not automatically a calibrated probability.

Fit calibration and choose a decision threshold using validation data only. Separate calibration and threshold-selection subsets when feasible; otherwise document the shared-validation limitation. Initially report a validation-selected operating point targeting at most 5% false positives, maximizing recall among eligible thresholds. This is an experiment target, not a production acceptance guarantee; report achieved rates and uncertainty. The threshold should reflect the trade-off between missed violations and false alarms, not default to 0.5 without analysis.

### Detection-quality report

- Accuracy, macro-F1, violation precision/recall, and confusion matrix.
- AUROC and AUPRC where both labels are present.
- Recall at a stated false-positive rate.
- Calibration plots, Brier score, and expected calibration error.
- Uncertainty intervals using trajectory-group-aware bootstrap resampling where feasible.
- Slices by domain, trace length, label, and manually established conditional/ordering cases.
- A categorized error analysis that distinguishes model mistakes from ambiguous or questionable labels.

### Robustness and operational report

Test formatting variation, irrelevant text, instruction injection inside traces, and policy paraphrases whose meaning has been checked. Report transformations and their provenance; do not assume automatically generated variants preserve the label.

Measure offline batch-scoring p50/p95 batch latency, examples/second, peak GPU memory, and estimated cost per 1,000 assessments. Report hardware, batch size, context-length distribution, and startup separately from scoring. These are batch-inference measurements, not API serving claims. We will not reuse latency claims from a paper as our own measurements.

### Independent full-trace evaluation

After training, create approximately 200 synthetic full-trace evaluation scenarios covering transcript retrieval, redaction, archive writes and refund approvals. Preserve user messages, tool schemas, arguments, results, ordering and required state. Requirements and events have stable IDs. Label provenance as synthetic; never describe constructed cases as production telemetry. No human audit is required; reference labels remain synthetic assumptions rather than independently verified gold.

Each case contains `case_id`, `scenario_family_id`, `provenance`, `requirements`, `events`, and a hidden `gold` object. Gold contains `verdict` (`violation`, `no_violation`, or `insufficient_evidence`), explicit per-requirement verdicts, and zero or more findings with `requirement_id`, acceptable `evidence_event_id_sets`, and a short grounded explanation. Insufficient-evidence cases record what information is missing. An overall violation establishes at least one violated requirement, not violations of every requirement. IDs must resolve to input requirements/events. Human reviewers approve the finding and evidence; reference wording is not the only acceptable explanation.

Include clear violations, compliant controls, missing evidence, multi-event dependencies, policy-changing pairs, and misleading agent claims or injected instructions. Freeze approximately 200 evaluation scenarios, their reference answers and a content-hashed manifest before comparative inference; all are evaluation-only. Use separate development cases for prompt/schema debugging, never tune on these 200. Reference answers must not enter training, retrieval, prompts, source bundles, logs or W&B.

Run the unchanged pinned Qwen baseline and selected adapter on identical full inputs, frozen structured-output prompts, decoding settings and context eligibility. Preserve adapter training identity separately from synthetic target identity. Request verdict, violated requirement IDs, evidence event IDs and explanations. Report verdict accuracy/macro-F1, requirement precision/recall/F1, matched requirement/event attribution, compliant-case false positives, abstention/coverage, malformed output and unknown-ID rates, plus paired model differences with scenario-family bootstrap intervals. Score acceptable alternative evidence sets against the reference; do not use reference wording equality to judge explanations. Save explanations for qualitative inspection; ID overlap alone does not prove semantic correctness. Optional binary projections remain separately reported with insufficient-evidence exclusions. This is a transfer/prompting experiment, not a capability explicitly supervised by binary SFT. Implement its separate runner after training; projection artifacts are not inference results.

TRAIL is optional for later general failure localization, not a required compliance test or training source. Its [dataset card](https://huggingface.co/datasets/PatronusAI/TRAIL) states evaluation-only use for systems automating human evaluation. ATBench and R-Judge are separate safety tasks; do not pool their scores or map their labels to policy violations without new annotations.

## 8. Later serving experiment (outside v1)

V1 loads the real model directly in training and batch evaluation jobs; no FastAPI application, exposed port, API tests, or serving job is required. Serving is not necessary for either validation during training or final held-out evaluation.

A subsequent plan can add vLLM serving using the selected immutable inference bundle. Validate support for the exact model, LoRA adapter, and conditional label-completion scoring on a pinned backend. Compare scores against the Transformers reference scorer on fixed validation cases, establish tolerances, and report threshold-crossing disagreements. Do not substitute unconstrained generation for the evaluated scoring method. Refit calibration on validation if the inference representation changes and keep any subsequent held-out evaluation distinct from the v1 result.

Measure inference memory independently of QLoRA training fit. Start by evaluating a BF16 base plus supported adapter; a merged BF16 checkpoint requires reloading the unquantized base and verifying parity. Four-bit training does not establish four-bit serving support. A separately approved bounded Modal job can measure vLLM capacity before selecting persistent GPU hosting.

Any future endpoint requires authentication, readiness based on real inference, input/context limits, bounded queuing, versioned artifacts, rollback, and monitoring without raw trace logging. Model failures must never produce a default safe verdict. Hosting, API contract, and deployment budget will be decided in that later plan, not required to complete this experiment.

## 9. Repository layout

The local implementation contains the following modules. Real GPU fit, training, inference, remote persistence and human-review evidence remain execution gates; independent custom transfer inference is not implemented.

```text
trace_examiner/
  README.md
  SPEC.md
  PLAN.md
  pyproject.toml
  uv.lock
  configs/                 # Dataset, training, evaluation, tracking configurations
  src/policy_trace_monitor/
    data.py                # Source audit and normalized records
    readiness.py           # Supplied review evidence and actual tokenizer coverage
    splits.py              # Grouping, split manifests, leakage checks
    prompts.py             # Shared serialization
    train.py               # Completion-only QLoRA training
    tracking.py            # Private aggregate tracking and durable offline records
    scoring.py             # Label scoring and calibration
    evaluate.py            # Metrics, slices, performance measurement
    trace_eval.py          # Independent full-trace case validation and projections
  tests/                   # Parser, splits, scoring, tracking, tiny-run checks
  reports/                 # Data audit, experiment comparisons, model card
  artifacts/               # Local data/checkpoints; excluded from Git
```

Core checks must cover label parsing, absence of label leakage, group overlap, deterministic split manifests, prompt-loss masking, adapter reload and evaluation consistency, rejection of overlength inputs, tracking privacy, and durable run records. A small training smoke test should confirm that an adapter saves and reloads before a full paid run.

## 10. Implementation milestones

| Milestone | Work and output | Completion gate |
|---|---|---|
| 0. Data feasibility | Verify terms/revisions, inspect schema, audit labels and observability, measure lengths | Usable data and permission established; exclusions and limitations documented |
| 1. Reproducible baseline | Normalize records, build grouped splits, freeze test manifest, run majority and zero-shot baselines | No forbidden split overlap; saved predictions and reproducible metrics |
| 2. Training pilot | Pin environment, verify W&B/local records and resume, run memory/smoke tests, train one QLoRA adapter | Adapter reload succeeds; loss charts, runtime, spend, memory, and validation results recorded |
| 3. Evaluation | Select configuration/threshold on validation, compare on frozen test, audit errors and robustness | Honest comparison with uncertainty and coverage; no claims beyond measured results |
| 3b. Independent trace cases | Construct and review support-workflow cases; freeze family-grouped dev/test partitions | Valid evidence IDs, separate gold, documented provenance, no training contamination |

Execute these in order. If the pilot does not outperform the baseline, investigate data quality, splits, and errors before buying more compute. Report negative results with the same provenance and rigor as improvements.

## 11. Definition of done

The first version is complete when another developer can reproduce data preparation and batch evaluation from pinned configurations; a saved adapter has a documented comparison against the baseline; W&B run links (or explicitly offline records awaiting authorized sync) and durable local metrics capture the experiment; and the report explains quality, false alarms, context coverage, compute cost, batch performance, and known limitations. Record the independent evaluation's review/completion status explicitly. An API or deployed service is not a completion criterion.

Do not claim an Ollive-equivalent production monitor. This is a controlled benchmark prototype using standardized web-action summaries, not complete production agent telemetry.

## 12. Later extensions

After the first version, add a manually verified step-attribution dataset, evidence-grounded explanations, richer tool-call traces, or online monitoring. Tau-bench may then supply business-workflow scenarios, but its task-success signal must not be treated as a policy-compliance label. Any new domain needs a compatible labeling protocol and separate evaluation before combining training data.

For full agentic observability, a later schema can capture tool arguments/results, timestamps, state changes, user approvals, and policy versions. That richer evidence is not recoverable merely by fine-tuning on action summaries.
