# L4 concurrency benchmark implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure tuned Qwen throughput, latency, and GPU memory at 1, 2, and 4 active sequences without changing the public deployment or quality-evaluation results.

**Architecture:** A temporary Modal app reuses the pinned serving image, immutable adapter, and existing dedicated caches. Its benchmark-only engine arguments vary concurrency; the production argument builder remains unchanged. Private local results are durable evidence; only sanitized aggregate telemetry is eligible for W&B upload after authorization.

**Tech Stack:** Existing Python, Modal, vLLM AsyncLLM, pinned tokenizer, pytest, NVIDIA telemetry; no new serving dependencies.

**Spec:** The benchmark contract below implements the user's request to retain the five previously proposed workload conditions, omit 8-way concurrency, and keep the existing approximately 15k total context. No 32k experiment is planned.

## Benchmark contract and global constraints

- Keep NF4 base weights, unmerged rank16 LoRA, BF16 compute/KV, piecewise compilation, prefix caching, xgrammar, and 0.8 GPU memory utilization unchanged.
- Keep the public context at 15,360 tokens and the declared output allowance at 4,096. No automatic deployment or context change.
- Benchmark the tuned model only: engine sequence limits 1, 2, 4 crossed with independently authored inputs approximately 1,000, 4,000, 8,000, and 11,000 tokens, including chat-template overhead. Engine sequence limit and input-token length are separate axes. Omit 8-way concurrency and the redundant 11,200-token target.
- Retain the five workload profiles: cold-start single request, warm uncached single request, warm repeated-prefix single request, warm output-heavy single request, and four simultaneous client requests. The burst always has four clients, so limits 1 and 2 expose queueing and limit 4 permits four active sequences. Warm output-heavy cases must require meaningful longer JSON annotations, not forced filler.
- Run each of the four warm profiles at every input length and sequence limit: 48 warm conditions. Measure cold start once per engine limit using a short request: three cold conditions, with startup and first-request timings separate. Repeating startup at every input length adds cost without changing the fixed engine's initialization workload. This is 51 conditions, not a 20-request experiment.
- Use two measured batches per warm condition. At most 168 measured warm generations, three cold first-request generations, and 24 repeated-prefix priming generations: 195 generations total. Report cache priming separately from measured batches. Save every attempt; never overwrite scenario results or retry uncertain outcomes.
- Use meaningful synthetic trace/policy inputs and real constrained generation. Do not upload the reserved 24 scenarios, their labels, credentials, or whole repository. Do not force filler output; report actual output length and distinguish an allowance from measured long-output performance.
- Record engine initialization separately. Measure server-side first-token time, total generation latency, output token counts, aggregate batch tokens/sec, finish/schema status, and sampled GPU utilization/memory/power. These timings exclude HTTP, TLS, and Modal routing and must be labeled accordingly.
- Reset the engine prefix cache before uncached, output-heavy, and burst batches if supported by the pinned version; record the reset outcome. Reset and prime before repeated-prefix measurements, excluding prime requests from measured batch throughput. Match workloads across sequence settings, and record token lengths/hashes by profile because output-heavy prompts differ. Separate cold and priming records from warm measured data.
- One temporary L4 container at a time, no automatic retries, up to 1,500 GPU seconds for the entire attempt. Reserve USD1.50 against the existing USD10 serving envelope, using refreshed rates and conservative CPU/RAM overhead before launch. This is an operator bound, not a provider-enforced dollar cap. The expanded workload may not finish within this bound: prioritize uncached and burst conditions, retain partial results, and seek approval before extending it. Do not claim the full matrix completed if the time bound stops it.
- Persist partial numeric results after each completed batch in a new private namespace on the existing compile-cache volume. On OOM, timeout, or unknown outcome, stop the attempt and report partial results; no automatic fallback or restart.
- Leave existing dirty files, production config/code, model checkpoint, public deployment, and both monitor result archives unchanged. A successful import or CPU test is not GPU proof.
- A larger context window, HTTP load benchmark, expanded concurrency deployment, and sustained load testing are out of scope for this first pass. The user subsequently authorized publishing a W&B report containing actual training, evaluation, and benchmark evidence.

