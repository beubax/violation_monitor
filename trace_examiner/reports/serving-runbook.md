# Trace Examiner serving operator runbook

Status: actual authenticated L4 development verification completed on predecessor App `ap-LwOP3EfSTeAaE6j0Umb0rj` version1. The current identical-source/config/release recovered App `ap-FTMtsGUIKK7GhWFsHTSdWt` version1 was verified cold with zero containers at handoff; its post-recovery GPU startup and generation remain unmeasured. Native rollback failed on the current plan; exact-app stop and identical-source redeploy recovery succeeded without further inference. See [recorded verification and limits](serving-verification.md). **No build, cloud resource creation, deployment, inference or reserved-scenario execution is authorized by this runbook.** All 24 reserved scenarios, including four smoke scenarios, remain paused. The USD10 deployment-verification envelope supplies no scored-evaluation authorization, and no generation allowance remains; further paid work requires new approval and allowance. Any separately authorized development probes must use independently authored synthetic inputs, never copied reserved evidence.

## Pinned declaration, recorded proof and remaining limits

The required App is **`trace-examiner-serve`**, declared by `scripts/modal_serve.py`. Profile `trace-examiner`, environment `main`, workspace `tejas-ravishankar` are the recorded context; re-confirm them before any cloud operation. Use this repository's Modal 1.6.1 environment. The training launcher `scripts/modal_launcher.py` is unrelated to serving deployment; it has no serving command.

`configs/serve.json` pins Qwen/Qwen3-4B-Instruct-2507 revision `cdbee75f17c01a7cc42f958dc650907174af0554`, release `a46eeab3f746baffbdc7e9415a9385a38079d4afcf1a234792b0fc6ee796fbe6`, output allowance 4096, full model context 15360, native limit 262144, measured piecewise compilation/CUDA graphs and xgrammar constrained JSON. The engine uses 0.8 GPU memory utilization; measured readiness and cold/steady tradeoffs are recorded in `reports/serving-verification.md`. Static NF4 base weights plus **unmerged LoRA**, rank16/alpha32/dropout0.05, all seven projection targets, BF16 compute and BF16 KV are required. Public model names are exactly `qwen-base` and `trace-examiner-v1`.

The pinned vLLM loader uses **expanded cached double-quantized scales**, not resident compressed scale storage. Actual predecessor GPU evidence audited all252 NF4 states, measured nested/expanded scale, dequantization and matmul equality, verified every required active LoRA target against the checkpoint, BF16 KV, effective versions and L4 context fit. NF4 code/scale provenance was measured on first/last layers across14 projection shards; whole-model provenance and universal numerical equivalence remain unmeasured. The recorded Task7 worker RPC used `RuntimeVerifier.verify_serving_runtime` through `await engine.collective_rpc("verify_serving_runtime", timeout=120)` after an independent tuned request activated adapter ID1. There is no diagnostic HTTP route. These measurements belong to the tested predecessor and identical-image/config development engine; matching recovered source/config/release and cold metadata do not establish post-recovery GPU startup or generation. No new measurements are authorized here.

Image: `vllm/vllm-openai@sha256:2c908d5a84ed251b6a17d179f42d06df1aff353007779ac5eecd8a0ea3fe9331`. Recorded effective stack: Python3.12, CUDA12.9.1, vLLM0.11.2+cu129, torch2.9.0+cu129, bitsandbytes0.48.1, transformers4.57.1, tokenizers0.22.1, pydantic2.12.3, xgrammar0.1.25, outlines-core0.2.11; no BNB plugin. Exact dependency graph is `serving/requirements.lock`; do not infer image package versions from tags or training pins.

## Local preflight (no Modal import or network)

From `/Users/beubax/Desktop/trace_examiner`, this validates the local final checkpoint, immutable release copy, context report/hash and actual server arguments. `validate_release` can create the exclusive ignored local release copy if absent; it refuses partial or changed copies. It does not establish remote readiness.

