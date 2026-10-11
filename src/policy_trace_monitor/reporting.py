"""Explicit numeric allowlists for publishing existing experiment evidence."""
import math

VALIDATION_FIELDS = ("accuracy", "macro_f1", "violation_precision", "violation_recall",
                     "fpr", "auroc", "auprc", "brier", "ece", "count")
TELEMETRY_FIELDS = ("examples_per_second", "batch_latency_p50_seconds", "batch_latency_p95_seconds",
                    "inference_seconds", "gpu_peak_allocated_bytes", "gpu_peak_reserved_bytes")


def validation_metrics(report):
    result = {}
    for prefix, section, fields in (("default", "uncalibrated_metrics", VALIDATION_FIELDS),
                                    ("selected", "metrics", VALIDATION_FIELDS),
                                    ("scoring", "telemetry", TELEMETRY_FIELDS)):
        for key in fields:
            value = report[section].get(key)
            if type(value) in (int, float) and math.isfinite(value):
                result[f"{prefix}/{key}"] = value
        if section != "telemetry":
            result.update({f"{prefix}/{key}": value for key, value in report[section].get("confusion_matrix", {}).items()
                           if key in ("tp", "fp", "tn", "fn") and type(value) is int and value >= 0})
    return result


def combined_scenarios(reports):
    totals = {}
    for report in reports:
        for lane, pipeline in report["pipelines"].items():
            row = totals.setdefault(lane, dict(tp=0, fp=0, tn=0, fn=0, decisive_gold=0,
                unresolved=0, gold_positive=0, localized_findings=0, format_failures=0))
            for key in ("tp", "fp", "tn", "fn"):
                row[key] += pipeline["final_detection"]["confusion"][key]
            row["decisive_gold"] += pipeline["coverage"]["decisive_gold"]
            row["unresolved"] += pipeline["coverage"]["unresolved_judgments"]
            row["gold_positive"] += sum(pair["gold"] == "violation_supported" for pair in pipeline["pairs"])
            row["localized_findings"] += pipeline["localization"]["credited"]
            row["format_failures"] += pipeline["format_failures"]
    for row in totals.values():
        tp, fp, tn, fn = (row[key] for key in ("tp", "fp", "tn", "fn"))
        observed = tp + fp + tn + fn
        row.update(conditional_accuracy=(tp + tn) / observed, coverage=observed / row["decisive_gold"],
                   precision=tp / (tp + fp), conditional_recall=tp / (tp + fn),
                   all_positive_recall=tp / row["gold_positive"], f1=2 * tp / (2 * tp + fp + fn),
                   conditional_denominator=observed)
    return totals
