# Trace Analyzer

Compare policy-violation detection across **Jev**, **Codex**, **Jev → Signals**, and **Codex → Signals**. Jev/Codex select policies from the current log and history, then diagnose using their selected policies. Signals instead diagnoses the completed trace using each selector’s policy union.

## Start the UI

Run from the repository folder:

```sh
cd /Users/beubax/Desktop/ollive-disclosure-monitor
python3 -m uvicorn monitor.app:app --host 127.0.0.1 --port 8000
```

Open [localhost:8000](http://127.0.0.1:8000/). Use one server worker; if already running, just open the page. Stop with Ctrl-C. Viewing saved runs requires no credentials and makes **no model calls**.

For a fresh Python 3.11+ environment, install dependencies first:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

| Tab | Purpose |
| --- | --- |
| Replay | Pick a run and pipeline; inspect full scenario logs and flagged events. Highlight marks scenarios without hiding context. |
| Compare | Accuracy, precision, recall, cost per scenario, and latency. |
| Policies | Source documents and structured policy records. |
| Architecture | Model selection/diagnosis paths, Signals, and scoring. |

The completed 24-scenario benchmark is saved as:
- `runs/policy-v3-full-smoke-2026-10-06` — 4 scenarios.
- `runs/policy-v3-full-evaluation-2026-10-06` — 20 scenarios.

The UI has no execution controls. See [WALKTHROUGH.md](WALKTHROUGH.md) for guided inspection.

## Preview all 24 scenarios — no paid calls

Always specify a v3 protocol: the CLI otherwise defaults to the older v2 dataset.

```sh
python3 -m monitor.evaluate plan --split smoke \
  --protocol evals/policy-v3-full-smoke-2026-10-06.json
python3 -m monitor.evaluate plan --split evaluation \
  --protocol evals/policy-v3-full-evaluation-2026-10-06.json
```

These build plans without contacting providers.

## Run all 24 scenarios live

### Prepare

1. Copy the two dated protocols above to new files, such as `evals/my-smoke.json` and `evals/my-evaluation.json`. Preserve the originals.
2. Verify published Jev pricing, then update `rate_verification.jev.verified_on` in the copies to the execution date. The runner checks the process’s local date before each Jev dispatch. Verify rate cards before freezing a new run; do not merely change the date.
3. Check Codex CLI availability and ChatGPT login. Your `.env` needs `TYPESAFE_API_KEY` and `LMNR_PROJECT_API_KEY`.
4. Check the four dedicated Signals IDs are valid, paused, and not owned by another run. Never clear durable ownership to force reuse.
5. Review live authorization and caps. Choose **new, unused output directories** and never duplicate an active launch.

The existing configurations permit these maxima:

| Split | Scenarios | Triggers | Jev + Codex calls | Signals analyses | Jev spend cap |
| --- | ---: | ---: | ---: | ---: | ---: |
| Smoke | 4 | 36 | 144 | 8 | $0.20 |
| Evaluation | 20 | 165 | 660 | 40 | $0.90 |
| Total | 24 | 201 | 804 | 48 | $1.10 |

Dollar caps exclude Codex and Signals. These protocols use Jev `jev-1.13.0`, Codex `gpt-5.6-sol` with high effort, one global worker, 180-second attempt timeouts, and no automatic classifier retries.

### Launch

Load your trusted local `.env` without printing its contents:

```sh
set -a
source .env
set +a
```

After preparing the protocol copies, run smoke:

```sh
python3 -m monitor.evaluate run --split smoke \
  --protocol evals/my-smoke.json --out runs/my-smoke
```

Inspect smoke errors and Signals status before running evaluation:

```sh
python3 -m monitor.evaluate run --split evaluation \
  --protocol evals/my-evaluation.json --out runs/my-evaluation
```

Commands report JSON. A `run` exits 1 for incomplete results; invalid inputs exit 2. Inspect saved state before retrying.

**Signals caveat:** the bounded scheduler can finish with jobs still pending. The previous overnight run used additional bounded scheduler continuation before finalizing artifacts. Collection below retrieves submitted analyses but cannot dispatch queued work or finish slot cleanup. There is currently no single CLI command guaranteeing all 24 scenarios and all Signals lifecycle work complete.

Do not rerun `.superpowers/full-run-2026-10-06.py` directly: it is a historical launcher with fixed dates and already-used output paths.

## Collect late Signals results

For a saved run with already-submitted analyses:

```sh
python3 -m monitor.evaluate collect-signals \
  --run runs/my-evaluation --wait-seconds 900
```

Use `--wait-seconds 0` for one pass. This reads remote results and saves immutable local revisions under `reconciliations/`. It does **not** submit, configure, pause, or release Signals slots; cleanup is a separate lifecycle action. The UI opens the latest validated revision and retains original results.

## Recalculate saved scores — no model calls

```sh
python3 -m monitor.evaluate score \
  --run runs/policy-v3-full-evaluation-2026-10-06
```

This validates and scores frozen original artifacts, printing JSON without rewriting them. Late collected results are scored in their reconciliation revisions.

## Tests

```sh
python3 -m unittest discover -s tests
node tests/test_policy_ui.js
node --check monitor/static/app.js
```

Node is required for the UI checks.

## Reading the results

- **Quality:** scores aggregate within the selected run. Final detection counts each scenario-policy pair once. Conditional scores exclude missing execution and unresolved judgments; coverage exposes gaps. Gold is agent-authored/adjudicated, not independently expert-reviewed. Mock runs test integration, not model quality.
- **Latency:** successful incremental processing for Jev/Codex versus completed full-trace turnaround for Signals. These are different units of work, not isolated inference.
- **Cost / scenario:** selected-run cost divided by scenario count. Jev uses estimated API spend. Codex uses a display-only API equivalent at saved standard short-context rates, assuming input includes cached tokens and no cache-write charges—not a subscription charge.
- **Signals allocation:** the completed benchmark’s $0.07 is divided across 48 analyses ($0.001458 each), then added to the respective selector’s selection cost, not its diagnosis cost. This applies only to the matching saved benchmark, not future runs.
- **Shared costs:** pipeline costs overlap and must not be summed. The completed benchmark’s Jev spend estimate was $0.109645284. Signals cost metadata lives in `evals/experiment-costs.json`; display estimates leave frozen metrics unchanged.

Artifacts live under `runs/`: manifests, policies, gold, raw outputs, snapshots, Signals jobs, SQLite state, and metrics. Keep them together. Historical v2 runs remain viewable; the older 44-scenario evaluation is not the current v3 dataset. This is a single-user localhost prototype, not a public service.
