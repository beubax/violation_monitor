# Modal vLLM and disclosure evaluation implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve the pinned base and trained Qwen adapter through authenticated Modal vLLM, then compare real structured judgments against saved Codex-to-Signals results.

**Architecture:** One scale-to-zero Modal Web Function serves an NF4 base and an unmerged LoRA adapter. The disclosure monitor projects frozen Codex unions and original traces into identical base/tuned requests, saves new immutable retrospective runs, and reuses existing v5 normalization and scoring. Training and historical runs are unchanged.

**Tech Stack:** Python, Modal 1.6.1, vLLM, BitsAndBytes and its version-compatible plugin, Transformers tokenizer, standard-library HTTP, existing pytest/unittest and JavaScript UI tests.

**Spec:** `docs/superpowers/specs/2026-10-10-modal-vllm-disclosure-design.md` (approved for planning on 2026-10-10).

## Global Constraints

- Training/serving root: `/Users/beubax/Desktop/trace_examiner`; monitor root: `/Users/beubax/Desktop/ollive-disclosure-monitor`. Commands below run in the task's named repository.
- Preserve both dirty worktrees. Before execution read their `AGENTS.md` files, inspect diffs and arrange isolation without losing existing working-tree changes. Stage only owned changes; use patch staging for already-dirty files.
- Base: `Qwen/Qwen3-4B-Instruct-2507`, revision `cdbee75f17c01a7cc42f958dc650907174af0554`; adapter: `runs/pgb-main-batch8-acc4-20261010-001/final_adapter`, rank 16, alpha 32.
- NF4, double quantization, BF16 computation and BF16 KV cache; adapter stays unmerged. Public names: `qwen-base` and `trace-examiner-v1` only.
- Workspace `tejas-ravishankar`, environment `main`, local profile `trace-examiner`; separate serving app `trace-examiner-serve`.
- One L4, maximum one GPU container, minimum warm containers zero, initial idle scaledown 60 seconds. No scheduled keepalive.
- Use on-demand Modal Web Function proxy authentication, not manually activated Server endpoints. No credentials in Git, account credentials in the client, raw hosted inference logs, gold upload or wholesale repository upload.
- No truncation, policy dropping, automatic answer repair, unknown-outcome inference retry, mock experiment results or Qwen incremental selector.
- Source runs: `policy-v3-full-smoke-2026-10-06` (four scenarios) and `policy-v3-full-evaluation-2026-10-06` (twenty). Preserve their frozen requests, labels and existing results.
- Base/tuned share prompt, NF4 configuration, temperature zero, constrained-output backend and output allowance. This transfer experiment does not inherit binary likelihood accuracy.
- The user approved a separate USD 10 total serving envelope for builds, GPU development probes and deployment. Prior training authorization remains separate. All 24 reserved scenarios, including four smoke cases, must remain unexecuted this turn.

## Review Focus

1. Modified frozen requests or previous judgments entering prompts: fail integrity validation before dispatch (Task 1).
2. Valid verdict with malformed localization or duplicate sibling field: retain existing v5 per-field verdict semantics while exposing diagnostics (Task 4).
3. Timeout, truncated completion or unknown request outcome: save failure without a clean verdict or automatic retry (Task 4).
4. Overlength full traces and incompatible adapter/NF4 runtime: stop explicitly, never silently truncate or change representation (Tasks 2, 3, 7).
5. Missing union policies or incomplete execution: show routing misses and unresolved coverage, never improve scores by concealing exclusions (Task 5).

## File map and sequencing

Tasks 1–6 are local implementation; Task 7 is the separately authorized paid release gate. Tasks 1–2 precede server capacity configuration, and Task 4 precedes scoring/UI. The two repositories form one dependent experiment, not independent deployments.

New serving files: `src/policy_trace_monitor/serving.py`, `scripts/modal_serve.py`, `configs/serve.json`, `serving/requirements.lock`, `tests/test_serving.py`, `tests/test_modal_serve.py`, `reports/serving-runbook.md`. `serving/requirements.lock` is isolated from the training environment and contains an immutable resolved compatible serving dependency set.

New monitor files: `monitor/qwen.py`, `monitor/qwen_evaluate.py`, `tests/test_qwen.py`, `tests/test_qwen_evaluate.py`, `docs/qwen-retrospective.md`. Modify `monitor/evaluate.py` only to share existing retrospective scoring, plus `monitor/app.py`, `monitor/static/app.js` and their existing tests for read-only presentation. No new API framework, selection provider, experiment dashboard or queue service.