```sh
PYTHONPATH=src .venv/bin/python - <<'PY'
import json
from pathlib import Path
from policy_trace_monitor.data import fingerprint
from policy_trace_monitor.serving import validate_release, server_args
config = json.loads(Path('configs/serve.json').read_text())
release = validate_release(Path(config['adapter_dir']), config)
report = json.loads(Path(config['context_report']).read_text())
assert fingerprint(report) == config['context_report_hash']
assert report['config_hash'] == config['context_config_hash']
assert report['max_model_len'] == config['max_model_len']
assert report['max_input_tokens'] + config['max_tokens'] <= config['max_model_len']
server_args(config, release)
print('local_preflight_passed_remote_unverified')
PY
.venv/bin/python -m pytest tests/test_serving.py tests/test_modal_serve.py -q
```

Keep `artifacts/private/checkpoint-mirror/`, `artifacts/private/serving-releases/`, `artifacts/private/serving-context-report.json`, and `artifacts/private/serving-proxy-token.json` ignored. The dedicated token JSON uses `Modal-Key`/`Modal-Secret`/`Authorization`, mode600; never cat it, echo secrets, pass secrets as command arguments, include it in image layers or commit it. Account tokens are not proxy credentials. No content logs: launcher disables request/output/access logging, usage statistics and dynamic LoRA loading; it overrides inherited controls and redirects the server child stdout/stderr to `subprocess.DEVNULL`. The actual vLLM fatal OOM path dumped encoded synthetic input despite normal logging flags; the child boundary also covers inherited worker output. Diagnostic probes remain restricted private evidence. Preserve that allowlist and never mount whole projects or training volumes.

Local Python default trust was missing its CA file while curl/Modal worked. Select an installed verified CA bundle, without disabling verification:

```sh
export SSL_CERT_FILE="$(.venv/bin/python -c 'import certifi; print(certifi.where())')"
```

Confirm certifi exists first; do not install dependencies merely to bypass a trust failure. Loopback HTTP tests do not prove the production HTTPS certificate chain.

## Paid gate: dedicated resources and deployment

Before running these commands, record fresh prices, remaining USD10 envelope, billing/control semantics, account/workspace/environment confirmation, no other paid serving job, independent review, and explicit build/resource/deployment approval. The declaration references existing volumes with `create_if_missing=False`.

```sh
.venv/bin/modal volume create trace-examiner-serving-model-cache --profile trace-examiner --env main
.venv/bin/modal volume create trace-examiner-serving-compile-cache --profile trace-examiner --env main
.venv/bin/modal volume create trace-examiner-serving-releases --profile trace-examiner --env main
.venv/bin/modal volume put trace-examiner-serving-releases \
  artifacts/private/serving-releases/a46eeab3f746baffbdc7e9415a9385a38079d4afcf1a234792b0fc6ee796fbe6 \
  /a46eeab3f746baffbdc7e9415a9385a38079d4afcf1a234792b0fc6ee796fbe6 \
  --profile trace-examiner --env main
.venv/bin/modal deploy scripts/modal_serve.py --profile trace-examiner --env main
.venv/bin/modal app info trace-examiner-serve --profile trace-examiner --env main --json
.venv/bin/modal app history trace-examiner-serve --profile trace-examiner --env main --json
```

Create only absent dedicated volumes after approval; do not blindly recreate resources or overwrite uploads with `--force`. Verify remote release files/hashes and exact immutable ID before requests. Keep `trace-examiner-checkpoints` and `trace-examiner-data` training volumes unchanged. Model cache holds pinned public model/tokenizer assets; compile cache is tied to exact runtime/GPU/mode. Release mount is read-only at `/releases/<release-id>`. A new release gets a new immutable directory and reviewed config/deployment; never mutate old release contents. Retain old release and compatible cache until rollback is no longer needed. Deleting caches can cause download/compilation cost again and is a separate operation/approval.

