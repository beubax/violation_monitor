# Modal vLLM serving and disclosure monitor integration

Date: 2026-10-10
Status: Implementation and a separate USD 10 serving budget approved on 2026-10-10. Pause before running any of the 24 reserved scenarios on either model, including the four smoke scenarios.

Deploy the trained Trace Examiner model behind an authenticated internet endpoint, then evaluate its structured retrospective judgments in the existing disclosure monitor. Serve the unchanged base model through the same engine so that the comparison isolates the adapter rather than different inference configurations.

This extends the later-serving scope in SPEC.md Section 8. For this experiment, NF4 replaces its earlier proposed BF16 starting point. Structured generation is a separate transfer experiment; it does not replace or inherit the accuracy of the existing two-label likelihood evaluation. The training pipeline, checkpoints, binary scorer and saved results remain unchanged.

## Model identity and quantization

Use `Qwen/Qwen3-4B-Instruct-2507` at revision `cdbee75f17c01a7cc42f958dc650907174af0554` and the final adapter from `pgb-main-batch8-acc4-20261010-001`. Verify the adapter files against the completed training manifest before loading. The adapter has rank 16, alpha 32 and supported linear-layer targets.

Load the base with BitsAndBytes NF4, double quantization and BF16 computation. Keep the adapter separate rather than merge and requantize it. The saved training artifact contains adapter weights, not a complete quantized base. Use the same immutable base and quantization for both served model names:

- `qwen-base`: no adapter.
- `trace-examiner-v1`: the verified trained adapter.

Pin the serving image, vLLM, BitsAndBytes and any required quantization plugin independently of the training environment. Resolve an immutable, compatible version set during implementation and record it in configuration and runtime metadata. Current vLLM documentation routes BitsAndBytes support through `vllm-bnb-plugin`; support must be checked against the selected release rather than assumed from the latest docs.

Verify actual NF4 quantization state, double-quantized scale provenance, adapter loading and target-module compatibility on the GPU. Supported vLLM loaders expand the double-quantized statistics into cached float32 scales; this is permitted only with measured equality to BitsAndBytes decoding of the original nested scales and unchanged NF4 packed weights. Report the resident representation as expanded cached double-quantized scales, not compressed resident statistics. A plain `bitsandbytes` flag or a config boolean is insufficient proof. Fused module layouts, kernels and numerical settings can differ from Transformers even with matching quantization settings. Compare representative forward scores with the Transformers reference and report differences. Do not silently drop adapter modules, change precision or substitute another checkpoint to make serving start.

## Deployment and endpoint

Keep deployment code and serving configuration in `/Users/beubax/Desktop/trace_examiner`. Deploy a distinct Modal app in workspace `tejas-ravishankar`, environment `main`; do not reuse or stop the training/evaluation app as a serving lifecycle shortcut.

Start with one L4 and a maximum of one GPU container. Use a deployed Modal Web Function wrapping the vLLM HTTP server, with zero minimum warm containers and an initial 60-second idle scaledown window. The endpoint URL persists when the GPU scales down; the next request may wait for model initialization. Use Modal's on-demand Web Function behavior, not an endpoint type that requires the client to start an inactive server manually.

Expose the OpenAI-compatible chat-completions interface and model inventory over HTTPS. Require Modal proxy authentication at the ingress. Store client proxy credentials outside Git and never embed deployment-account credentials in the monitor. Disable runtime LoRA loading and arbitrary model/path selection. Only the two pinned model identities are available.

Cache public model weights and compilation artifacts in dedicated Modal storage. Copy the verified adapter into an immutable serving release before mounting it into the server, so checkpoint writers cannot mutate an active release. Do not upload either project wholesale, mount evaluation gold in the server, or expose private artifacts through HTTP.

The runbook must document deployment, authenticated calls, readiness, version inspection, stopping, and rollback to a verified prior release. Readiness requires the real model and adapter to load and a real inference probe to succeed; a listening socket alone is not readiness. Disable raw request and response logging on the server. Aggregate request counts, token counts, timing, errors and GPU metrics are allowed.

## Context and capacity