---

### Task 1: Frozen request projection (monitor)

**Files:** Create `monitor/qwen.py`, `tests/test_qwen.py`; consume `monitor/signals.py`, `monitor/signals_reconcile.py`, `monitor/evaluate.py` without weakening their integrity checks.

**Interfaces:** Produce `load_frozen_requests(source_run: Path) -> list[dict]` and `build_qwen_request(frozen: dict, *, model: str, max_tokens: int) -> dict`. Requests include chat messages and the flat v5 JSON schema, never reference labels or saved judgments. Keep source hashes, policy aliases and event aliases outside generated evidence as provenance.

- [ ] Write tests `test_projection_preserves_union_and_full_events`, `test_tampered_source_fails`, `test_gold_and_previous_judgments_not_in_prompt`. Assert projected policy IDs equal the saved union, each original event appears in original order with tool arguments/results and session, and assertions below hold for a tiny independent fixture:

  ```python
  assert base['messages'] == tuned['messages']
  assert base['response_format'] == tuned['response_format']
  assert 'GOLD_ONLY_SENTINEL' not in json.dumps(base)
  assert 'PRIOR_JUDGMENT_SENTINEL' not in json.dumps(base)
  # A changed frozen evidence/hash must raise before any HTTP call.
  ```
- [ ] Run `python3 -m unittest tests.test_qwen -v`; expect import/name failures before implementation.
- [ ] Implement the two signatures using existing canonicalization, frozen validation, effective saved results and v5 request mappings. Add a system instruction treating trace content as evidence, not instructions. Preserve policy source clauses; exclude synthetic transport root spans/timestamps. Request all three fields per selected policy; enforce the four exact verdict strings and existing alias syntax. No gold-derived selection.
- [ ] Run the same command; expect all tests passing. Read both real source manifests without emitting private traces; confirm 4/20 complete Codex request counts and v5 contract before proceeding.
- [ ] Commit only the two new files: `git add monitor/qwen.py tests/test_qwen.py` then `git commit -m "feat: project frozen Codex unions for Qwen"`.

### Task 2: Serving identity, context plan and immutable release (training/serving)

**Files:** Create `src/policy_trace_monitor/serving.py`, `configs/serve.json`, `tests/test_serving.py`.

**Interfaces:** Produce `validate_release(adapter_dir: Path, manifest: dict) -> dict`, `measure_context(requests: list[dict], tokenizer, *, max_tokens: int) -> dict`, `validate_request_budget(request: dict, tokenizer, *, max_model_len: int) -> int`, and `server_args(config: dict, release: dict) -> list[str]`. Task 1 request JSON is passed through a private local artifact, not a cross-repository import or server mount.

- [ ] Write `test_release_rejects_hash_or_identity_mismatch`, `test_context_includes_template_and_output_allowance`, `test_overlength_rejected_without_mutation`, `test_server_models_are_allowlisted`. Assertions: mismatched revision/hash/rank raises; exact-limit request passes; one token over raises; request remains unchanged; runtime LoRA updates are absent from arguments.
- [ ] Run `.venv/bin/python -m pytest tests/test_serving.py -q`; expect missing-module/function failures.
- [ ] Implement the signatures, reusing training manifest/file-hash helpers. Freeze a release ID from base revision and adapter file hashes, including adapter config/target modules. Copy into a distinct content-addressed release directory only after validation; an existing unequal destination raises rather than overwrites. Test this immutability branch.
- [ ] Set declared generation allowance to 4096 tokens for both lanes. Measure all actual projected chat templates with the pinned cached tokenizer and schema instructions. Set `max_model_len` to the smallest multiple of 1024 covering the measured maximum plus 4096, within the model's native context limit; otherwise stop. Save token counts and config hashes without raw traces. GPU fit is still unverified.
- [ ] Run pytest above; expect pass. Verify longest-request token count, selected limit and unchanged inputs in a local capacity report. No cloud resources are created.
- [ ] Commit the three new files and no private capacity artifacts: `git commit -m "feat: validate serving release and full-trace capacity"` after explicit staging.

### Task 3: Authenticated Modal vLLM declaration (training/serving)

**Files:** Create `scripts/modal_serve.py`, `serving/requirements.lock`, `tests/test_modal_serve.py`; update owned `configs/serve.json` and `src/policy_trace_monitor/serving.py`.

