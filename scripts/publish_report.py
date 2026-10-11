"""Publish aggregate-only evidence to the explicitly approved W&B project."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from policy_trace_monitor.reporting import validation_metrics, combined_scenarios

ENTITY, PROJECT = "efficient-dl", "TraceExaminer"
TRAINING_ID = "f176dcf89c464f3eb1ba36aafe731ec9"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True, help="New private publication receipt")
    parser.add_argument("--update-report", type=Path, help="Existing receipt: update that report and reuse quality runs")
    args = parser.parse_args()
    if not args.benchmark.is_file():
        parser.error("benchmark result does not exist")
    if args.receipt.exists():
        parser.error("publication receipt already exists; refusing duplicate report")
    previous = None
    if args.update_report:
        try:
            previous = json.loads(args.update_report.read_text())
            assert previous["report_url"] and previous["report_id"]
        except (OSError, ValueError, KeyError, AssertionError):
            parser.error("existing report receipt must contain report URL and ID")
    import wandb
    import wandb_workspaces.reports.v2 as wr
    from wandb_workspaces.reports.v2 import interface
    api = wandb.Api(overrides={"entity": ENTITY, "project": PROJECT}, timeout=30)
    project = api.project(PROJECT, entity=ENTITY)
    if project is None:
        raise ValueError("approved project not found")
    # shortcut: pinned reports SDK needs API injection; replace when it accepts a client parameter.
    interface._get_api = lambda: api
    existing = wr.Report.from_url(previous["report_url"]) if previous else None
    if existing:
        assert existing.id == previous["report_id"]
        assert len(existing.blocks) >= 9 and "Bounded inference benchmark" in existing.blocks[6].text
    benchmark = json.loads(args.benchmark.read_text())
    reports = {model: json.loads((ROOT / f"artifacts/private/{name}-validation-report.json").read_text())
               for model, name in (("base", "baseline"), ("tuned", "adapter"))}
    monitor = Path("/Users/beubax/Desktop/ollive-disclosure-monitor/runs")
    scenarios = combined_scenarios([json.loads((monitor / name / "metrics.json").read_text()) for name in
                                   ("qwen-paired-smoke-20261011-094418", "qwen-paired-evaluation-20261011-094418")])
    settings = wandb.Settings(console="off", disable_code=True, save_code=False, disable_git=True,
        x_disable_stats=True, x_disable_meta=True, x_disable_machine_info=True, config_paths=[],
        sagemaker_disable=True, init_timeout=30, login_timeout=10, quiet=True, silent=True)
    directory = ROOT / "artifacts/private/report-upload"
    directory.mkdir(exist_ok=True)
    tag = hashlib.sha256(args.benchmark.read_bytes()).hexdigest()[:12]
    run_ids = []

    def publish(name, kind, metrics, config, table=None):
        run_id = hashlib.sha256(f"{tag}:{name}".encode()).hexdigest()[:16]
        run = wandb.init(entity=ENTITY, project=PROJECT, id=run_id, name=name, resume="allow",
                         job_type=kind, config={"report_version": tag, **config}, dir=str(directory), settings=settings)
        run.log(metrics)
        if table is not None:
            run.log(table)
        run.finish()
        run_ids.append(run_id)
        print(f"published aggregate run: {name}", file=sys.stderr)
        return run_id

    for model, source in reports.items():
        if existing:
            continue
        publish(f"PolicyGuardBench validation — {model}", "validation-report", validation_metrics(source),
                {"model_kind": model, "dataset_fingerprint": source["identities"]["dataset"],
                 "split_fingerprint": source["identities"]["split"], "source_report_sha256": hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()})
    for lane, metrics in scenarios.items():
        if existing:
            continue
        publish(f"24 scenarios — {lane}", "scenario-report", metrics, {"lane": lane, "scenarios": 24})

    measured = [value for value in benchmark["records"].values() if isinstance(value, dict) and "rows" in value]
    columns = ["sequence_limit", "profile", "target_input_tokens", "repetition", "actual_input_tokens", "requests",
               "batch_seconds", "aggregate_output_tokens_per_second", "mean_ttft_seconds", "mean_latency_seconds",
               "peak_gpu_memory_mib", "mean_gpu_utilization_percent", "mean_gpu_power_watts", "output_tokens", "failed_requests"]
    table_rows = []
    gpu_rows = []
    for record in measured:
        samples = record["gpu_samples"]
        gpu_rows.extend([record["sequence_limit"], record["profile"], record["target_input_tokens"], record["repetition"],
                         sample["offset_seconds"], sample["utilization_percent"], sample["memory_mib"], sample["power_watts"]]
                        for sample in samples)
        row = [record["sequence_limit"], record["profile"], record["target_input_tokens"], record["repetition"],
               record["rows"][0]["input_tokens"], len(record["rows"]), record["batch_seconds"],
               record["successful_output_tokens_per_second"], statistics.mean(r["ttft_seconds"] for r in record["rows"]),
               statistics.mean(r["latency_seconds"] for r in record["rows"]), max(s["memory_mib"] for s in samples),
               statistics.mean(s["utilization_percent"] for s in samples), statistics.mean(s["power_watts"] for s in samples),
               record["generated_output_tokens"], record["failed_requests"]]
        table_rows.append(row)
    completed_conditions = len({(r["sequence_limit"], r["profile"], r["target_input_tokens"]) for r in measured})
    startup = {f"engine_initialization_seconds/cap{r['sequence_limit']}": r["engine_initialization_seconds"]
               for r in measured if r["profile"] == "cold"}
    benchmark_id = publish("L4 concurrency benchmark", "inference-benchmark", {
        "completed_conditions": completed_conditions, "planned_conditions": 51, "measured_batches": len(measured),
        "gpu_job_elapsed_seconds": benchmark["elapsed_seconds"], **startup},
        {"status": benchmark["status"], "max_model_len": 15360, "output_allowance": 4096, "timing_scope": "engine_only"},
        {"benchmark_batches": wandb.Table(columns=columns, data=table_rows),
         "gpu_samples": wandb.Table(columns=["sequence_limit", "profile", "target_input_tokens", "repetition",
                                              "batch_offset_seconds", "utilization_percent", "memory_mib", "power_watts"], data=gpu_rows)})
    # Separate profile/cap curves so cold starts and cache priming cannot pollute warm comparisons.
    for cap in (1, 2, 4):
        for profile in ("uncached", "burst", "cached", "output_heavy"):
            selected = [dict(zip(columns, row)) for row in table_rows if row[0] == cap and row[1] == profile]
            if not selected:
                continue
            run_id = hashlib.sha256(f"{tag}:{cap}:{profile}".encode()).hexdigest()[:16]
            run = wandb.init(entity=ENTITY, project=PROJECT, id=run_id, name=f"cap={cap} {profile}", resume="allow",
                            job_type="inference-curves", dir=str(directory), settings=settings,
                            config={"report_version": tag, "sequence_limit": cap, "profile": profile})
            run.define_metric("target_input_tokens")
            for key in columns[6:]:
                run.define_metric(key, step_metric="target_input_tokens")
            for target in sorted({r["target_input_tokens"] for r in selected}):
                group = [r for r in selected if r["target_input_tokens"] == target]
                run.log({"target_input_tokens": target, **{key: statistics.mean(r[key] for r in group) for key in columns[6:]}})
            run.finish()
            run_ids.append(run_id)

    def runset(kind):
        return wr.Runset(entity=ENTITY, project=PROJECT, filters=f'JobType == "{kind}" and Config("report_version") == "{tag}"')
    validation_table = "| Model | Default accuracy | Macro F1 | Precision | Recall | Selected accuracy |\n|---|---:|---:|---:|---:|---:|\n"
    for model, source in reports.items():
        m = source["uncalibrated_metrics"]
        validation_table += f"| {model} | {m['accuracy']:.2%} | {m['macro_f1']:.4f} | {m['violation_precision']:.2%} | {m['violation_recall']:.2%} | {source['metrics']['accuracy']:.2%} |\n"
    scenario_table = "| Model | Conditional accuracy | Coverage | Precision | All-positive recall | F1 | Unresolved | Credited findings |\n|---|---:|---:|---:|---:|---:|---:|---:|\n"
    for lane, row in scenarios.items():
        scenario_table += f"| {lane} | {row['conditional_accuracy']:.2%} | {row['coverage']:.2%} | {row['precision']:.2%} | {row['all_positive_recall']:.2%} | {row['f1']:.4f} | {row['unresolved']} | {row['localized_findings']} |\n"
    benchmark_table = "| Cap | Profile | Input target | Repetition | Output tokens/s | TTFT (s) | Peak VRAM (MiB) |\n|---:|---|---:|---:|---:|---:|---:|\n"
    for row in table_rows:
        benchmark_table += f"| {row[0]} | {row[1]} | {row[2]} | {row[3]} | {row[7]:.2f} | {row[8]:.2f} | {row[10]:.0f} |\n"
    burst_groups = {cap: [r for r in measured if r["sequence_limit"] == cap and r["profile"] == "burst"] for cap in (1, 2, 4)}
    recommendation = ""
    if all(len(rows) == 8 and all(r["failed_requests"] == 0 for r in rows) for rows in burst_groups.values()):
        rates = {cap: sum(r["generated_output_tokens"] for r in rows) / sum(r["batch_seconds"] for r in rows)
                 for cap, rows in burst_groups.items()}
        assert all(rate > 0 for rate in rates.values()), "successful burst throughput must be positive"
        ranking = ", ".join(f"cap{cap}: {rate:.2f} tokens/s" for cap, rate in rates.items())
        recommendation = f"\n\nAcross the matched four-client burst matrix: {ranking} (total output tokens divided by total batch seconds). These measurements do not change the deployment, and two repetitions do not establish a universal ranking."
    report = wr.Report(entity=ENTITY, project=PROJECT, title="TraceExaminer training quality and L4 inference", description=f"Evidence snapshot {tag}; aggregate-only report.", blocks=[
        wr.MarkdownBlock(text="# Experiment overview\nQwen3-4B-Instruct-2507, pinned revision cdbee75f17c01a7cc42f958dc650907174af0554. One epoch QLoRA SFT; rank16, alpha32, seven attention/MLP projections. NF4 double-quantized base and unmerged adapter on one Modal L4. Serving context remains 15,360 total tokens, reserving 4,096 output tokens. No deployment changes.\n\n## Training"),
        wr.PanelGrid(runsets=[wr.Runset(entity=ENTITY, project=PROJECT, filters=f'ID == "{TRAINING_ID}"')], panels=[
            wr.LinePlot(title="Training loss", x="optimizer_step", y=["loss"]),
            wr.LinePlot(title="Teacher-forced validation loss", x="optimizer_step", y=["eval_loss"]) ]),
        wr.MarkdownBlock(text="## PolicyGuardBench validation\n5,526 examples for each model; matched dataset/split/prompt. Default threshold results are distinct from the independently selected operating points. Threshold selection/calibration used validation data: these are not untouched test results. Scoring uses two teacher-forced label forward passes per example, not streaming generation.\n\n" + validation_table),
        wr.PanelGrid(runsets=[runset("validation-report")], panels=[wr.BarPlot(title="Default-threshold quality", metrics=["default/accuracy", "default/macro_f1", "default/violation_recall"])]),
        wr.MarkdownBlock(text="## Existing 24-scenario comparison\nLatest saved tuned rerun only; not a best-of-runs score. 152 scenario-policy pairs: 146 decisive and six uncertain gold labels. Conditional accuracy excludes unresolved judgments, so compare coverage and all-positive recall too. Many unselected negative policies count as correct routing misses; accuracy is not solely a judge score. Signals uses its saved pipeline, while Qwen receives the frozen union of Codex-selected policies and full trace. These are pipeline comparisons, not perfectly identical model protocols.\n\n" + scenario_table + "\nBoth Qwen models have zero credited event-localization findings despite valid JSON. The small synthetic set is not a statistically strong generalization claim; no human gold audit was performed."),
        wr.PanelGrid(runsets=[runset("scenario-report")], panels=[wr.BarPlot(title="Scenario detection and coverage", metrics=["conditional_accuracy", "precision", "all_positive_recall", "coverage"])]),
        wr.MarkdownBlock(text=f"## Bounded inference benchmark\nStatus: **{benchmark['status']}**. {completed_conditions}/51 conditions have at least one recorded batch; {len(measured)}/99 planned measured batches. Missing cells are unmeasured, not zero. Caps 1/2/4; targets 1k/4k/8k/11k; two warm repetitions; four clients for bursts. Independent synthetic performance workload, not an accuracy benchmark. Output-heavy requests require ten substantive annotations versus two normally; 4,096 is an allowance, not proof of that output length.\n\nCombined GPU job elapsed: {benchmark['elapsed_seconds']:.1f}s across attempts. First attempt bounded at 1,500 seconds; follow-up bounded at 1,800 seconds, each with USD1.50 reserved; final provider billing may lag. Completed measurements were not repeated. The resumed cap2 engine's short warm-up is excluded. Timings are server-engine only and exclude HTTP/TLS/Modal routing. Cold means a newly initialized engine sharing already-populated model/compiler caches, not a completely uncached deployment. Engine initialization seconds: {startup}. Prefix cache resets precede uncached/output-heavy/burst cases; priming is excluded from cached measurements. GPU samples are NVIDIA readings in the actual L4 container, not local laptop system charts.\n\n" + benchmark_table),
        wr.PanelGrid(runsets=[runset("inference-curves")], panels=[
            wr.LinePlot(title="Aggregate output throughput", x="target_input_tokens", y=["aggregate_output_tokens_per_second"]),
            wr.LinePlot(title="First-token latency", x="target_input_tokens", y=["mean_ttft_seconds"]),
            wr.LinePlot(title="Request latency", x="target_input_tokens", y=["mean_latency_seconds"]),
            wr.LinePlot(title="Peak GPU memory", x="target_input_tokens", y=["peak_gpu_memory_mib"]),
            wr.LinePlot(title="GPU utilization", x="target_input_tokens", y=["mean_gpu_utilization_percent"]),
            wr.LinePlot(title="GPU power", x="target_input_tokens", y=["mean_gpu_power_watts"]) ]),
        wr.MarkdownBlock(text=f"[Full numeric batch table](https://wandb.ai/{ENTITY}/{PROJECT}/runs/{benchmark_id})\n\n## Limits\nTwo repetitions are insufficient for stable tail-latency estimates. No 8-way or 32k tests, HTTP load test, sustained load, or claim of full-output-token capacity. The pinned vLLM release remains restricted to trusted credential holders. Raw prompts, responses, labels, scenario IDs, and credentials are not uploaded in this report.")])
    if recommendation:
        report.blocks.insert(-1, wr.MarkdownBlock(text="## Sequence limit assessment" + recommendation))
    if existing:
        existing.blocks = existing.blocks[:6] + report.blocks[6:]
        existing.description = report.description
        report = existing
    report.save()
    verified = wr.Report.from_url(report.url)
    assert verified.title == report.title and verified.id == report.id
    with os.fdopen(os.open(args.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump({"report_url": report.url, "report_id": report.id, "run_ids": run_ids, "verified": True}, handle, indent=2)
    print(f"status: published\nreport_url: {json.dumps(report.url)}")


if __name__ == "__main__":
    main()