Measure the actual Signals-equivalent prompts with the pinned tokenizer, including all selected policies, source clauses, event aliases, full trace evidence, schema instructions and output allowance. The earlier one-policy length check reached 10,551 tokens; it is not the length bound for this multi-policy experiment.

Select and record a serving context limit that accommodates every eligible frozen request plus its declared generation allowance. Keep input limits and output limits explicit. Reject overlength inputs before dispatch; never truncate, summarize, drop tool results, or rewrite scenarios to force fit. If an L4 cannot handle the longest complete request with safe memory headroom, stop and present measured alternatives before changing GPU or representation.

Run the first capacity check with one active sequence. Measure model memory, KV-cache capacity, peak memory, prefill time, generation speed and cold-start latency on representative inputs, including the longest request. Increase request concurrency only after measured fit. Training fit does not prove serving capacity.

## Serving optimizations

Use vLLM's standard paged-attention and continuous-batching machinery. Enable supported chunked prefill and automatic prefix caching. Prefix-cache benefits depend on identical prefixes within the same model/adapter identity; do not assume that base and adapter requests can share their KV states.

Enable supported compilation and CUDA-graph modes after the NF4/LoRA smoke succeeds, and persist compilation caches for repeat cold starts. Record effective settings and any compatibility fallback; do not claim a requested optimization is active unless runtime evidence establishes it. Compare optimized and reference behavior and measure startup cost as well as steady-state throughput. Do not blindly choose the most aggressive optimization level.

Initially retain BF16 KV caches. FP8 KV-cache quantization, alternative weight quantizers, speculative decoding and additional GPUs require separate measured experiments rather than simultaneous changes to the first comparison. NF4 reduces weight memory but does not guarantee greater tokens per second.

## Disclosure monitor adapter

Implement the HTTP adapter in `/Users/beubax/Desktop/ollive-disclosure-monitor`. Preserve its dirty working tree and all prior runs. Add a retrospective lane consuming frozen Codex selections, not a new incremental policy-selection provider. Do not add Qwen to the existing Jev/Codex selector loop merely to reuse its provider enumeration.

Reuse the saved Codex-selected policy union from each scenario in these live runs:

- `runs/policy-v3-full-smoke-2026-10-06`: four scenarios.
- `runs/policy-v3-full-evaluation-2026-10-06`: twenty scenarios.

All 24 saved Codex-to-Signals jobs use `policy-signals-request-v5` and record complete union coverage. Validate frozen evidence, policy hashes, event mappings and source identities before reusing them. Do not rerun Codex or Signals, reconstruct the union from gold, or include either model's judgments or explanations in Qwen input.

Project the saved request into chat messages containing the same retrospective assessment instructions, selected policies with source clauses, full normalized original events and coverage, and the same event aliases and policy field mapping. Preserve role, tool arguments/results, ordering and session information as untrusted evidence. Laminar transport-only timestamps and synthetic root spans must not become compliance evidence. Model-specific transport serialization differs from Signals' hidden internals; report task/evidence equivalence rather than byte-identical internal inference.

Request one JSON object using the existing flat per-policy schema:

- `pN_verdict`: `violation_supported`, `no_violation_supported`, `insufficient_evidence`, or `ambiguous`.
- `pN_locations`: existing offending-event and supporting-evidence alias syntax; empty for non-violation verdicts.
- `pN_reason`: a grounded explanation.

Use the same schema-constrained generation mode, temperature zero, output allowance and prompt for base and tuned Qwen. Pin and record the structured-output backend. Save whether decoding was constrained; schema validity under constrained decoding is not evidence that binary SFT taught the schema. Reject truncated completions, duplicate JSON keys, unknown aliases/policies and missing or invalid fields using the existing contract. Do not automatically repair answers with another model or treat failed inference as a clean verdict.

Use the existing v5 normalization and scoring semantics for judgments and localization. Retain immutable request/response artifacts, request hashes, model/release identity, usage, latency, finish reason and errors under new run directories. Never overwrite historical Signals artifacts or inject Qwen results under the Signals model identity. The monitor's existing read-only replay and comparison views should identify the added retrospective Qwen lanes explicitly, without adding execution controls.

## Evaluation and interpretation