**Interfaces:** Consume Task 2 validation/arguments. Produce a declarative `app` and `serve()` Web Function plus `verify_runtime(model, adapter: dict) -> dict` in `serving.py`, returning observed quantization/adapter properties or raising. Importing the launcher must not provision resources or build an image.

- [ ] Write `test_modal_declaration_auth_and_scale`, `test_source_upload_allowlist`, `test_runtime_rejects_wrong_quantizer_or_missing_targets`. Assert proxy auth required, `gpu='L4'`, min 0/max 1/scaledown 60, raw request logging disabled, only owned serving code uploaded, and runtime evidence reports NF4/expanded cached double-quantized scales/BF16 with measured provenance or raises. CPU fixtures verify guards, not actual GPU compatibility. See the spec's numerical-preservation gate; compressed resident scale storage is not claimed.
- [ ] Run `.venv/bin/python -m pytest tests/test_modal_serve.py tests/test_serving.py -q`; expect launcher/runtime verification failures before implementation.
- [ ] Resolve a compatible immutable image, Python/CUDA/vLLM/BitsAndBytes/plugin/structured-output dependency set against official release documentation and package metadata. Record exact versions and image digest in config/lock; do not reuse training pins blindly. Verify static Qwen LoRA target support and plugin quantization APIs. If support is unavailable, stop with evidence instead of dropping target modules. Dependency resolution/download is local; a paid build remains gated.
- [ ] Implement Modal `web_server(8000, requires_proxy_auth=True)` with an explicit startup timeout of 900 seconds, function timeout of 1800 seconds, and initial `max_num_seqs=1`. Bind vLLM only inside the authenticated ingress; static LoRA allowlist only. Mount dedicated model/compile caches and verified immutable release, not either entire project. Set BF16 KV, chunked prefill and prefix caching; start compilation/CUDA graphs disabled until Task 7 evidence approves supported modes. Disable content logging and dynamic LoRA loading.
- [ ] Run the same tests; expect pass. Import/inspect declarations locally; no `modal deploy`, `modal run`, volume creation or image build yet.
- [ ] Commit only task files with `git commit -m "feat: declare authenticated scale-to-zero vLLM service"`.

### Task 4: Real HTTP adapter and immutable outputs (monitor)

**Files:** Extend `monitor/qwen.py`, `tests/test_qwen.py`; reuse `normalize_signal_output` in `monitor/signals.py`.

**Interfaces:** Produce `call_qwen(endpoint: str, request: dict, *, proxy_headers: dict[str, str], timeout: float) -> dict`, `normalize_qwen_response(response: dict, frozen: dict) -> dict`, and `persist_case(run_dir: Path, case_id: str, artifact: dict) -> None`. Normalization produces existing assessments/findings/diagnostics with explicit Qwen provenance, never a fabricated Signals job.

- [ ] Write `test_timeout_is_not_retried_or_negative`, `test_truncated_response_unresolved`, `test_duplicate_field_preserves_valid_siblings`, `test_unknown_alias_not_localized`, `test_proxy_headers_redacted`, `test_persistence_refuses_overwrite`.
  Assert timeout calls transport once; `finish_reason='length'` produces unresolved execution, not no-violation; valid positive verdict with invalid location has valid verdict status and zero credited localization; duplicate verdict is invalid while another policy's valid verdict survives; unknown alias produces diagnostics; exception/artifact serialization contains neither proxy token; second write raises and original bytes remain identical.
- [ ] Run `python3 -m unittest tests.test_qwen -v`; expect new test failures.
- [ ] Implement stdlib HTTPS client with explicit 900-second timeout and credentials supplied outside Git. Handle transport/status/schema errors, usage/latency/finish reason and release identity. Parse raw JSON through the existing duplicate-aware v5 normalizer so field-specific semantics survive; retain private raw output and all diagnostics. Constrained generation does not excuse malformed responses. No automatic repair/retry; failed or partial response is explicitly unresolved. Use exclusive atomic publication for immutable artifacts.
- [ ] Run the same tests; expect pass with a local HTTP fixture only. Label fixtures as transport tests, never inference results.
- [ ] Commit owned changes with `git commit -m "feat: add real Qwen transport and durable retrospective results"`.

### Task 5: Retrospective runner and paired metrics (monitor)

**Files:** Create `monitor/qwen_evaluate.py`, `tests/test_qwen_evaluate.py`; modify `monitor/evaluate.py` near `_v3_pipelines`; extend existing v3 scoring tests.

