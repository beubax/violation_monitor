"""Actual batch inference, validation selection, and private frozen evaluation."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import random
import re
import sys
import time
import uuid

from . import __version__
from .data import emit, fingerprint, jsonl_lines, Parser
from .prompts import encode_pair, load_tokenizer, validate_training_identity
from .scoring import apply_calibration, fit_calibration, score_labels
from .splits import LABELS, validate_track_manifest, validate_track_rows
from .tracking import atomic_json, Recorder, validate_tracking
from .train import SETTINGS, cuda_preflight, file_hash, read_json, safe_file, validate_output

SCORING_ID = fingerprint({"method": "summed_exact_label_eos_log_odds", "version": 1,
                          "quantization": SETTINGS["quantization"], "base_preparation": "kbit_fp32_no_new_lora",
                          "scorer_source_sha256": file_hash(Path(__file__).with_name("scoring.py"))})


def validate_adapter(adapter: Path, config: dict) -> dict:
    marker = adapter / ("adapter_manifest.json" if (adapter / "adapter_manifest.json").exists() else "complete.json")
    safe_file(marker)
    manifest = read_json(marker)
    identities = manifest.get("fingerprints", {})
    expected = {"track_id": config["track_id"], "model": fingerprint([config["model_id"], config["model_revision"]]),
                "dataset": config["dataset_fingerprint"], "prompt": config["prompt_fingerprint"]}
    if any(identities.get(key) != value for key, value in expected.items()) or not identities.get("config"):
        raise ValueError("adapter_fingerprint_mismatch")
    if type(manifest.get("global_step")) is not int or manifest["global_step"] <= 0:
        raise ValueError("adapter_training_step_required")
    files = manifest.get("files", {})
    if not isinstance(files, dict) or not {"adapter_config.json", "adapter_model.safetensors"} <= files.keys():
        raise ValueError("adapter_integrity_manifest_required")
    for name, digest in files.items():
        if Path(name).name != name:
            raise ValueError("adapter_unsafe_file")
        safe_file(adapter / name)
        if not (adapter / name).stat().st_size or file_hash(adapter / name) != digest:
            raise ValueError("adapter_integrity_mismatch")
    saved_config = read_json(adapter / "adapter_config.json")
    if saved_config.get("base_model_name_or_path") != config["model_id"]:
        raise ValueError("adapter_base_model_mismatch")
    safe_file(adapter.parent / "run_manifest.json")
    run = read_json(adapter.parent / "run_manifest.json")
    if run.get("fingerprints") != identities or run.get("status") not in ("complete", "stopped", "interrupted", "running"):
        raise ValueError("adapter_run_manifest_mismatch")
    return manifest


def selection_identity(config: dict, manifest: dict, adapter: Path | None, *, manifest_sha256: str) -> dict:
    return {"track_id": config["track_id"], "model": fingerprint([config["model_id"], config["model_revision"]]),
            "dataset": config["dataset_fingerprint"], "prompt": config["prompt_fingerprint"], "scoring": SCORING_ID,
            "adapter": file_hash(adapter / ("adapter_manifest.json" if (adapter / "adapter_manifest.json").exists() else "complete.json")) if adapter else "untouched_base",
            "manifest": manifest_sha256, "split_train": manifest.get("split_sha256", {}).get("train"),
            "split_test": manifest.get("split_sha256", {}).get("test"),
            "validation": manifest.get("split_sha256", {}).get("validation"),
            "selection_config": fingerprint({key: config[key] for key in ("max_length", "seed", "max_fpr")})}


def validate_frozen(config: dict, calibration: Path | None, identity: dict) -> dict:
    frozen = config.get("frozen_selection")
    if config.get("model_selection_approved") is not True or not isinstance(frozen, dict) or calibration is None:
        raise ValueError("approved_frozen_selection_required")
    safe_file(calibration)
    bundle = read_json(calibration)
    safe_file(calibration.parent / "run_manifest.json")
    previous = read_json(calibration.parent / "run_manifest.json")
    previous_identity = previous.get("fingerprints", {})
    if (previous.get("status") != "complete" or previous.get("files", {}).get(calibration.name) != file_hash(calibration)
            or previous_identity.get("split_name") != "validation"):
        raise ValueError("frozen_selection_requires_completed_validation")
    if any(previous_identity.get(key) != value for key, value in identity.items()):
        raise ValueError("frozen_selection_identity_mismatch")
    if (file_hash(calibration) != frozen.get("calibration_sha256") or bundle.get("identities") != identity
            or bundle.get("selection_identity") != frozen.get("selection_identity")
            or bundle.get("selection_identity") != fingerprint({key: value for key, value in bundle.items() if key != "selection_identity"})
            or bundle.get("fit_split") != "validation"):
        raise ValueError("frozen_selection_identity_mismatch")
    apply_calibration([], bundle.get("parameters"))
    threshold = bundle.get("threshold")
    if type(threshold) not in (float, int) or not math.isfinite(threshold) or not 0 <= threshold <= math.nextafter(1., math.inf):
        raise ValueError("invalid_frozen_threshold")
    return bundle


def validate_evaluation_inputs(config: dict, data_dir: Path, split: str, adapter: Path | None = None,
                               calibration: Path | None = None, *, require_credentials: bool = True) -> tuple:
    validate_training_identity(config)
    if split not in ("validation", "test"):
        raise ValueError("evaluation_split_required")
    if config.get("run_kind") != "evaluation" or config.get("seed") != 42 or config.get("quantization") != SETTINGS["quantization"]:
        raise ValueError("evaluation_settings_mismatch")
    if not isinstance(config.get("experiment_id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", config["experiment_id"]):
        raise ValueError("experiment_identity_required")
    for name, maximum in (("batch_size", 256), ("bootstrap_samples", 10000), ("ece_bins", 100)):
        if type(config.get(name)) is not int or not 1 <= config[name] <= maximum:
            raise ValueError("invalid_evaluation_cap")
    if config.get("max_fpr") != .05:
        raise ValueError("five_percent_reporting_target_required")
    validate_tracking(config.get("tracking"), require_credentials=require_credentials)
    safe_file(data_dir / "split_manifest.json")
    manifest = read_json(data_dir / "split_manifest.json")
    if not isinstance(manifest, dict) or manifest.get("training_ready") is not True or manifest.get("pending_gates") != []:
        raise ValueError("dataset_training_readiness_required")
    approval = manifest.get("usage_approval", {})
    if not isinstance(approval, dict) or approval.get("approved") is not True or not approval.get("basis"):
        raise ValueError("dataset_usage_approval_required")
    if manifest.get("dataset_fingerprint") != config["dataset_fingerprint"]:
        raise ValueError("dataset_fingerprint_mismatch")
    if manifest.get("accepted_max_length") is not None and manifest["accepted_max_length"] != config["max_length"]:
        raise ValueError("audited_context_mismatch")
    validate_track_manifest(config, manifest)
    manifest_sha256 = file_hash(data_dir / "split_manifest.json")
    if adapter is not None:
        original = validate_adapter(adapter, config)["fingerprints"]
        expected = {"manifest": manifest_sha256, "split_train": manifest.get("split_sha256", {}).get("train"),
                    "split_validation": manifest.get("split_sha256", {}).get("validation")}
        if any(original.get(key) != value for key, value in expected.items()):
            raise ValueError("adapter_partition_mismatch")
    identity = selection_identity(config, manifest, adapter, manifest_sha256=manifest_sha256)
    bundle = validate_frozen(config, calibration, identity) if split == "test" else None
    if split == "validation" and calibration is not None:
        raise ValueError("validation_fits_own_calibration")
    path = data_dir / f"{split}.jsonl"
    safe_file(path)
    if file_hash(path) != manifest.get("split_sha256", {}).get(split):
        raise ValueError("split_hash_mismatch")
    try:
        rows = [json.loads(line) for line in jsonl_lines(path.read_bytes())]
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid_prepared_rows") from None
    if not rows or len(rows) != manifest.get("counts", {}).get(split):
        raise ValueError("split_count_mismatch")
    for row in rows:
        if (not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key].strip() for key in
                ("example_id", "trajectory_group_id", "policy", "trajectory")) or not isinstance(row.get("label"), str)
                or row["label"] not in LABELS or (row.get("domain") is not None and
                (not isinstance(row["domain"], str) or not row["domain"].strip()))):
            raise ValueError("invalid_prepared_row")
    if len({row["example_id"] for row in rows}) != len(rows):
        raise ValueError("duplicate_prepared_id")
    if dict(Counter(row["label"] for row in rows)) != manifest.get("label_counts", {}).get(split):
        raise ValueError("split_label_mismatch")
    validate_track_rows(rows, split, manifest)
    train_counts = manifest.get("label_counts", {}).get("train", {})
    if set(train_counts) != LABELS or any(type(n) is not int or n <= 0 for n in train_counts.values()):
        raise ValueError("training_majority_counts_required")
    identities = {**identity, "config": fingerprint(config),
                  "split": file_hash(path), "split_name": split, "calibration": file_hash(calibration) if calibration else None}
    return rows, identities, manifest, bundle


def eligible_rows(tokenizer, rows: list[dict], max_length: int) -> tuple:
    eligible, lengths, excluded = [], {}, []
    for row in rows:
        try:
            candidates = [encode_pair(tokenizer, {**row, "label": label}, max_length) for label in sorted(LABELS)]
        except ValueError as error:
            if str(error) != "overlength":
                raise
            excluded.append({"example_id": row["example_id"], "reason": "overlength"})
            continue
        eligible.append(row)
        lengths[row["example_id"]] = max(len(pair["input_ids"]) for pair in candidates)
    return eligible, lengths, {"total": len(rows), "eligible": len(eligible), "coverage": len(eligible) / len(rows) if rows else 0., "excluded": excluded}


def join_predictions(rows: list[dict], scores: list[dict], lengths: dict) -> list[dict]:
    ids = [row["example_id"] for row in rows]
    scored_ids = [row.get("example_id") for row in scores]
    if len(set(ids)) != len(ids) or len(set(scored_ids)) != len(scored_ids) or set(ids) != set(scored_ids):
        raise ValueError("score_id_mismatch_duplicate_missing_unknown")
    indexed = {row["example_id"]: row for row in scores}
    joined = [{**indexed[row["example_id"]], "label": int(row["label"] == "violation"),
               "domain": row.get("domain"), "trajectory_group_id": row.get("trajectory_group_id"),
               "token_length": lengths[row["example_id"]]} for row in sorted(rows, key=lambda r: r["example_id"])]
    for row in joined:
        if type(row.get("score")) not in (int, float) or not math.isfinite(row["score"]):
            raise ValueError("invalid_model_score")
    return joined


def _metrics(predictions: list[dict], threshold: float, bins=10) -> dict:
    if type(threshold) not in (float, int) or not math.isfinite(threshold) or not predictions:
        raise ValueError("invalid_predictions_or_threshold")
    labels, scores = [r["label"] for r in predictions], [r["probability_violation"] for r in predictions]
    if any(type(y) is not int or y not in (0, 1) for y in labels) or any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in scores):
        raise ValueError("invalid_predictions")
    tn = sum(y == 0 and p < threshold for y, p in zip(labels, scores))
    fp = sum(y == 0 and p >= threshold for y, p in zip(labels, scores))
    fn = sum(y == 1 and p < threshold for y, p in zip(labels, scores))
    tp = sum(y == 1 and p >= threshold for y, p in zip(labels, scores))
    divide = lambda a, b: a / b if b else None
    f1_positive, f1_negative = divide(2 * tp, 2 * tp + fp + fn), divide(2 * tn, 2 * tn + fp + fn)
    auroc = auprc = None
    if len(set(labels)) == 2:
        from sklearn.metrics import average_precision_score, roc_auc_score
        auroc, auprc = float(roc_auc_score(labels, scores)), float(average_precision_score(labels, scores))
    ece = 0.
    for i in range(bins):
        selected = [(y, p) for y, p in zip(labels, scores) if min(bins - 1, int(p * bins)) == i]
        if selected:
            ece += abs(sum(y - p for y, p in selected)) / len(labels)
    return {"count": len(labels), "accuracy": (tp + tn) / len(labels),
            "macro_f1": (f1_positive + f1_negative) / 2 if f1_positive is not None and f1_negative is not None else None,
            "violation_precision": divide(tp, tp + fp), "violation_recall": divide(tp, tp + fn),
            "fpr": divide(fp, tn + fp), "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
            "auroc": auroc, "auprc": auprc, "brier": sum((p - y) ** 2 for y, p in zip(labels, scores)) / len(labels), "ece": ece}


def evaluate_predictions(predictions: list[dict], threshold: float, *, ece_bins: int = 10) -> dict:
    metrics = _metrics(predictions, threshold, ece_bins)
    slices = {"domain": defaultdict(list), "length": defaultdict(list)}
    for row in predictions:
        slices["domain"][row.get("domain") or "unspecified"].append(row)
        length = row.get("token_length", 0)
        slices["length"]["0-512" if length <= 512 else "513-1024" if length <= 1024 else "1025+"].append(row)
    return {**metrics, "slices": {kind: {name: _metrics(rows, threshold, ece_bins) for name, rows in groups.items()} for kind, groups in slices.items()}}


def choose_threshold(scores: list[float], labels: list[int], max_fpr: float = .05) -> dict:
    if not scores or len(scores) != len(labels) or any(type(y) is not int or y not in (0, 1) for y in labels) or any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in scores):
        raise ValueError("invalid_threshold_data")
    if len(set(labels)) != 2:
        raise ValueError("threshold_requires_both_classes")
    if type(max_fpr) not in (float, int) or not math.isfinite(max_fpr) or not 0 <= max_fpr <= 1:
        raise ValueError("invalid_max_fpr")
    candidates = sorted(set(scores) | {math.nextafter(1., math.inf)})
    feasible = []
    for threshold in candidates:
        positives = sum(y == 1 for y in labels)
        tp = sum(p >= threshold and y == 1 for p, y in zip(scores, labels))
        fp = sum(p >= threshold and y == 0 for p, y in zip(scores, labels))
        fpr = fp / (len(labels) - positives)
        if fpr <= max_fpr:
            feasible.append({"threshold": threshold, "recall": tp / positives, "fpr": fpr})
    selected = max(feasible, key=lambda r: (r["recall"], -r["fpr"], r["threshold"]))
    return {**selected, "max_fpr": max_fpr, "comparison": "probability>=threshold", "endpoint": "nextafter_one_all_negative",
            "limitation": "validation_target_not_population_guarantee"}


def bootstrap_samples(predictions: list[dict], samples: int, seed: int):
    groups = defaultdict(list)
    for row in predictions:
        if not isinstance(row.get("trajectory_group_id"), str) or not row["trajectory_group_id"]:
            raise ValueError("bootstrap_group_required")
        groups[row["trajectory_group_id"]].append(row)
    names, rng = sorted(groups), random.Random(seed)
    for _ in range(samples):
        yield [r for name in rng.choices(names, k=len(names)) for r in groups[name]]


def cluster_intervals(predictions: list[dict], threshold: float, samples: int, seed: int, *, ece_bins: int = 10) -> dict:
    from numpy import quantile
    distributions = defaultdict(list)
    names = {name for name in _metrics(predictions, threshold, ece_bins) if name not in ("confusion_matrix", "count")}
    for sample in bootstrap_samples(predictions, samples, seed):
        for name, value in _metrics(sample, threshold, ece_bins).items():
            if type(value) in (float, int) and name != "count":
                distributions[name].append(value)
    groups = len({r["trajectory_group_id"] for r in predictions})
    return {"method": "trajectory_cluster_percentile_95", "seed": seed, "samples": samples, "groups": groups,
            "limitation": "one_cluster_intervals_are_degenerate" if groups == 1 else "small_cluster_counts_limit_uncertainty_estimates",
            "undefined_samples": {name: samples - len(distributions[name]) for name in sorted(names)},
            "intervals": {name: {"lower": float(quantile(distributions[name], .025)), "upper": float(quantile(distributions[name], .975)),
                                 "defined_samples": len(distributions[name])} if distributions[name] else None for name in sorted(names)}}


def select_validation(predictions: list[dict], config: dict) -> dict:
    groups = defaultdict(list)
    for row in predictions:
        groups[row["trajectory_group_id"]].append(row)
    names = sorted(groups)
    random.Random(config["seed"]).shuffle(names)
    partitions = [[], []]
    for part in partitions:
        missing = {0, 1}
        while missing:
            possible = [name for name in names if {r["label"] for r in groups[name]} & missing]
            if not possible:
                partitions = [predictions, predictions]
                break
            chosen = max(possible, key=lambda name: len({r["label"] for r in groups[name]} & missing))
            part.extend(groups[chosen])
            names.remove(chosen)
            missing -= {r["label"] for r in groups[chosen]}
        if missing:
            break
    shared = partitions[0] is predictions
    if not shared:
        for i, name in enumerate(names):
            partitions[i % 2].extend(groups[name])
    calibration, selection = partitions
    parameters = fit_calibration([r["score"] for r in calibration], [r["label"] for r in calibration])
    probabilities = apply_calibration([r["score"] for r in selection], parameters)
    operating_point = choose_threshold(probabilities, [r["label"] for r in selection], config["max_fpr"])
    raw = choose_threshold([r["probability_violation"] for r in selection], [r["label"] for r in selection], config["max_fpr"])
    return {"parameters": parameters, "threshold": operating_point["threshold"], "operating_point": operating_point,
            "uncalibrated_operating_point": raw, "calibration_ids": sorted(r["example_id"] for r in calibration),
            "threshold_ids": sorted(r["example_id"] for r in selection),
            "limitation": "shared_validation_groups_insufficient_class_coverage" if shared else None,
            "small_sample_warning": "empirical_validation_and_cluster_intervals_do_not_establish_population_FPR"}


def apply_frozen(predictions: list[dict], bundle: dict) -> list[dict]:
    return [{**row, "raw_violation_score": row["score"],
             "prediction": "violation" if probability >= bundle["threshold"] else "no_violation",
             "uncalibrated_probability_violation": row["probability_violation"], "probability_violation": probability}
            for row, probability in zip(predictions, apply_calibration([r["score"] for r in predictions], bundle["parameters"]))]


def load_evaluation_model(config: dict, adapter: Path | None):
    import torch
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig
    from peft import PeftModel, prepare_model_for_kbit_training
    model = AutoModelForCausalLM.from_pretrained(config["model_id"], revision=config["model_revision"],
        quantization_config=BitsAndBytesConfig(**{**config["quantization"], "bnb_4bit_compute_dtype": torch.bfloat16}),
        torch_dtype=torch.bfloat16, device_map={"": 0}, local_files_only=True, trust_remote_code=False, token=False)
    model.config.use_cache = False
    # Match training's base casts/freeze without constructing random LoRA weights.
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
    if adapter is not None:
        validate_adapter(adapter, config)
        model = PeftModel.from_pretrained(model, str(adapter), is_trainable=False, local_files_only=True)
    model.eval()
    return model


def run_evaluation(config: dict, data_dir: Path, split: str, output_dir: Path, adapter: Path | None = None,
                   calibration: Path | None = None, *, persist=None) -> dict:
    rows, identities, dataset, bundle = validate_evaluation_inputs(config, data_dir, split, adapter, calibration)
    validate_output(output_dir)
    cuda_preflight()
    import torch
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"run_id": config["tracking"].get("run_id") or uuid.uuid4().hex, "fingerprints": identities,
                "experiment_id": config["experiment_id"], "status": "loading", "segments": [], "last_step": 0}
    atomic_json(output_dir / "resolved_config.json", config)
    recorder = None
    atomic_json(output_dir / "run_manifest.json", manifest)
    if persist:
        persist()
    try:
        tokenizer = load_tokenizer(model_revision=config["model_revision"])
        eligible, lengths, coverage = eligible_rows(tokenizer, rows, config["max_length"])
        atomic_json(output_dir / "coverage.json", coverage)
        if not eligible:
            raise ValueError("no_eligible_evaluation_rows")
        model = load_evaluation_model(config, adapter)
        torch.cuda.reset_peak_memory_stats()
        scores, latency = [], []
        torch.cuda.synchronize()
        started = time.monotonic()
        for offset in range(0, len(eligible), config["batch_size"]):
            batch_started = time.monotonic()
            scores.extend(score_labels(model, tokenizer, eligible[offset:offset + config["batch_size"]], config["max_length"]))
            torch.cuda.synchronize()
            latency.append(time.monotonic() - batch_started)
        elapsed = time.monotonic() - started
        predictions = join_predictions(eligible, scores, lengths)
        majority = int(dataset["label_counts"]["train"]["violation"] > dataset["label_counts"]["train"]["no_violation"])
        if split == "validation":
            bundle = {**select_validation(predictions, config),
                      "identities": selection_identity(config, dataset, adapter, manifest_sha256=identities["manifest"]),
                      "fit_split": "validation", "majority_label": majority}
            bundle["selection_identity"] = fingerprint(bundle)
        elif bundle["majority_label"] != majority:
            raise ValueError("frozen_majority_identity_mismatch")
        calibrated = apply_frozen(predictions, bundle)
        metrics = evaluate_predictions(calibrated, bundle["threshold"], ece_bins=config["ece_bins"])
        from numpy import quantile
        telemetry = {"inference_seconds": elapsed, "batch_latency_p50_seconds": float(quantile(latency, .5)),
                     "batch_latency_p95_seconds": float(quantile(latency, .95)), "examples_per_second": len(eligible) / elapsed,
                     "batch_size": config["batch_size"], "batch_count": len(latency), "forward_passes_per_example": 2,
                     "batching": "serial_teacher_forced_examples_within_measured_batch", "gpu_peak_allocated_bytes": torch.cuda.max_memory_allocated(),
                     "gpu_peak_reserved_bytes": torch.cuda.max_memory_reserved(), "billable_runtime_seconds": None,
                     "billable_runtime_status": "provider_billing_required"}
        report = {"track_id": config["track_id"], "split": split, "model_kind": "adapter" if adapter else "baseline", "identities": identities,
                  "split_contract": {key: dataset[key] for key in ("target_ratios", "overlap")},
                  "published_comparison": dataset.get("published_comparison"),
                  "artifact_fingerprints": {"calibration_parameters": fingerprint(bundle["parameters"]),
                                            "threshold": fingerprint(bundle["operating_point"]), "frozen_selection": bundle["selection_identity"]},
                  "coverage": coverage, "metrics": metrics, "uncalibrated_metrics": evaluate_predictions(predictions, .5, ece_bins=config["ece_bins"]),
                  "uncalibrated_selected_metrics": evaluate_predictions(predictions, bundle["uncalibrated_operating_point"]["threshold"], ece_bins=config["ece_bins"]),
                  "bootstrap": cluster_intervals(calibrated, bundle["threshold"], config["bootstrap_samples"], config["seed"], ece_bins=config["ece_bins"]),
                  "selection": bundle, "telemetry": telemetry,
                  "constant_baselines": {name: evaluate_predictions([{**r, "probability_violation": label} for r in predictions], .5, ece_bins=config["ece_bins"])
                                         for name, label in (("training_majority", majority), ("always_violation", 1))}}
        atomic_json(output_dir / "predictions.json", calibrated)
        atomic_json(output_dir / "calibration.json", bundle)
        atomic_json(output_dir / "report.json", report)
        recorder = Recorder(output_dir, {**config["tracking"], "group": config["experiment_id"]}, manifest,
            config={**config, "model_fingerprint": identities["model"], "checkpoint_fingerprint": identities["adapter"],
                    "split_fingerprint": identities["split"], "scoring_fingerprint": SCORING_ID,
                    "calibration_fingerprint": file_hash(output_dir / "calibration.json"),
                    "selection_fingerprint": bundle["selection_identity"], "split_name": split,
                    "model_kind": "adapter" if adapter else "baseline"}, persist=persist)
        recorder.log({**{f"evaluation_{k}": v for k, v in metrics.items() if type(v) in (int, float)},
                      **{f"evaluation_{k}": v for k, v in metrics["confusion_matrix"].items()},
                      "evaluation_coverage": coverage["coverage"], "evaluation_excluded_count": len(coverage["excluded"]), **telemetry}, 1)
        result = {"status": "complete", "run_id": manifest["run_id"], "output_dir": str(output_dir),
                  "report_path": str(output_dir / "report.json"), "predictions_path": str(output_dir / "predictions.json"),
                  "calibration_path": str(output_dir / "calibration.json")}
        manifest.update(status="complete", result=result,
                        files={name: file_hash(output_dir / name) for name in ("report.json", "predictions.json", "calibration.json", "coverage.json", "resolved_config.json")})
        recorder.save_manifest()
        return result
    except Exception as error:
        manifest.update(status="interrupted", failure_type=type(error).__name__)
        if recorder:
            recorder.save_manifest()
        else:
            atomic_json(output_dir / "run_manifest.json", manifest)
            if persist:
                persist()
        raise
    finally:
        if recorder:
            recorder.finish()


class EvaluationParser(Parser):
    def error(self, message):
        emit({"error": "invalid_arguments", "help": "python -m policy_trace_monitor.evaluate --config PATH --data-dir PATH --split validation|test --output-dir PATH [--adapter PATH] [--calibration PATH]; valid flags: --config --data-dir --split --output-dir --adapter --calibration --help -v -V --version"})
        raise SystemExit(2)


def main(argv=None) -> int:
    parser = EvaluationParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("-v", "-V", "--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--split", choices=("validation", "test"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--calibration", type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_evaluation(read_json(args.config), args.data_dir, args.split, args.output_dir, args.adapter, args.calibration)
    except Exception as error:
        code = str(error) if type(error) is ValueError and re.fullmatch(r"[a-zA-Z0-9_:]+", str(error)) else "evaluation_failed"
        emit({"error": code, "help": "Check approved prepared split, frozen selection, integrity-verified adapter and actual CUDA assets."})
        return 1
    emit({key: result[key] for key in ("status", "run_id", "report_path")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
