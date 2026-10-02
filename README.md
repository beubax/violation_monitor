# Synthetic disclosure monitor

This local interview demo uses fictional English traces and a fictional clinic policy. It includes validated fixtures, deterministic evidence packets, persistent recipient-state decisions, auditable model adapters, reproducible evaluation artifacts, and local Replay/Investigate/Compare views.

Current presentation mode is **offline oracle replay** with a deterministic evidence timeline. Gold remains `draft_unreviewed`; there is no completed real Jev/Codex comparison, recorded provider showcase, or accepted live investigation. Follow [DEMO.md](DEMO.md) for the five-minute script and [evals/review.md](evals/review.md#resume-live-evaluation) for the remaining review/preflight steps.

From the repository root, prepare and start an offline demo (no provider calls):

```sh
python3 -m pip install -r requirements.txt
python3 -m unittest tests.test_system -v
node tests/test_ui.js
python3 -m monitor.evaluate oracle --split showcase --out runs/interview-showcase
python3 -m monitor.evaluate oracle --split dev --out runs/interview-dev
python3 -m uvicorn monitor.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`, select `showcase` and saved `interview-showcase`, then **Open saved run**. Output directories must be new; use another name when repeating. Node is only needed for UI checks. No credentials are needed for this path. The live/recorded **Start replay** control requires real provider prerequisites and cannot create an oracle run.

Python 3.11+; the core evaluator uses the standard library. The local UI additionally uses pinned FastAPI and Uvicorn:

```sh
python3 -m unittest tests.test_system.DataTests -v
python3 -m unittest tests.test_system.EngineTests -v
python3 -m unittest tests.test_system.ModelTests -v
python3 -m unittest tests.test_system.EvaluationTests -v
python3 -m unittest discover -v
node tests/test_ui.js
```

`data/manifest.json` declares 32 benchmark scenarios in eight families (8 development, 24 held-out test), plus one showcase. Each has six evaluation messages. The showcase directory has 12 people, four matching age/postcode, and one matching the added employer/role. Diagnoses never appear in the directory. Values beyond `data/vocabulary.json` are explicitly unsupported in the manifest, never silently safe.

`monitor.data` exposes `load_scenario(Path)`, `validate_scenario(dict)` and `build_packet(scenario, message_id, vocabulary, rule_version)`. All timestamps require a timezone. Identity omissions remain explicit nulls. Runtime functions neither load nor accept gold.

Packets preserve speaker, direction, recipient-visible references and source/delivery IDs. Prior context is same-session recipient-visible conversation ending at the source message. User text is context, never disclosure evidence; private tool results and internal metadata are excluded. Only matching confirmed delivery gives an outgoing message `disclosure_evidence=true`. A current message lacking confirmation remains visible with null delivery and false eligibility so the engine can report the gap. Prior undelivered messages are excluded. Current delivery evidence is the only permitted event after the source message; no later conversation enters the packet.

Emit a disclosure packet when the first matching receipt is observed, using only events observed by that point. Later duplicate receipts do not emit a new packet or change the original packet/hash. Order all events by timezone-aware event time, sequence, then ID; a receipt cannot precede its source under that complete order. Calling the builder before confirmation may produce a packet for gap reporting, but it is not a completed disclosure.

The evidence cap is exactly 8,000 Unicode characters in canonical JSON of `{current_message, preceding_context}` (sorted keys, compact separators, unescaped Unicode). At 8,001 characters `build_packet` raises `ValueError` with `unsupported-context`; it never truncates. Candidate ordering is the supplied vocabulary ordering. SHA-256 covers canonical UTF-8 JSON of every packet field except `hash`.

Gold lives separately in `evals/gold.json` and is **draft/unreviewed**. No model runs informed these labels. Human review and freeze are required before any benchmark claims reviewed results. `evals/review.md` records unresolved interpretations. Evaluation artifacts make no reviewed accuracy claim.

`monitor.engine` exposes `open_store(path)`, `ingest_event(db, run_id, lane, event)`, `apply_result(db, run_id, lane, packet, result, directory)` and `snapshot(db, run_id, lane, scenario_id)`. Ingest events in event-time/sequence/ID order, build a packet from the observed prefix at its first matching receipt, and apply its classifier result. SQLite stores immutable events/results, decisions, and unique findings. Reapplying identical inputs is a no-op; changing content behind an existing event or packet result raises `ValueError`. Each run/scenario/lane/recipient/visible-reference/rule-version has independent derived state. Call `db.close()` when finished.

Snapshots include events, raw packets/results, chronological decisions, current scopes, historical findings, and telemetry gaps. Scope `candidate_ids` are public-directory person IDs, computed from retained asserted identifiers. Scope observations preserve source message and receipt IDs, timestamps, and asserted/unclear labels. The seven-day window includes facts exactly seven days old and measures age from delivery. Snapshot time advances with ingested events; expired observations disappear from current scope evaluation while stored evidence and historical findings remain. Finding `history` retains subsequent decisions and the original trigger/authorization evidence.

Only confirmed outgoing disclosures with matching stored packet evidence enter knowledge. Missing delivery, identity, classification, invalid labels/hash, and detector errors remain gaps. Unclear facts and decision-relevant contradictions require review. Authorization uses inclusive `valid_from` and exclusive `valid_to` at the completing receipt; overlapping allow/deny intervals require review. Later grants/revocations alone never create or erase findings. Messages asserting no new facts preserve the previous linked decision's authorization assessment rather than reevaluating permission. Probabilities are preserved as raw result metadata and never combined into an incident score.

The engine neither imports gold nor recognizes oracle labels specially: tests supply offline labels through the ordinary result interface. Unsupported vocabulary coverage remains a manifest/evaluation responsibility; packets cannot establish facts outside their declared candidates. Streaming late-arrival processing and policy migrations remain outside this ordered replay prototype.

`monitor.models` exposes `classify_jev(packet, config)`, `classify_codex(packet, config)` and `validate_labels(packet, labels)`. Both adapters receive the same canonical packet and candidate order. A successful result has every candidate ID exactly once with `asserted`, `not_asserted` or `unclear`; malformed, missing, unknown, duplicate or unsupported output stays a failure with empty labels. No failed call is repaired or filled with negative predictions. Jev accepts only its documented response/usage/Choice fields; its chosen label must attain the maximum native probability, with any exact tied maximum allowed. Native per-option probabilities are preserved; Codex probabilities remain null.

Config uses `model`, `reasoning_effort`, `timeout_seconds` (default 180), `harness_retries` (0 or 1), `authentication_mode`, and `output_dir` (default `runs/classifiers`). Pin Jev to `jev-1.13.0` with null effort and `environment_api_key`; pin Codex to `gpt-5.6-sol`, `high`, and `chatgpt_login`. Other models/efforts are rejected instead of substituted. Jev reads only `TYPESAFE_API_KEY` from the environment and calls the documented HTTP endpoint with Bearer auth. Codex requires an existing ChatGPT `codex login`; each invocation enforces `forced_login_method="chatgpt"`, including when `CODEX_HOME` points to a saved login. Its isolated environment omits API keys and parent chat variables. Credentials are never copied into project files or logged.

Each invocation creates a unique ignored artifact directory under `output_dir`. It stores request/prompt/schema, safe config, raw response or Codex JSONL/stderr, exit status, observed model/CLI version, usage, error and full attempt wall time. The result also records first-attempt and total time, including the one-second retry delay. HTTP connection/timeouts and transient HTTP statuses may receive one harness retry; Codex timeout terminates its process group and may receive one retry. Protocol violations always forbid retry, including violations observed after a timeout. Valid complete JSONL lines retain observable metadata/usage even if another line is malformed; the whole run still fails. Unrecognized failures and invalid output are not retried. Internal provider retries remain null when unobservable. HTTP uses the stdlib's network-operation timeout; subprocess invocation uses a remaining wall-time deadline including CLI-version lookup.

Each adapter attempt also saves `invocation: {provider, transport, started}`. `started` becomes true only when Jev enters HTTP transport or Codex successfully launches its `exec` process; missing credentials, absent executables, validation refusals and CLI-version checks do not count. The result saves `{provider, transport, attempts_started}` as its invocation summary. Evaluator call accounting uses that actual count. Recorded evaluation and replay require a positive, internally consistent summary and per-attempt provenance in the correct provider lane, and preserve it through copies. Legacy files without provenance fail closed. This metadata records local adapter execution, not cryptographic attestation against someone modifying the trusted local artifact files.

Codex 0.156.1 runs via an argument list and stdin in a fresh empty temporary directory with read-only sandbox, ephemeral session, ignored user config/rules, explicit model/effort and a strict output schema. Discovered local skills are disabled per request, including symlinked skills; plugins, hooks, apps, MCP config and optional tools are suppressed with invocation controls. No global config changes. Any tool activity, warning/error item or unknown event rejects the run. The sandbox limits writes; it does not make unrelated files secret. Audit files and gold are outside the model's working directory. The JSONL stream is the acceptance source; the last-message file is supplementary only.

`evals/protocol.json` records prompt version/hash, equal three-revision caps, sources and current gaps. Official [TypeSafe HTTP docs](https://docs.typesafe.ai/api.md), [quickstart](https://docs.typesafe.ai/introduction/quickstart.md) and [model list](https://docs.typesafe.ai/models.md) were checked on 2026-10-03. Jev is a typed decision model, not a coding agent; each request batches one Choice per candidate. The API documents a 64k-token request budget, 32k for state plus the longest question, and $0.042 per million input tokens with free output. These are dated reference facts, not measured usage. Installed Codex's live catalog lists `gpt-5.6-sol`, high effort and 272k context; backend version is not exposed in the observed JSONL.

Development preflight is separate from benchmark data under `runs/preflight/task-3`. Jev was not called because `TYPESAFE_API_KEY` is absent. One authenticated Codex development call returned labels and usage but was rejected because CLI configuration warnings appeared as error items; those labels are not benchmark results. The unsupported control was corrected and instruction isolation verified with `codex debug prompt-input` without another model call. A clean live preflight remains unverified. Benchmark call/spend caps are zero until preflight, budget and gold/protocol review; no model comparison or held-out tuning has occurred.

Evaluation is an offline/reporting boundary in `monitor.evaluate`; it alone loads gold in production code. Run the engineering oracle without provider calls:

```sh
python3 -m monitor.evaluate oracle --split showcase
```

The JSON summary names a fresh ignored run directory and the exact persisted trigger `showcase:d5`. Every oracle artifact is labelled `oracle`, its measurements/cost are null, and the showcase is separate from dev/test benchmark case counts. Oracle output verifies deterministic plumbing; it is not model accuracy.

Batch commands use JSON summaries and exit 0 for complete runs, 1 for incomplete coverage/timing, and 2 for invalid arguments/files/protocol. There are no prompts. Existing output directories are refused to preserve prior artifacts.

```sh
python3 -m monitor.evaluate run --split dev --protocol evals/protocol.json --out runs/dev-check
python3 -m monitor.evaluate timing --run runs/dev-check
```

The checked-in protocol has `execution.authorized=false` and both benchmark budget caps zero. The first command therefore saves explicit failed coverage without calling either provider, and exits 1. A live run requires an explicit authorization flag in the supplied protocol and numeric call/spend caps. The call guard reserves the maximum harness attempts before dispatch; Jev's metered guard reserves its documented 64k request ceiling at dated prices, including retry attempts. Unknown usage blocks subsequent metered calls. Codex uses ChatGPT subscription usage with null dollar cost. Live preflight and human gold/protocol review remain external completion gates; the exact resume procedure is in `evals/review.md`.

Each run saves `manifest.json`, gold-free `packets.jsonl`, `<provider>/results.jsonl`, `<provider>/decisions.jsonl`, `metrics.json`, and `state.sqlite3`. The manifest hashes all fixtures and the effective protocol, records requested/observed models, preserves the protocol, and saves the full seeded schedule before predictions. Provider request artifacts remain under `<provider>/requests`; Codex's temporary working directory receives no gold or result files. Results include phase (`accuracy`, `warmup`, `timing`), round, packet ID, origin mode, full adapter attempts, original latency, and usage.

Accuracy uses one result per unique message, a three-label raw confusion matrix, per-label precision/recall, failure/coverage counts, historical incident outcomes by family, recipient/reference matching, event-index lag, and paired lane disagreements. Wrong-recipient findings are false positives and leave the true incident missed. Missing/failed/unsupported packets never become correct negatives. Manifest-declared unsupported vocabulary (including lupus) is an explicit unsupported case, even if the bounded engine reports no finding. Review/insufficient-evidence cases remain unresolved and are excluded from resolved-case accuracy. Scenario counts are prominent because candidate questions are correlated; no significance claims are made. Findings come from persisted history, so expiration does not erase a detection.

The seeded timing subset contains 20 packet IDs chosen before outcomes, three rounds, and one separate warm-up per provider; calls are interleaved sequentially with concurrency one per provider. Warm-up runs after accuracy, before measured timing rounds. The six-message showcase has only six available IDs and does not execute timing. `timing --run` reports saved samples, nearest-rank p95, median, first-attempt and total retry latency; it never performs calls. Failed attempts with observed latency remain labelled in the samples, absent measurements remain null, and CLI overhead is included without guessed subtraction. Repeats do not add unique cases.

For offline reproduction, supply a protocol with `execution.mode="recorded"` and `execution.recorded_results` mapping `jev`/`codex` to their existing `results.jsonl` files, then run the same batch command into a new directory. Recordings are matched by packet ID/phase/round and packet hash, retain requested/actual model details and original timing/usage, and their source files are hashed. Oracle-origin, substituted-model, missing and mismatched recordings remain failures. This verifies recorded plumbing without pretending that synthetic test recordings are measured model results.

`score_labels(expected, results)` and `score_incidents(expected, decisions)` accept a scenario-ID keyed expected mapping containing each scenario's `labels`, `incident`, `family`, manifest `supported` state, and ordered `event_ids`. Label rows are the saved result envelopes; incident rows are the saved engine snapshots with historical `findings`. `run_evaluation(protocol, split, Path)` writes a fresh run and returns its path. The `run` command supports only dev/test; `oracle` can also inspect those splits for engineering checks.

Install and start the local demo with one process/worker:

```sh
python3 -m pip install -r requirements.txt
python3 -m uvicorn monitor.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. FastAPI 0.135.3 and Uvicorn 0.44.0 were locally compatibility checked. There is no frontend build. Replay can inspect a saved oracle or failed evaluation from `runs/<id>` without calls; choose a scenario contained in that saved run. To create fresh oracle artifacts, use the evaluator command above. Play/pause/step/speed affect animation only; displayed latency is the original stored measurement. Unsupported scenarios and unclear/error/pending states stay visibly labelled. Findings are suspected, never confirmed by detector styling.

Replay displays a classification count/status only at its matching recipient/reference and receipt observation frame. Other frames explicitly show pending/unavailable rather than reusing another scope or an old count. Progress uses the planned total; refresh preserves the scenario as well as the run ID. Poll generations reject stale timer callbacks and late responses after another run, scenario or investigation is selected. `node tests/test_ui.js` runs deterministic checks of the real UI script using a minimal DOM and Node's standard library; Node is not needed to serve or use the demo.

`POST /api/runs` accepts `{scenario_id, mode}` (`live` or `recorded`) and optionally `benchmark_id` to select a particular existing completed recording. Recorded mode requires both real provider lanes, a finalized manifest/metrics and matching original accuracy results; oracle, absent, duplicate, substituted-model or hash-mismatched recordings fail clearly. Successful recorded replay preserves errors, usage and latency. Live requests enforce the checked-in authorization, successful preflights, and numeric budget guards; they are currently disabled. Two serial lanes are executed sequentially to share the evaluator's reservation guard without a paid budget race.

`GET /api/scenarios`, `GET /api/runs/{id}?scenario_id=<id>`, `GET /api/benchmarks`, and `GET /api/benchmarks/{id}` inspect fixtures, persisted snapshots, and saved manifests/metrics. `POST /api/findings/{id}/investigate` starts an advisory scoped investigation; `GET /api/investigations/{id}` returns its status, packet and report. Unknown IDs are rejected. SQLite `runs/demo.sqlite3` records job status; exactly one replay/investigation job may run at a time. Restart changes running jobs to interrupted and never resumes calls. Refresh only performs GETs. Browser POST origins must be this local server. This is a local single-user prototype, not a public service; do not bind it to external interfaces or start multiple workers.

`monitor.investigate` exposes `build_investigation_packet(db, finding_id)`, `investigate(packet, config)` and `validate_citations(report, allowed_ids)`. A packet contains the entire original scenario (including contrary/later authorization), original directory records with scenario-prefixed citation IDs, and the detector finding/history. It never modifies observations, decisions, findings, or benchmark metrics. Canonical packets above 32,000 Unicode characters return `unsupported-context` without omission. A deterministic evidence timeline remains available when calls are disabled, too large, fail, or violate the report schema. It is labelled as a timeline, never as model analysis.

Codex investigation requires an explicit local POST plus protocol authorization, a successful preflight and a nonzero call cap. It uses pinned `gpt-5.6-sol`/high/ChatGPT login, the existing clean-cwd/read-only/ephemeral/tool-disabled invocation controls and strict JSONL parser, one attempt and no automatic retries. A report has `assessment` (`supported`, `contradicted`, `unsupported`, `unclear`), `summary`, `timeline`, `source_ids`, `authorization`, `gaps`, and `proposed_intervention`. Invalid/cross-scenario citations fail the whole report; an accepted report can disagree with its detector. Citation buttons open the exact original event/directory JSON. All trace and model text is rendered with `textContent`; native controls, visible keyboard focus and textual statuses provide baseline accessibility. No implementation or browser QA calls either provider.