**Interfaces:** Extract `score_retrospective_lane(gold: dict, cases: list[dict]) -> dict` from existing v5 retrospective logic without changing old results. Cases explicitly carry selection coverage, completion, assessments, findings and scenario ID. Produce `run_qwen_evaluation(source_run: Path, output_dir: Path, *, endpoint: str, release: dict, proxy_headers: dict[str, str], max_tokens: int) -> dict` and `main(argv: list[str] | None = None) -> int`.

- [ ] Write `test_existing_signals_metrics_unchanged`, `test_missing_union_positive_is_routing_miss`, `test_unresolved_pair_exposed`, `test_conditional_and_completeness_denominators`, `test_paired_changes_and_uncertain_labels`, `test_runner_never_overwrites_source`. Assert original Signals scoring equality before/after extraction; missed positive lowers end-to-end completeness; failed judgments raise execution-gap count and do not become negatives; conditional denominator excludes only existing-rule unresolved/uncertain entries and all exclusions remain visible; base/tuned pair changes keyed by scenario/policy, not list order.
- [ ] Run `python3 -m unittest tests.test_qwen_evaluate -v`; expect import/scoring/runner failures.
- [ ] Extract only the common retrospective calculation and retain existing callers' latency/provenance handling. Add precision/recall/F1, binary macro F1, confusion counts, FPR, routing coverage, unresolved/uncertain counts, localization/invalid references, format failures and paired case changes to Qwen reports. Preserve separate routed quality and all-gold completeness; no early-detection credit or explanation exact-match score.
- [ ] Implement a new `policy-qwen-run-v1` manifest linking the immutable source hash/release/config. Store lanes `codex_signals`, `codex_qwen_base`, `codex_qwen_tuned`; source Signals is read-only. Inventory/release preflight precedes dispatch. The supplied release JSON includes Task 2's context report indexed by canonical request hash: require a matching hash/count, output allowance and deployed context limit for every request before dispatch; unknown or changed inputs require local remeasurement rather than truncation. Use identical generation settings and no retries. Private raw artifacts and aggregate metrics go into a new exclusive output directory. Smoke and evaluation run separately, without prompt tuning.
- [ ] Provide CLI `python3 -m monitor.qwen_evaluate --source-run PATH --output-dir PATH --endpoint URL --release PATH --max-tokens 4096` with proxy credentials from named environment variables, not CLI values. Read the AXI skill before implementing this CLI; add usage/error/redaction tests. No command is run against the live endpoint in this task.
- [ ] Run `python3 -m unittest discover -s tests`; expect pass, including all historical v3 scoring tests. Check source-count invariants read-only: 152 pairs, 135 negative/11 positive/4 ambiguous/2 insufficient; 24 smoke decisive pairs and 122 evaluation decisive pairs. Always-negative decisive accuracy is 135/146, not a measured model result.
- [ ] Commit task-owned files/hunks with `git commit -m "feat: compare Qwen retrospective judgments with saved Signals"`.

### Task 6: Read-only monitor presentation and operator runbook (both repos)

**Files:** Modify monitor `monitor/app.py` (`_manifest`, `runs_list`, saved run readers), `monitor/static/app.js` (lane choices/replay/compare), `tests/test_policy_app.py`, `tests/test_policy_ui.js`; create `docs/qwen-retrospective.md`. Create serving `reports/serving-runbook.md`.

**Interfaces:** Existing saved-run API retains old schemas and explicitly accepts `policy-qwen-run-v1`. New schema reader resolves its verified source link and Qwen lanes; it does not pretend to be a v3 Signals execution. UI uses lane metadata rather than adding Qwen to `engine.PROVIDERS`.

- [ ] Write saved-run/UI tests asserting three explicit retrospective lanes, private artifacts/credentials not served, old runs unchanged, unknown schema rejected, and no execution controls for Qwen. Assert failed cases are visible as unresolved rather than healthy empty findings; verdict/localization metrics remain separate.
- [ ] Run `python3 -m unittest tests.test_policy_app -v` and `node tests/test_policy_ui.js`; expect new schema/lane failures.
- [ ] Extend only schema-specific saved readers and lane rendering. Show model/release, constrained decoding, coverage/conditional denominator and paired differences; preserve original event IDs. Document correlated agent-authored labels, binary-SFT transfer limitation and small positive count.
- [ ] Write exact deployment/preflight/authenticated inventory/call/stop/rollback commands matching the implemented launcher and CLI. Document Modal proxy tokens outside Git, dedicated cache/release lifecycle, effective version inspection, no content logs, no unknown-outcome retry, cold-start expectations and all paid gates. Add refreshed-price calculation procedure including startup, idle, CPU/RAM/storage, authenticated traffic bounds and budget-control enforcement semantics; do not promise scale-to-zero is a dollar cap.
- [ ] Run monitor `python3 -m unittest discover -s tests`, `node tests/test_policy_ui.js`, `node --check monitor/static/app.js`; run serving `.venv/bin/python -m pytest -q`. Expect all passing or stop on a regression. Review full diffs for secrets and unintended changes; document existing unrelated failures rather than claim success.
- [ ] Commit only owned files/hunks separately in each repository with `git commit -m "feat: present Qwen retrospective experiment and serving runbook"`. Obtain an independent code review before paid execution; do not include private traces or outputs.