## Review focus

- Token counts must include the actual chat template; input plus output allowance cannot exceed the configured limit.
- Aggregate tokens/sec must use one batch wall-clock interval, not the sum or average of overlapping request times.
- Failed or truncated generations cannot silently become successful benchmark observations.
- Upload closure and result summaries must exclude credentials, private trace text, raw outputs, and reserved scenario data.
- Engine initialization/shutdown, partial persistence, and the single-container time bound must hold even when a configuration fails.

### Task 1: Bounded benchmark and verified measurements

**Files:**
- Create: `src/policy_trace_monitor/benchmark.py` — pure condition validation and measured-batch summary.
- Create: `scripts/modal_benchmark.py` — temporary bounded cloud execution using the existing serving image and source allowlist.
- Create: `tests/test_benchmark.py` — real numeric/validation tests, no model-quality mock.
- Create after execution: `reports/concurrency-benchmark.md` — actual results and limits, never placeholder measurements.

**Interfaces:**
- Consumes: existing `server_args(config, release)`, `runtime_release(config, root)`, pinned tokenizer and immutable adapter.
- Produces: `summarize_batch(rows: list[dict], elapsed_seconds: float) -> dict` and private per-condition results with explicit context/concurrency/runtime identity.

- [x] Write failing tests: reject unsupported concurrency and over-budget token counts; assert 100 generated tokens over a shared 2-second batch interval means 50 aggregate output tokens/sec; preserve failure counts and distinguish incomplete output; reject invalid elapsed times.
- [x] Run `.venv/bin/pytest tests/test_benchmark.py -q`; confirm failures are due to missing implementation.
- [x] Implement the pure helper and temporary Modal harness. Reuse the existing pinned image and private verification pattern; isolate benchmark-only argument changes and stream no raw content into cloud logs.
- [x] Run `.venv/bin/pytest -q`; read the complete result and report any existing failure rather than hiding it. Review the upload allowlist, timeout, retry settings, token measurement, and output retention before cloud dispatch.
- [x] Verify no other GPU containers are running; refresh billing/rates and reserve the attempt. Launch one bounded job, monitor progress, and stop on the first failed configuration. Save every completed batch and retrieve numeric evidence locally.
- [x] Verify counts, finish reasons, schema validity, matched workloads, memory observations, and deployment/result preservation. Confirm zero containers after completion. Write an evidence-backed report and recommend a sequence limit without deploying it.

**Execution outcome:** The allowed partial result is 32/51 conditions and 62/99 measured batches under the time bound, with no failed generations. Cap4 and cap2 output-heavy 8k/11k cases were not measured. W&B report publication and fourteen completed aggregate/curve runs were verified through the API. See `reports/concurrency-benchmark.md`; completing the remaining matrix requires a separately approved follow-up.

## Approved completion follow-up

The user authorized finishing the entire matrix on October 11. Resume only the 37 missing measured batches: all cap4 cases plus cap2 output-heavy 8k/11k. Use one L4, no retries, an 1,800-second bound and USD1.50 reserve within the existing serving envelope. Preserve the first attempt. A short cap2 warm-up is excluded from measurements; this adds one generation beyond the original 195-call plan. Merge unique measured records and update the existing W&B report, retaining its original quality runs and sections.

- [x] Add and verify missing-batch selection and report-update validation, RED→GREEN; full suite 368 passed, 15 skipped.
- [x] Complete and verify all 99 measured batches / 51 conditions with matched workloads and no failed generations.
- [x] Update the same W&B report, verify it through the API, and record final throughput, memory, billing and limitations. Same report ID, thirteen finished numeric inference runs and both telemetry tables verified; original quality sections retained.

## Fixed context window

Retain the existing 15,360-token total context; this is not an increase to a 15k input allowance. With 4,096 reserved output tokens, input is limited to 11,264 tokens. All current quality inputs fit; the longest input leaves 216 tokens after the output allowance. NF4 quantizes weights, not our BF16 KV cache. No 32k experiment or context-window increase is included.

## Handoff

User approved native execution and W&B report publication. No production deployment changes are authorized by this benchmark.
