# Actual serving verification — 11 October 2026

Authenticated serving and independent development verification completed on a real L4. The endpoint is `https://tejas-ravishankar--trace-examiner-serve-serve.modal.run`; final deployment `ap-FTMtsGUIKK7GhWFsHTSdWt`, version1, has min0/max1, no keepalive and zero running containers at handoff. Its immutable source/config/release matches the deployment that completed the actual requests. Native rollback failed because the current plan does not support it; actual stop and identical-source redeploy recovery succeeded without additional inference. Account/payment settings were unchanged.

All four reserved smoke and twenty evaluation scenarios remain paused. Their export was used only for local pinned tokenization and local release-contract validation. All5828 reserved source files and all126 preexisting dirty file hashes remained unchanged. No Qwen experiment or scored comparison was created. Private request/response evidence and receipts stay outside Git.

## Identity and actual runtime

Release `a46eeab3f746baffbdc7e9415a9385a38079d4afcf1a234792b0fc6ee796fbe6` serves Qwen/Qwen3-4B-Instruct-2507 revision `cdbee75f17c01a7cc42f958dc650907174af0554`: NF4/double-quantized base, unmerged rank16/alpha32 LoRA across all seven projection targets, BF16 computation/KV,15360 context,4096 output allowance and one sequence. Only three immutable release files and eleven named source files were uploaded to dedicated serving resources; release storage is read-only.

The pinned image runs vLLM `0.11.2+cu129`, Torch `2.9.0+cu129`, Transformers `4.57.1`, tokenizers `0.22.1`, bitsandbytes `0.48.1`. Its Python3.12 alias and cleared upstream entrypoint are required for Modal startup. Installed loader bytes exactly match official v0.11.2 SHA256 `3b73db2d49d79fdd181331ca3cc86ceed4457e4cccff1192dfc78f57c82adcad`; the prior capture appended one terminal newline. Exact source/build guards remain enabled.

## Actual gates and limits

| Gate | Result |
| --- | --- |
| Serving tokenizer |24 local counts/hashes match;92705 total input tokens, maximum11048; export never uploaded |
| NF4/DQ and BF16 | Same pinned actual GPU worker audited252 NF4 states; exact nested/expanded scale, weight and matmul equality; actual GPU KV BF16 |
| Active LoRA | Actual active GPU buffers match the immutable checkpoint for every required target; rank16 verified |
| Base provenance | Exact first/last-layer NF4 code/scale equality across14 projection shards; whole-model provenance unmeasured |
| Independent context |11056 input tokens plus4096 declared allowance completed constrained JSON with stop on L4 |
| Optimization | Actual VLLM_COMPILE/Inductor and PIECEWISE graph capture4/4, sizes1/2; same worker equality gates pass |
| Authenticated internet | Inventory200 lists exactly both model names; real base/tuned chats complete full constrained JSON |
| Rejections | Unauthenticated inventory401, wrong-auth chat401, authenticated wrong-model404 |
| Content logs | Both final chats have zero secret/full-request/full-output/encoded-dump matches; both child streams go to DEVNULL |
| Idle/cold recovery | Active-to-empty provider observations without HTTP keepalive; next request uses a different cold container and completes |
| Recovery | Exact-app stop and identical-source redeploy; authenticated L4 metadata and globalzero verified |
| Native rollback | Failed: unavailable on current plan; no subscription change or success claim |
| Runner release | Top-level config/root expected_url/release identity/full context_report validates48 bodies locally; zero inference/scoring |

Runtime requests were verified on `ap-LwOP3EfSTeAaE6j0Umb0rj` version1. The recovered deployment has the same root URL and source/config/release hashes; metadata and zero-container state were checked. No GPU startup or chat was repeated after recovery because all development slots are consumed. Idle observations bound shutdown between snapshots;60seconds is configured, not measured exact shutdown time.

## Performance and numerical comparisons

| Measurement | Eager | Piecewise |
| --- | ---: | ---: |
| Direct engine initialization, seconds |49.943 |125.645 |
| Independent long input tokens |11056 |11056 |
| Complete output tokens |142 |148 |
| First token, seconds |23.076 |18.713 |
| Request duration, seconds |53.425 |23.190 |
| Peak allocated GPU bytes |18697889792, initialization-only |18330464256, including long generation |
| Observed free GPU bytes |4672126976 |4682612736 |
| Actual KV capacity, tokens |106384 |102448 |

Eager memory observation was a separate zero-generation job, not a long-generation peak. L4 total memory was23659151360bytes. Long outputs stopped naturally below4096 allowance without truncation. Complete reason text differs; verdict enum fields agree. Shared139-token output prefix mean/max absolute log-score differences are0.0129023/0.156678. No numerical equivalence, sustained throughput or accuracy conclusion is claimed.

