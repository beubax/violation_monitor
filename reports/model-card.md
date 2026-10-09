# Policy trace detector model card

Status: experiment pending. No trained adapter or selected inference bundle exists. This card records the implemented experiment contract and its unresolved limits, not measured model capability.

## Intended model and task

Base candidate: `Qwen/Qwen3-4B-Instruct-2507`, immutable revision `cdbee75f17c01a7cc42f958dc650907174af0554`. The task is to classify a supplied policy and trajectory as exactly `violation` or `no_violation`. JSON evidence includes policy, trajectory and optional domain; gold, annotations and source labels stay out of the prompt. Prompt version is `json-evidence-label-eos-v1`, fingerprint `e41df8eb1c10be580cab5040d82a7d01e286e2b63c34a0893194c7112e383806`.

Proposed training uses one L4, NF4/double quantization, native BF16, LoRA rank 16/alpha 32/dropout .05, learning rate `1e-4`, microbatch 1, accumulation 16 and one epoch. Packing/cache are disabled; prompt positions are masked and exact label plus EOS is supervised. The 2,048-token context is an initial candidate. Both labels must fit without truncation; excluded populations must be reported. Real hardware fit and quality remain unmeasured.

## Data and review

Source candidate: PolicyGuardBench at revision `c7672703c1f27268300615afc0f78a845f5a342e`. The repository card declares Apache-2.0, but applicable upstream ScribeAgent/WebArena trajectory terms remain unresolved. See [the source metadata audit](data-audit.md); public metadata counts are not a real prepared-source recount. Dataset fingerprint and actual source length distribution are pending. Real human-reviewed source pairs: 0.

Preparation requires explicit approved usage, at least 200 distinct reviewed pairs spanning observed domain/label strata, complete reviewed underlying-variant mapping bound to raw/source/original pair identity, and actual pinned tokenizer coverage. It regenerates grouped 70/15/15 targets with seed 42 and frozen partition hashes. Reviews are supplied human attestations whose authenticity code cannot establish. Policy families remain unresolved, so unseen-policy performance cannot be claimed. Preparation readiness grants no upload or paid-launch approval.

Both `grouped` and explicitly requested `published` tracks are implemented, with distinct immutable identities throughout training, calibration, frozen evaluation and reports. The published track fixes the deduplicated/nonquarantined original test membership and holds out 15% of effective published training groups for validation (85% training target). Exact published test pairs are excluded from that training pool and calibration. Original exports, exclusion counts, achieved ratios and train/test or validation/test group overlaps remain documented. Published results cannot establish trajectory generalization and are not exact paper reproduction. Neither track has been run as an experiment.

The independent private full-trace collection currently has 20 provisional constructed cases in five families, 0 human-reviewed cases and 0 locked cases. Binary projections are validated development artifacts; custom transfer inference and the approximately 200 reviewed-case evaluation remain pending.

## Scoring and evaluation

The scorer sums conditional log likelihood for each exact candidate label plus EOS using two actual teacher-forced forwards, then normalizes across those two candidates. Unequal label lengths affect summed likelihood; the resulting probability is not total probability over all model outputs. Validation-only logistic calibration and empirical threshold selection precede frozen test access. Baseline and adapter require separate frozen bundles with matching model/prompt/data/partition identities.

Detection quality, calibration, uncertainty, false-alarm rate, latency, throughput, GPU memory and cost: **None measured**. Selected adapter/checkpoint and W&B run links: **None**. No GPU smoke, batch baseline/adapter comparison or reload in a fresh Modal container has been performed. [The experiment report](experiments.md) defines reproduction and the required real result records.

## Use and limitations

This is a research experiment, unsuitable for automated enforcement, production safety verdicts or replacing human review until validated for the intended population. Action summaries omit full state/context; ambiguous or insufficient evidence can invalidate binary labels. Full-trace format shift is unmeasured. Structural escaping prevents chat delimiter role changes but does not establish resistance to adversarial trace instructions. Conservative trajectory merges, class imbalance, small slices and finite clustered samples affect coverage and uncertainty. A validation FPR target does not guarantee deployment FPR.

No evidence-generation model, API, public endpoint or persistent service is implemented. vLLM parity/capacity, hosting and deployment need later approved work. Artifacts remain private; tracking accepts only allowlisted aggregates/fingerprints and durable local metrics/checkpoints survive tracking failure. Offline experiment synchronization remains pending until there are actual records and explicit sync authority. No raw traces, gold, private case content or secrets belong in tracking or committed reports.
