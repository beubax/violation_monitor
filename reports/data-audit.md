# PolicyGuardBench metadata audit

## Actual acquisition and preparation — 2026-10-10

At the user's explicit request, acquired immutable revision `c7672703c1f27268300615afc0f78a845f5a342e` using unauthenticated public Hugging Face downloads. Private originals and the Apache-2.0 publisher card are retained under ignored `artifacts/raw/`, with SHA-256 and source counts in `acquisition.json`. This private experiment relies on the publisher's declared license and user authorization, not an independently established rights chain; no dataset redistribution is authorized or claimed.

Actual original counts: 47,997 train and 12,000 test rows. Automated preparation retained 47,293 canonical pairs, excluded 780 conflicting-label source rows and consolidated 11,924 duplicate source rows. Published-track execution partitions contain 30,877 train, 5,526 validation and 10,890 test pairs. The original published memberships remain separately exported; the hygiene-filtered test is not byte-identical to the source test.

All 47,293 canonical pairs fit both full label completions within 2,048 tokens using the actual pinned Qwen tokenizer, without truncation. Train/validation have no shared pairs or exact-summary groups. No exact pair crosses into test; 503 train/test and 89 validation/test exact-summary groups overlap. Report these limitations with any future score. No human audit was required or performed. `artifacts/prepared/pgb-published-v1/split_manifest.json` is training-ready and hashes all partitions and source identity.

The remaining metadata-only and unresolved-gate text below is historical context; actual counts and automated readiness above supersede it. The structured synthetic evaluation remains deferred until after training.

Inspected 2026-10-10. This is a public metadata/schema inspection, not a completed training-data audit. No bulk training-data download, remote upload, model inference, or paid job was performed. Constructed test fixtures are parser checks only.

## Verified source and schema

- Repository: [Rakancorle1/PolicyGuardBench](https://huggingface.co/datasets/Rakancorle1/PolicyGuardBench).
- Immutable revision from the [repository API](https://huggingface.co/api/datasets/Rakancorle1/PolicyGuardBench): `c7672703c1f27268300615afc0f78a845f5a342e`.
- Published files: `.gitattributes`, `README.md`, `train.json`, `test.json`.
- [Viewer metadata](https://datasets-server.huggingface.co/info?dataset=Rakancorle1%2FPolicyGuardBench) references those files at this same revision and reports `instruction`, `input`, `output`, all strings.
- Published train: 47,997 examples, 36,362,247 file bytes; published test: 12,000 examples, 9,074,551 file bytes. Total: **59,997 metadata-reported examples**, not an independently recounted pinned download. Exact label/domain counts are pending.
- [One public train viewer row](https://datasets-server.huggingface.co/rows?dataset=Rakancorle1%2FPolicyGuardBench&config=default&split=train&offset=0&length=1), index `train:0`, exposed the delimiters `Policy: `, two newlines, `Trajectory Actions:` and newline, then two newlines and `Domain: `, with optional following `Subdomain: `. Its label was `violation`. No copied source example is committed. The viewer endpoint is not revision-selectable, so the observed grammar must be checked against the eventually approved pinned files.

The parser recognizes that exact grammar, rejects ambiguous repeated section separators, and preserves policy and action text apart from CRLF/CR normalization. It does not invent tool arguments, hidden state, or events. Unknown grammar goes to quarantine. A normalized record contains the SPEC fields plus `subdomain`, `source_row_ids`, and `published_splits` so deduplication does not erase provenance. `policy_family_id` remains null because family membership has not been established.

## Terms: unresolved gate

The [pinned dataset card](https://huggingface.co/datasets/Rakancorle1/PolicyGuardBench/raw/c7672703c1f27268300615afc0f78a845f5a342e/README.md) contains only `license: apache-2.0`. It has no data provenance, upstream licensing explanation, usage restrictions, or redistribution instructions. The [primary paper](https://arxiv.org/html/2510.03485v1) identifies ScribeAgent runs in WebArena as the trajectory source and describes standardization and synthesized policy/trajectory variants. A repository license tag alone does not resolve the applicability of upstream trajectory/content terms.

Consequently the committed configuration has `usage_approval.approved: false`. The preparation CLI checks approval and a nonempty basis before reading any data or creating output. No automated acquisition is implemented. A human must establish applicable terms for local training and any later storage/upload destination, document the approval basis, and retain the pinned original files. Local approval is not permission to publish restricted content or launch paid work.

## Grouping, deduplication, and split limitations

`example_id` hashes policy, complete normalized action-summary text, domain, and subdomain; labels are excluded so conflicting labels for the same pair are identified and all copies excluded. Exact duplicates collapse while retaining all source pointers and published memberships. The original local input file remains immutable and its SHA-256 enters the manifest.

`trajectory_group_id` hashes the complete normalized action-summary text, independently of policy and domain. That prevents the same summary appearing in multiple project partitions; it can conservatively merge unrelated runs with identical summaries. It cannot identify transformed summaries, augmented variants, or prefixes as the same underlying trajectory when the released row schema exposes no underlying ID. Known policy families also cannot be inferred reliably from text equality alone. **Underlying-run independence remains unproven.** A reviewed provenance/variant mapping is required before treating this as a generalization evaluation; no fuzzy matching or fabricated family ID is used.

The deterministic splitter sorts group IDs before seed-42 shuffling, reserves both classes in each partition, then fills validation/test toward 15% of groups each and assigns the rest to training. Input order does not affect membership. Group and row ratios may differ when trajectories have unequal pair counts. Insufficient independent class-bearing groups fail closed with `unsuitable_split_class_coverage`. Validation checks exact group/example intersections, duplicate example IDs, and partition names.

Published train/test memberships remain separate under `published/`, including nonconflicting duplicates. They are not represented as trajectory-disjoint. Malformed/conflicting examples are excluded and recorded, so prepared published counts can differ from published raw counts. No source-work score comparison has been performed.

## Pending actual audit

- Establish applicable upstream terms before bulk acquisition.
- Recount pinned source rows, exact labels, domains, duplicate/conflicting labels and published overlap.
- Inspect approximately 200 stratified real pairs across domains and labels; review observability, missing context, action-summary limitations and templates. **Reviewed pairs: 0.** The one schema-viewer row is not this audit.
- Measure real serialized input/completion lengths with the actual pinned Qwen tokenizer. **Token distributions/context coverage: unavailable.** No character-count substitute or guessed lengths.
- Establish underlying trajectory/variant provenance and policy-family feasibility before unseen-run or held-out-family claims.

Scope revision (2026-10-10): human audits and complete variant mappings are not required for the QLoRA SFT experiment. The historical review recommendations above are not execution gates. Preparation uses the published test and a validation holdout from the published training pool; actual tokenizer coverage and automated format/label/duplicate/split checks remain required. Optional legacy evidence remains validated if supplied. Underlying-variant independence is an acknowledged limitation, not a blocker or a fabricated guarantee. Real source token coverage remains unmeasured.
