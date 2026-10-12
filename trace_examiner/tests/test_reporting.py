from policy_trace_monitor.reporting import validation_metrics, combined_scenarios


def test_validation_allowlist_excludes_private_content():
    report = {"uncalibrated_metrics": {"accuracy": .9, "count": 10, "slices": {"private": "trace"}},
              "metrics": {"accuracy": .8}, "telemetry": {"examples_per_second": 2, "raw_trace": "secret"}}
    result = validation_metrics(report)
    assert result == {"default/accuracy": .9, "default/count": 10,
                      "selected/accuracy": .8, "scoring/examples_per_second": 2}


def test_combination_uses_counts_and_all_positive_recall():
    pipeline = {"final_detection": {"confusion": dict(tp=2, fp=1, fn=1, tn=6)},
                "coverage": {"decisive_gold": 12, "unresolved_judgments": 2},
                "localization": {"credited": 0}, "format_failures": 0,
                "pairs": [{"gold": "violation_supported"}] * 3}
    result = combined_scenarios([{"pipelines": {"base": pipeline}}])["base"]
    assert result["conditional_accuracy"] == .8
    assert result["coverage"] == 10 / 12
    assert result["all_positive_recall"] == 2 / 3
