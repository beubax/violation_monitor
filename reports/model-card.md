# Policy trace detector model card

Status: real QLoRA smoke reached step 10 and persisted an adapter checkpoint. No final or validation-selected inference bundle exists. Pilot/main training and held-out model capability remain unmeasured; see the verified smoke in [the experiment report](experiments.md).

## Intended model and task

Base candidate: `Qwen/Qwen3-4B-Instruct-2507`, immutable revision `cdbee75f17c01a7cc42f958dc650907174af0554`. The task is to classify a supplied policy and trajectory as exactly `violation` or `no_violation`. JSON evidence includes policy, trajectory and optional domain; gold, annotations and source labels stay out of the prompt. Prompt version is `json-evidence-label-eos-v1`, fingerprint `e41df8eb1c10be580cab5040d82a7d01e286e2b63c34a0893194c7112e383806`.

Proposed training uses one L4, NF4/double quantization, native BF16, LoRA rank 16/alpha 32/dropout .05, learning rate `1e-4`, microbatch 1, accumulation 16 and one epoch. Packing/cache are disabled; prompt positions are masked and exact label plus EOS is supervised. The 2,048-token context is an initial candidate. Both labels must fit without truncation; excluded populations must be reported. Real hardware fit and quality remain unmeasured.

## Data and review

Source: acquired PolicyGuardBench revision `c7672703c1f27268300615afc0f78a845f5a342e`, under the publisher's declared Apache-2.0 license and explicit user authorization for private experiments. Upstream content provenance is not independently established and no redistribution is authorized. Actual recount, source/partition fingerprints, exclusions and pinned-tokenizer coverage are recorded in [the data audit](data-audit.md). Human review is not required or claimed.

Preparation requires approved private usage and automated parsing/label/duplicate/split checks plus actual pinned-tokenizer coverage. No human audit or complete variant mapping is required. This experiment preserves hygiene-filtered published test membership and holds out validation from published train. Policy/underlying-variant independence remains unresolved, so generalization claims are limited. Preparation readiness grants no upload or paid-launch approval.

Both `grouped` and `published` tracks retain distinct immutable identities throughout training, calibration and evaluation. This experiment uses published test membership after deduplication/quarantine and holds out approximately 15% of effective published training groups for validation. Exact test pairs are excluded from the training pool and calibration. Original exports, exclusions, achieved ratios and remaining group overlaps are documented. Published results cannot establish trajectory generalization or exact paper reproduction. Only the published-track step-10 smoke has run; no held-out comparison exists.

The independent private full-trace collection currently has 20 provisional constructed cases in five families, 0 human-reviewed cases and 0 locked cases. Binary projections are validated development artifacts; custom transfer inference and the approximately 200 reviewed-case evaluation remain pending.

## Scoring and evaluation

The scorer sums conditional log likelihood for each exact candidate label plus EOS using two actual teacher-forced forwards, then normalizes across those two candidates. Unequal label lengths affect summed likelihood; the resulting probability is not total probability over all model outputs. Validation-only logistic calibration and empirical threshold selection precede frozen test access. Baseline and adapter require separate frozen bundles with matching model/prompt/data/partition identities.

Detection quality, calibration, false-alarm rates and inference latency: **not measured**. Real L4 smoke: 10 optimizer steps, training loss 0.3618, peak CUDA reservation about 5.38 GiB, persisted checkpoint 10 and recorded offline tracking segment. No selected adapter, final export, fresh-container resume, or baseline/adapter comparison is verified. Smoke fit does not guarantee maximum-context/full-training fit. Billing snapshots are lagged workspace totals, not finalized per-run costs. [The experiment report](experiments.md) records exact measurements and identities.

## Use and limitations

This is a research experiment, unsuitable for automated enforcement, production safety verdicts or replacing human review until validated for the intended population. Action summaries omit full state/context; ambiguous or insufficient evidence can invalidate binary labels. Full-trace format shift is unmeasured. Structural escaping prevents chat delimiter role changes but does not establish resistance to adversarial trace instructions. Conservative trajectory merges, class imbalance, small slices and finite clustered samples affect coverage and uncertainty. A validation FPR target does not guarantee deployment FPR.

No evidence-generation model, API, public endpoint or persistent service is implemented. vLLM parity/capacity, hosting and deployment need later approved work. Artifacts remain private; tracking accepts only allowlisted aggregates/fingerprints and durable local metrics/checkpoints survive tracking failure. Offline experiment synchronization remains pending until there are actual records and explicit sync authority. No raw traces, gold, private case content or secrets belong in tracking or committed reports.