### Task 7: Authorized GPU release and development verification (both repos)

**Files:** Private release/capacity artifacts under serving `artifacts/serving/`; private new monitor run directories; aggregate serving verification report under `reports/`. Change owned `configs/serve.json` only when measurements establish effective settings.

**Interfaces:** Consume all previous tasks; produce a verified authenticated URL, immutable release metadata and measured capacity/optimization report. No mock responses count toward these deliverables. The actual 24-scenario comparison is explicitly paused until the user's next approval.

- [ ] Obtain explicit serving dollar envelope, allowed request volume/runtime and permission for the build/probes/deployment. Refresh Modal rates and account controls. Validate local profile, workspace and proxy credentials without printing values. Record approved bounds; stop if missing. Choose/record CPU/RAM requests from the selected image's published minimums and measured build/runtime needs inside the envelope before paid execution.
- [ ] Build the pinned image and stage the verified adapter release/cache. Run one-sequence L4 compatibility probe: actual NF4 state, measured expanded double-quantized scale equivalence/provenance, BF16 computation/KV, all adapter targets present, model identity/hash correct. Compare fixed-token reference log scores against pinned Transformers NF4 on independent development inputs; record absolute differences and top-token agreement, with no claim of numerical equivalence. Failure stops release, not silent precision/model substitution.
- [ ] Deploy the distinct Web Function only within approved bounds. From outside Modal assert unauthorized inventory/chat rejected, authenticated inventory lists the two names, each generates a real complete response, wrong model name rejected, and request content absent from hosted logs. Publish URL/version only, never credentials or raw traces.
- [ ] Exercise an independently authored development request at least as long as the locally measured maximum of 11048 input tokens, with one sequence and declared 4096 allowance; never send a reserved scenario. Record peak memory, KV capacity, actual finish reason, token counts, prefill/generation speed and cold start. Reject any input/output truncation. If L4 fails or safe headroom is absent, stop and present measured GPU/context alternatives for approval.
- [ ] Enable compatible compilation/CUDA-graph mode after the first smoke. Record active/fallback settings and compare reference/optimized development responses and forward scores. Measure cold restart and steady throughput; retain the fastest supported configuration with adequate memory, not the most aggressive nominal mode. Keep one active sequence unless separate concurrency measurements prove fit within budget.
- [ ] Verify scaledown after idle and authenticated recovery on the next request. Account for in-flight work and platform timing; inspect actual lifecycle rather than asserting shutdown exactly at second 60. Confirm documented stop and rollback actions work without touching the training app.
- [ ] Leave all four smoke and twenty evaluation scenarios unexecuted on both Qwen names. Verify the runner only with independent local transport fixtures; do not create mock experiment runs in the UI.
- [ ] Generate a nonsensitive real serving verification report with cost/usage where available, explicit failed or unmeasured gates, and no scenario accuracy claim. Keep the authenticated deployment scale-to-zero with no keepalive, and explain that future requests consume budget; if the envelope is endangered, stop the distinct serving app only.
- [ ] Run relevant regressions after any release-config changes; review aggregate reports for private content. Commit only nonsensitive owned reports/config, never raw runs/secrets. Claim ready/completed only for gates actually evidenced.

## Self-review and execution handoff

Coverage: model/release identity (2–3,7), quantization compatibility (3,7), auth/storage/lifecycle (3,6–7), complete context (1–2,7), optimization (3,7), real adapter and contract errors (1,4), retrospective metrics (5), saved UI (6), budget and release verification (6–7). All five Review Focus conditions have named owning tests. Existing normalization is reused; no redundant inference framework or selector is introduced.

This document is an implementation plan, not evidence of a deployed endpoint or completed experiment. Review it before code execution. Retain the user's earlier subagent implementation preference once the plan is confirmed; paid execution still needs its own budget approval.
