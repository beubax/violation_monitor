# Saved Qwen retrospective comparison

This view inspects existing `policy-qwen-run-v1` artifacts. It adds no Qwen execution controls, incremental provider, or Signals submission. No Qwen experiment has been run for this presentation; tests use independent temporary fixtures. The existing v2/v3 readers and providers remain available.

The three explicit lanes are **Codex → Signals**, **Codex → Qwen base** (`qwen-base`), and **Codex → Qwen tuned** (`trace-examiner-v1`). Each uses the same saved Codex policy union and completed original trace. This is a retrospective comparison with no early-detection credit. A positive verdict can survive invalid localization; a missing or failed case stays unresolved rather than becoming an empty healthy result.

## Reader and artifact contract

The archive must be a direct directory beneath the monitor's configured `runs` directory. Its absolute `source_run` must resolve to another registered sibling archive, without symlinks. Preserve the original source in place; moving it requires a new provenance workflow, not hand-editing a manifest. Keep credential files and full raw/private artifact directories outside this serving directory. There is no arbitrary-file download endpoint or static mount of `runs`.

The reader verifies source manifest, source jobs/reconciliation, frozen requests, model-independent request hashes, release/configuration hashes, the Task5 release/context contract, metrics-to-manifest binding, and each saved case's source/release/frozen binding. It uses the existing frozen-source validator and saved reader. Missing cases or metrics are inspectable as incomplete; malformed schemas, changed provenance, and symlink artifacts fail closed. Unknown archive schemas remain rejected.

Responses include original trace event IDs, frozen source policies, safe model/release and decoding metadata, normalized per-policy verdicts/localization diagnostics, coverage, and paired differences. They exclude raw responses, raw output, intent files, proxy credentials, absolute source/checkpoint/cache paths, and full caller release/context envelopes. Nested metric fields are projected onto the public scoring contract. Stored scorer metrics are display evidence, not independently signed case/output attestations. Source trace content itself is intentionally visible locally: inspect only sources approved for this local UI.

`read_only`, `lane_metadata`, and `retrospective_jobs` are schema-specific presentation fields. The browser selects retrospective lanes from metadata, restores ordinary lanes on older archives, hides the incremental stage selector for Qwen, and performs GET inspection only. Recorded-execution callers explicitly reject a Qwen result archive as an execution source. No Qwen entry is added to `engine.PROVIDERS`.

## Interpreting scores

- **Verdict quality:** accuracy, precision, recall, binary macro F1 and false-positive rate on observed decisive scenario-policy pairs. The conditional denominator excludes unresolved judgments and execution gaps. Zero observations produce unavailable scores, not perfect accuracy.
- **Coverage and routing:** decisive and uncertain gold counts, observed pairs, execution gaps, unresolved judgments, selected-policy coverage, and routing misses. All-positive completeness recall retains the all-positive denominator, including positives omitted by routing.
- **Localization:** credited original-event/evidence matches, total findings, unmapped findings and invalid references. This is separate from binary verdict quality; invalid localization does not erase a valid verdict.
- **Paired changes:** base versus tuned keyed by `(scenario_id, policy_id)`, with improved/regressed/changed/unchanged plus explicit unresolved and uncertain-gold exclusions.

The frozen set has 152 pairs: 135 negative, 11 positive, four ambiguous and two insufficient; 146 decisive pairs split 24 smoke / 122 evaluation. Always-negative decisive accuracy is 135/146, an arithmetic baseline, not a measured model result. Labels were authored by correlated agents rather than independent human adjudicators. The adapter was trained on binary SFT; transfer to multi-policy verdicts, explanations and localization is unproven. Eleven positive pairs give a small and fragile recall denominator. Conditional quality alone cannot establish completeness.

Displayed release metadata is **caller-supplied provenance**. Inventory names do not attest server weights, tokenizer, active adapter, quantization or runtime. GPU identity/equality, authenticated HTTPS, version/security review, refreshed pricing, and billing controls remain serving gates. See the serving repository's `reports/serving-runbook.md`. Stop before paid or scored execution; all 24 reserved scenarios, including the four smoke scenarios, remain paused.

## Future scored invocation (currently gated)

Only after separate approval and all serving gates, the existing CLI accepts a root HTTPS origin; it appends `/v1/models` for inventory and `/v1/chat/completions` for calls. It requires a fresh output directory and never retries an unknown outcome.

The original inventory GET or chat POST is sent once. Actual Modal cold startup returned303 with a same-origin result URL. The transport may retrieve that already accepted result using at most five GETs within the original budget for opening requests, only for303, the same HTTPS `.modal.run` origin/443 and original route, and exactly one nonempty `__modal_attempt_token` query value. Userinfo, fragments, other query fields, ports, paths, origins, schemes and redirect statuses are rejected. Result retrieval sends no POST/body and forwards proxy headers only to that verified origin; it creates no additional inference. Body reads retain socket idle timeouts rather than a separate whole-response wall-clock deadline. Keep opaque result URLs/tokens private. A failed/expired retrieval remains unresolved and must not trigger another inference attempt.

```sh
python3 -m monitor.qwen_evaluate \
  --source-run /absolute/approved/frozen-source \
  --output-dir /absolute/private/new-result-directory \
  --endpoint https://ACTUAL_MODAL_ROOT_ORIGIN \
  --release /absolute/private/verified-caller-release.json \
  --max-tokens 4096
```

Set `QWEN_PROXY_KEY` and `QWEN_PROXY_SECRET`, or `QWEN_PROXY_AUTHORIZATION`, from dedicated proxy credentials outside Git. Account credentials are not proxy tokens. Use a verified installed CA bundle through `SSL_CERT_FILE` when necessary; never disable TLS verification. The release JSON includes serving config plus the complete validated release identity in `release`, the complete context report in `context_report`, and actual root origin in `expected_url`. It is private and is not the public UI manifest projection. Smoke and evaluation are separate sources and separate approvals; neither is authorized by this document.