The declared Function requests one L4, two CPU cores, 16384MiB RAM, min0/max1 containers, 60-second scaledown window, 900-second web startup timeout and 1800-second function timeout. Cold starts may download public weights, load NF4 and LoRA, allocate KV and initialize xgrammar; first startup can approach the 900-second allowance. `max_num_seqs=1` bounds model concurrency; callers must serialize and bound traffic too. The current config uses measured VLLM_COMPILE/Inductor and PIECEWISE CUDA graphs, captured4/4 with sizes1/2; eager was the historical comparison. The same worker passed equality gates, with cold/steady timings and limits in the verification report. Recovery retained this config; changing modes requires separate authorization, measurement and review and invalidates cache assumptions.

## Effective version inspection (paid gate)

After deployment approval, take the App ID from `app info`, list only that App's containers, and choose its running server container. These commands can interact with a paid container; do not run them during local-only work.

```sh
.venv/bin/modal container list --app-id ACTUAL_APP_ID --profile trace-examiner --env main --json
.venv/bin/modal container exec ACTUAL_CONTAINER_ID --profile trace-examiner python -c 'import sys, importlib.metadata as m, torch; print(sys.version); print({k:m.version(k) for k in ("vllm","torch","bitsandbytes","transformers","tokenizers","pydantic","xgrammar","outlines-core")}); print(torch.version.cuda)'
```

The immutable image uses Python 3.12 but requires its existing `/usr/bin/python3.12` executable aliased as `python` for the SDK pip step; its upstream vLLM CLI entrypoint is cleared so Modal owns startup. Its exact installed vLLM build is `0.11.2+cu129`; the lock requirement `vllm==0.11.2` accepts that PEP 440 local build. The actual installed loader matches the unmodified official v0.11.2 bytes at SHA256 `3b73db2d49d79fdd181331ca3cc86ceed4457e4cccff1192dfc78f57c82adcad`; the former source capture appended one newline. Keep exact build/source guards. Record effective versions, image/config/release hashes and actual-worker GPU proof privately. A version listing alone does not prove active weights or adapter. Do not use logs to retrieve traces or response content.

## Authenticated inventory and one independent development call

Use the exact **root origin** returned by deployment, without `/v1` in `QWEN_ENDPOINT`; inventory GET is `/v1/models` and chat POST is `/v1/chat/completions`. Neither is a root gateway POST. Unauthenticated inventory must fail; do not add a wrapper or bypass proxy auth. Dedicated trusted caller credentials only. The following inventory example reads the ignored token into memory and prints public model names only, with verified TLS and only the narrowly validated Modal303 accepted-result exception described below. Inventory can wake a GPU, so it is inside the paid gate. Actual cold inventory returned303 at150.947seconds with the sameHTTPSorigin/443, original `/v1/models` path and sole opaque `__modal_attempt_token`; one approved GET retrieved both names. The shared monitor transport sends the original request once and permits at most five accepted-result GETs within the original request-opening budget (body reads use socket idle timeouts), with those exact origin/path/query constraints and no userinfo/fragment. All other redirects are refused, credentials never cross origins, and a POST is never repeated. Keep result URLs/tokens private; unknown outcomes still stop work.

```sh
export QWEN_ENDPOINT=https://ACTUAL_MODAL_ROOT_ORIGIN
cd /Users/beubax/Desktop/ollive-disclosure-monitor
python3 - <<'PY'
import json, os
from pathlib import Path
from monitor.qwen_evaluate import _destination, _inventory
credentials = json.loads(Path('/Users/beubax/Desktop/trace_examiner/artifacts/private/serving-proxy-token.json').read_text())
headers = {'Modal-Key':credentials['Modal-Key'], 'Modal-Secret':credentials['Modal-Secret']}
endpoint = _destination(os.environ['QWEN_ENDPOINT'], headers)
models = _inventory(endpoint, headers)
assert sorted(models) == ['qwen-base','trace-examiner-v1']
print(json.dumps(models))
PY
```