Sequential pinned Transformers NF4 base/tuned forwards used the independent441-token short request and16 fixed tail-token positions. Reference-only PEFT0.17.1/accelerate1.10.1 accompany the same core stack; SDPA differs from vLLM kernels. LoRA autocast was disabled and every loaded LoRA parameter was converted/asserted BF16 before the tuned forward; disk bytes stayed unchanged. Loading and both forwards took23.375seconds, peak4022468096GPUbytes.

|16-position HTTP versus Transformers comparison | Base | Tuned |
| --- | ---: | ---: |
| Mean absolute target-token logprob difference |0.151270 |0.036870 |
| Maximum absolute difference |1.559089 |0.287835 |
| Top-token agreement |15/16 |16/16 |

Canonical messages/schema, pinned full token IDs, template and selected target IDs match. HF scores position i using logits[i-1]; vLLM uses prompt_logprobs[i]. The base difference is material and remains disclosed; this small sample does not establish model equivalence or scored accuracy.

Final base/tuned cold internet inventories took169.023/235.707seconds, including startup/result retrieval. Chats took17.737/27.023seconds and completed441 input tokens with217/40 output tokens respectively. A health-only exact API subprocess became ready184.127seconds after launch; already cached graph loading plus Dynamo still took76.43seconds. Direct engine initialization does not establish full API readiness.

[Modal Web Function documentation](https://modal.com/docs/guide/webhook-timeouts) describes the150second HTTP limit and303 accepted-result retrieval. Actual cold inventory returned303 at150.947seconds. The shared caller sends the original GET or POST once, then accepts at most five result GETs within the original request-opening budget, only for the same HTTPS Modal origin/443, original route and sole nonempty opaque `__modal_attempt_token`. Userinfo, fragments, extra query fields and other redirects are rejected. Result GETs carry no body; a POST is never repeated. Body reads use socket idle timeouts, not a separate whole-response wall deadline. Opaque result URLs stay private; unresolved outcomes prohibit automatic inference retry.

The existing compile volume has an image-digest-scoped TVM_FFI_CACHE_DIR. Its public addon was CPU-built without weights/private inputs/GPU:30.799seconds,26.63userCPU/1.95systemCPU seconds, peak5089736KiB childRSS. Both final inventories used the cache-enabled deployment; timings do not establish a causal cache speedup.

## Failures, budget and validation

Early image startup/version/source guards failed and were corrected with red/green checks. One early unreceipted launch remains UNKNOWN and conservatively consumes180GPU seconds/four possible requests; its original inputs and IDs were never repeated. A later long all-prompt-logprob diagnostic OOMed and the original fatal handler dumped encoded synthetic input despite normal log flags. The approved0.8 allocation, bounded short-reference diagnostics and child stdout/stderr DEVNULL preserve quantizer, targets and full context. Final hosted scan passes; the earlier failure remains in private evidence. A failed first inventory lost its exact status before persistence; later actual303 evidence is separate.

Final conservative usage is2970GPU seconds and12development slots, including failures/all four unknown slots.630GPU seconds and zero generation slots remain. The USD10 envelope and USD2other reserve are unchanged. All-initial3600seconds at L4 plus16physicalCPU/64GiB overhead and USD2reserve isUSD4.0688. These operator bounds are not a platform dollar cap; functions request2physicalCPU/16GiB and above-request billing remains possible.

Refreshed actual rates: L4USD0.8/hour, physical CPUUSD0.0473/core-hour, RAMUSD0.008/GiB-hour, volumesUSD0.09/GiB-month, egressUSD0.04/GiB. Final snapshot gross workspace metered delta wasUSD0.597203 and billed cost showed0 after credits/allowances. This delayed workspace telemetry is not an attributable settled task invoice; earlier snapshots differed. Actual invoice delta/account cap enforcement remain unverified. [Modal pricing](https://modal.com/pricing) and private API receipts provide rates. Storage persists after shutdown; future authenticated calls incur cost and require new request allowance.

Final serving suite:356passed/15skipped. Monitor transport/release regressions:52passed, including explicit-port0 rejection and original-request/result-GET budgeting. Main then found a response-timeout fixture that could expire during SSL setup before dispatch. The fixture now prebuilds a real SSLcontext while retaining its actual localhost POST/socket timeout; a separate deterministic setup-expiry case checks zero dispatch and unresolved/null findings. Both focused cases pass, and the final complete monitor suite passes348tests in45.741seconds using its existing system Python/unittest discovery. Production deadlines and no-retry semantics are unchanged. Code fixes have red/green evidence. CPU fixtures/skips do not substitute for GPU proof. Main independently reviews owned commits and integrated source; this report does not authorize reserved inference.