Compare saved Codex-to-Signals results, Codex-to-base-Qwen and Codex-to-tuned-Qwen. Smoke and evaluation remain separately reported. Codex routing is shared: a policy missing from its union cannot be recovered by any downstream assessor. Report downstream quality on routed policies and end-to-end completeness with explicit denominators and routing coverage.

The source contains 152 final scenario-policy judgments: 135 negative, 11 positive, four ambiguous and two insufficient-evidence. The four smoke scenarios contain 24 decisive pairs, including two positives; the twenty evaluation scenarios contain 122 decisive pairs, including nine positives, and six uncertain pairs. An always-negative classifier reaches 135/146 = 92.47% on all decisive pairs, so accuracy alone is insufficient.

Report detection precision, recall, F1, macro F1 where applicable, confusion counts, false-positive rate, localization credit and invalid-reference counts, uncertainty behavior, format failures and execution coverage. Preserve the existing scorer's conditional-denominator rules and also expose missing/unresolved judgments so exclusions cannot conceal failure. Show paired case changes between base and adapter. Do not claim explanation correctness from wording equality or event-ID overlap; retain explanations for qualitative inspection.

Do not tune prompts, thresholds or adapter weights using these evaluation results. Keep parser/integration test fixtures distinct from measured model outputs. These 24 traces are a small correlated set with agent-authored reference labels, not production traffic or independent expert gold. Binary SFT did not explicitly supervise four-way judgments, event attribution or explanations; this experiment measures transfer of those capabilities.

## Verification and release gates

CPU tests cover request projection and exclusion of gold/previous judgments, input hashing, schema parsing, duplicate keys, event mapping, overlength rejection, authentication-header redaction, timeouts, truncated responses and immutable result persistence. Existing monitor and training tests must remain passing. Transport fixtures may test behavior, but no mock inference appears in experiment results or deployment verification.

Before declaring deployment ready, verify from outside Modal that unauthorized requests are rejected, authenticated inventory shows both pinned model identities, both models perform real generation, and the adapter identity is correct. Measure all reserved requests locally but do not infer any of them yet; use an independently authored development trace at least as long as the longest measured request to check capacity without truncation. Verify cold-start recovery and idle shutdown. Check schema and localization on separate development cases before scored execution, without altering the frozen evaluation labels.

Publish only the authenticated endpoint URL and non-secret release metadata. Keep raw traces, gold and outputs private. No automatic retries after a request has an unknown outcome; distinguish a pre-dispatch cold-start/readiness check from resubmitting inference.

## Budget and approval

The previous $10 training/evaluation envelope does not authorize ongoing serving. Before any paid image build, GPU capacity check, deployment probe or scored request, obtain a separate serving envelope and refresh current Modal rates. Bound resource requests, container count, per-request duration, input/output sizes and authenticated request volume; include startup, warm-idle, CPU, RAM and storage in estimates.

Scale-to-zero and a one-container limit are not a hard dollar cap: repeated authenticated requests can keep a GPU running. Document the account's available budget controls and their enforcement semantics, along with an explicit operator stop command. Do not promise an exact dollar ceiling from delayed metering or request timeouts alone. No anonymous access, scheduled keepalive or unapproved warm replica.

The written design and implementation plan are approved, with the earlier subagent implementation preference retained. The user has authorized a separate USD 10 serving envelope for deployment and development probes. Reserved scenario execution remains explicitly unapproved this turn; stop before both the four-case smoke and twenty-case evaluation runs.

## Primary references

- [Modal Web Functions](https://modal.com/docs/guide/webhooks)
- [Modal scaling](https://modal.com/docs/guide/scale)
- [Modal proxy authentication](https://modal.com/docs/guide/webhook-proxy-auth)
- [vLLM BitsAndBytes support](https://docs.vllm.ai/en/latest/features/quantization/bnb/)
- [vLLM BitsAndBytes loader](https://github.com/vllm-project/vllm-bnb-plugin/blob/main/vllm_bnb_plugin/bitsandbytes_loader.py)
- [vLLM LoRA serving](https://docs.vllm.ai/en/latest/features/lora/)
- [vLLM optimization guidance](https://docs.vllm.ai/en/latest/configuration/optimization/)

These references establish available mechanisms, not compatibility of the eventual pinned deployment. The GPU gates establish that compatibility.