Prepare `/absolute/private/independent-development-request.json` locally with the existing `build_qwen_request` contract: independent synthetic trace and policy union, strict v5 JSON schema, temperature0 and max_tokens4096. Measure the entire system+user chat template with the pinned tokenizer; it must be at least as long as the longest measured reserved request and still fit 15360 including output. Do not copy any reserved trace text. Validate the request budget locally before this single tuned call. Use the same development input for a separately approved base call only if allowance remains; no automatic retries or load tests.

```sh
python3 - <<'PY'
import json, os
from pathlib import Path
from monitor.qwen import call_qwen
from monitor.qwen_evaluate import _destination
credentials = json.loads(Path('/Users/beubax/Desktop/trace_examiner/artifacts/private/serving-proxy-token.json').read_text())
headers = {'Modal-Key':credentials['Modal-Key'], 'Modal-Secret':credentials['Modal-Secret']}
endpoint = _destination(os.environ['QWEN_ENDPOINT'], headers)
request = json.loads(Path('/absolute/private/independent-development-request.json').read_text())
assert request['model'] == 'trace-examiner-v1' and request['temperature'] == 0 and request['max_tokens'] == 4096
assert request['response_format']['type'] == 'json_schema'
result = call_qwen(endpoint, request, proxy_headers=headers)
print(json.dumps({key:result[key] for key in ('status','http_status','error','latency_seconds')}))
PY
```

A successful transport is not a passed output-contract/quality gate. Inspect normalized JSON, usage, finish reason, max context and active model proof privately. Timeout, disconnect or crash can mean an **unknown paid outcome**: stop, inspect private intents/receipts/billing and do not retry or resume it automatically. Revoke credential exposure and preserve diagnostic artifacts without printing content.

The future scored CLI is documented in monitor `docs/qwen-retrospective.md`; its private caller release JSON must embed the validated `release` identity and complete `context_report`, plus `expected_url` at the actual root origin. Caller hashes/inventory names are not server attestation. No smoke/evaluation CLI run is authorized now.

## Pricing, traffic bounds and actual enforcement

Refresh [Modal pricing](https://modal.com/pricing) and [billing documentation](https://modal.com/docs/guide/billing) immediately before approval. Use **Function** CPU/RAM rates, not Sandbox/Notebook rates. Record timestamp, L4 seconds, requested and over-request CPU/RAM billing semantics, build/image charges, model/compile/release storage size and retention, network/egress/authenticated traffic, and any applicable credits separately. Record actual account plan and control availability without changing payment/plan/settings to proceed.

Historical 2026-10-10 snapshot: L4 USD0.000222/sec, Function CPU USD0.0000131/core/sec, RAM USD0.00000222/GiB/sec. Requested 2 cores/16GiB arithmetic:

```text
per_second = 0.000222 + 2*0.0000131 + 16*0.00000222 = 0.00028372
per_hour = 3600 * per_second = USD1.021392
```

This is not current-price verification or a total-spend estimate. Recalculate with refreshed rates:

```text
reservation = (startup_seconds + request_seconds + idle_seconds + failure_seconds)
              * (gpu_rate + billed_cpu_cores*cpu_rate + billed_ram_gib*ram_rate)
              + builds + storage_gib_months*storage_rate + traffic + other_charges
```

Reserve repeated cold starts and scale-down idle after each burst (60 seconds), failures, post-stop billing lag, over-request CPU/RAM and storage that persists after stopping. Initial verification allowance is **at most 60 total GPU minutes**, reserve **at least USD2** for other charges, and keep total conservative reservations under **USD10**. Reassess after each failed probe, not just successful calls. Bound authorized token holders, total request count, 4096 output tokens/call, one serial caller, cold starts and elapsed probe time. Track receipts privately before each paid operation. Scored traffic requires a separate budget and approval.

**No verified provider-enforced billing cap exists in the current evidence.** Team environment budgets are not advertised for Starter; the actual account plan/control availability and enforcement behavior remain unverified. Establish whether any control blocks new work, stops existing work, or merely alerts, its scope and delay/overshoot. If no usable cap is available, obtain explicit acceptance of manual bounded reservation/stop semantics before paid work. Do not call a warning, local ledger, max1 container, timeout or scale-to-zero a dollar cap. Authenticated requests can keep the service alive indefinitely; scale-to-zero removes warm compute only after inactivity and does not remove persistent storage charges.

## Stop and rollback

Once approved paid work starts, stop immediately on proof failure, unknown outcome, exhausted reservation/time or unexpected traffic:

```sh
cd /Users/beubax/Desktop/trace_examiner
.venv/bin/modal app stop trace-examiner-serve --yes --profile trace-examiner --env main
.venv/bin/modal app info trace-examiner-serve --profile trace-examiner --env main --json
.venv/bin/modal container list --app-id ACTUAL_APP_ID --profile trace-examiner --env main --json
```

Verify the App is stopped and containers terminated, then inspect metered usage privately after billing settles. Stop does not delete volumes or revoke proxy credentials; handle those lifecycles separately. Keep independent proofs and receipts and do not clear them to reset an allowance.

Task7 actually exercised native rollback and received "App deployment rollbacks are not available on current plan." Do not upgrade the plan or claim native rollback succeeded. Exact serving-app stop followed by identical pinned source/config/release redeploy was exercised without inference; recovered authenticated metadata and globalzero were verified. No post-recovery chat was repeated because the development allowance was exhausted. See [actual verification](serving-verification.md) for the final app identity and limits.

If the current plan supports rollback, for a currently **deployed** App select a previously verified compatible version from history within the authorized operation scope; rollback redeploys and can consume money:

```sh
.venv/bin/modal app history trace-examiner-serve --profile trace-examiner --env main --json
.venv/bin/modal app rollback trace-examiner-serve VERIFIED_VERSION --strategy recreate --profile trace-examiner --env main
```

Retain that version's immutable release/cache compatibility; inventory and runtime proof must be rechecked. A stopped App cannot use the deployed-state rollback command: redeploy a reviewed prior checkout/config using the same `modal deploy scripts/modal_serve.py` command only after approval. Never reset the final training checkpoint or mutate an old release.

## Old-runtime security gate

The pinned image is reproducible, **not fully patched**. Task3 recorded published advisories: [auto_map code execution](https://github.com/vllm-project/vllm/security/advisories/GHSA-2pc9-4j83-qjmr) affects >=0.10.1,<0.14.0 despite trust_remote_code false; [structured-output engine failures](https://github.com/vllm-project/vllm/security/advisories/GHSA-85xf-c7hm-whqw) lists <0.30.0, exact0.11.2 reachability untested; [scale-out route issue](https://github.com/vllm-project/vllm/security/advisories/GHSA-4xqp-c3mv-qff7) describes a0.29 route whose presence in0.11.2 is not assumed; [prompt-embedding sparse validation](https://github.com/vllm-project/vllm/security/advisories/GHSA-mcmc-2m55-j8jj) gained validation in0.13.0. Refresh upstream advisories before paid deployment; this document records prior findings and does not claim a current audit.

Only trusted credential holders may use the narrow pinned text-only Qwen/schema contract. No arbitrary model paths, dynamic adapters, prompt embeddings, multimodal inputs, remote code, token-ID extensions, client chat templates or non-finite sampling values. Proxy authentication does not fix upstream parser/loader bugs or protect against a malicious credential holder. Upgrade decisions require compatibility proof; do not silently replace the old runtime with the latest release or remove LoRA targets/quantization to get a deployment through.
