"""Constructed prediction/math fixtures; these are not inference observations."""
import importlib
import json
import math
import os

import pytest

from test_train import config as training_config, prepared, prepared_unicode


def evaluation():
    return importlib.import_module("policy_trace_monitor.evaluate")


def config():
    value = training_config(True)
    return {**{key: value[key] for key in ("track_id", "model_id", "model_revision", "prompt_fingerprint", "dataset_fingerprint",
                                           "max_length", "seed", "quantization", "tracking")},
            "run_kind": "evaluation", "experiment_id": "fixture-experiment", "batch_size": 2,
            "bootstrap_samples": 30, "ece_bins": 10, "max_fpr": .05}


def predictions():
    return [{"example_id": str(i), "trajectory_group_id": str(i // 2), "label": y,
             "probability_violation": p, "score": math.log(p / (1 - p)), "domain": "fixture", "token_length": 100}
            for i, (y, p) in enumerate([(0, .1), (0, .6), (1, .8), (1, .4)])]


def test_evaluation_context_must_match_measured_preparation_candidate(tmp_path):
    value = config()
    directory = tmp_path / "prepared"
    manifest = prepared(directory, value)
    manifest["accepted_max_length"] = 2048
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="audited_context_mismatch"):
        evaluation().validate_evaluation_inputs({**value, "max_length": 4096}, directory, "validation")


def test_known_confusion_matrix():
    result = evaluation().evaluate_predictions(predictions(), .5)
    assert result["confusion_matrix"] == {"tn": 1, "fp": 1, "fn": 1, "tp": 1}
    assert result["accuracy"] == result["macro_f1"] == result["violation_precision"] == result["violation_recall"] == .5
    assert result["brier"] == pytest.approx(.1925)
    assert result["auroc"] == .75
    assert result["slices"]["domain"]["fixture"]["count"] == 4


def test_prediction_ids_remain_aligned():
    rows = [{"example_id": "a", "label": "violation", "trajectory_group_id": "g1"},
            {"example_id": "b", "label": "no_violation", "trajectory_group_id": "g2"}]
    scores = [{"example_id": "b", "score": -2, "probability_violation": .1},
              {"example_id": "a", "score": 2, "probability_violation": .9}]
    joined = evaluation().join_predictions(rows, scores, {"a": 10, "b": 20})
    assert [(r["example_id"], r["label"], r["score"]) for r in joined] == [("a", 1, 2), ("b", 0, -2)]
    assert evaluation().evaluate_predictions(joined, .5)["accuracy"] == 1


@pytest.mark.parametrize("scores", [[{"example_id": "a", "score": 1, "probability_violation": .8}] * 2,
    [], [{"example_id": "unknown", "score": 1, "probability_violation": .8}]])
def test_id_join_refuses_duplicate_missing_unknown(scores):
    with pytest.raises(ValueError, match="score_id"):
        evaluation().join_predictions([{"example_id": "a", "label": "violation"}], scores, {"a": 10})


def test_missing_class_auc_is_unavailable():
    result = evaluation().evaluate_predictions([{**r, "label": 1} for r in predictions()], .5)
    assert result["auroc"] is None and result["auprc"] is None and result["fpr"] is None
    json.dumps(result, allow_nan=False)


def test_threshold_maximizes_recall_with_boundary_and_above_one_endpoint():
    module = evaluation()
    result = module.choose_threshold([.2, .3, .6, .9], [0, 0, 1, 1])
    assert result["recall"] == 1 and result["fpr"] == 0 and result["threshold"] == .6
    result = module.choose_threshold([1, 1], [0, 1])
    assert result["threshold"] > 1 and result["recall"] == result["fpr"] == 0
    with pytest.raises(ValueError, match="both_classes"):
        module.choose_threshold([.2], [0])


def test_cluster_bootstrap_resamples_whole_trajectories():
    module = evaluation()
    samples = list(module.bootstrap_samples(predictions(), 7, 42))
    for sample in samples:
        ids = [r["example_id"] for r in sample]
        assert ids.count("0") == ids.count("1") and ids.count("2") == ids.count("3")
    assert samples == list(module.bootstrap_samples(predictions(), 7, 42))
    result = module.cluster_intervals(predictions(), .5, 7, 42)
    assert result["seed"] == 42 and result["samples"] == 7


def test_cluster_bootstrap_streams_replicates():
    rows = [{**r, "trajectory_group_id": "one-group"} for r in predictions()]
    samples = evaluation().bootstrap_samples(rows, 10000, 42)
    assert next(samples) == rows


def test_validation_partition_is_group_disjoint_or_explicit_shared_limitation():
    rows = [{**r, "trajectory_group_id": r["example_id"]} for r in predictions()]
    selection = evaluation().select_validation(rows, config())
    assert set(selection["calibration_ids"]).isdisjoint(selection["threshold_ids"])
    assert selection["limitation"] is None
    selection = evaluation().select_validation(predictions(), config())
    assert selection["limitation"] == "shared_validation_groups_insufficient_class_coverage"


def test_no_calibration_fit_on_test(monkeypatch):
    module = evaluation()
    monkeypatch.setattr(module, "fit_calibration", lambda *args: pytest.fail("test must never fit calibration"))
    bundle = {"parameters": {"slope": 1, "intercept": 0, "clip": 1e-7}, "threshold": .6}
    result = module.apply_frozen(predictions(), bundle)
    assert result[0]["probability_violation"] == pytest.approx(.1)


@pytest.mark.parametrize("threshold, expected", [(.5, "violation"), (math.nextafter(1., math.inf), "no_violation")])
def test_saved_prediction_decision_matches_threshold_boundary(threshold, expected):
    rows = [{"example_id": "tie", "label": 0, "score": 0., "probability_violation": .5}]
    bundle = {"parameters": {"slope": 1., "intercept": 0., "clip": 1e-7}, "threshold": threshold}
    saved = evaluation().apply_frozen(rows, bundle)
    assert saved[0]["raw_violation_score"] == 0.
    assert saved[0]["prediction"] == expected
    assert evaluation().evaluate_predictions(saved, threshold)["confusion_matrix"]["fp"] == int(expected == "violation")


def test_input_validation_only_reads_requested_split_and_requires_frozen_test(tmp_path, monkeypatch):
    value = config()
    data = tmp_path / "data"
    prepared(data, value)
    (data / "test.jsonl").symlink_to(tmp_path / "never-open")
    rows, identities, manifest, bundle = evaluation().validate_evaluation_inputs(value, data, "validation")
    assert len(rows) == 2 and identities["split"] == manifest["split_sha256"]["validation"] and bundle is None
    with pytest.raises(ValueError, match="frozen_selection"):
        evaluation().validate_evaluation_inputs(value, data, "test")
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    value["tracking"].update(mode="online", project="approved", entity="team", private_project_approved=True)
    evaluation().validate_evaluation_inputs(value, data, "validation", require_credentials=False)
    with pytest.raises(ValueError, match="credentials"):
        evaluation().validate_evaluation_inputs(value, data, "validation")


@pytest.mark.parametrize("record_separator", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("trailing_separator", [False, True], ids=["no-final-lf", "final-lf"])
def test_evaluation_validator_preserves_literal_unicode_evidence(tmp_path, record_separator, trailing_separator):
    value = config()
    data = tmp_path / "data"
    expected = prepared_unicode(data, value, record_separator, trailing_separator)
    rows, identities, _, _ = evaluation().validate_evaluation_inputs(value, data, "validation")
    assert rows == expected["validation"]
    from policy_trace_monitor.train import file_hash
    assert identities["split"] == file_hash(data / "validation.jsonl")


def test_evaluation_validator_rejects_interior_blank_record_with_matching_hash(tmp_path):
    value = config()
    data = tmp_path / "data"
    manifest = prepared(data, value)
    path = data / "validation.jsonl"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\n\n", 1))
    from policy_trace_monitor.train import file_hash
    manifest["split_sha256"]["validation"] = file_hash(path)
    (data / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="invalid_prepared_rows"):
        evaluation().validate_evaluation_inputs(value, data, "validation")


def test_overlength_coverage_is_reported():
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual pinned cached tokenizer opt-in")
    from policy_trace_monitor.prompts import load_tokenizer
    rows = [{"example_id": "short", "policy": "Never pay.", "trajectory": "Pay.", "domain": None},
            {"example_id": "long", "policy": "Never pay.", "trajectory": "Pay. " * 5000, "domain": None}]
    eligible, lengths, coverage = evaluation().eligible_rows(load_tokenizer(), rows, 2048)
    assert [r["example_id"] for r in eligible] == ["short"] and lengths["short"] > 0
    assert coverage == {"total": 2, "eligible": 1, "coverage": .5, "excluded": [{"example_id": "long", "reason": "overlength"}]}


def test_nonempty_output_is_refused_before_cuda(tmp_path):
    value = config()
    data = tmp_path / "data"
    prepared(data, value)
    output = tmp_path / "keep"
    output.mkdir()
    (output / "file").write_text("keep")
    with pytest.raises(ValueError, match="nonempty_output"):
        evaluation().run_evaluation(value, data, "validation", output)
    assert (output / "file").read_text() == "keep"


def test_final_export_manifest_verifies_files_and_base(tmp_path):
    from policy_trace_monitor.train import complete_adapter, file_hash
    value = config()
    directory = tmp_path / "final_adapter"
    directory.mkdir()
    (directory / "adapter_config.json").write_text(json.dumps({"base_model_name_or_path": value["model_id"]}))
    (directory / "adapter_model.safetensors").write_bytes(b"constructed integrity bytes")
    identities = {"track_id": value["track_id"], "model": evaluation().fingerprint([value["model_id"], value["model_revision"]]),
                  "dataset": value["dataset_fingerprint"], "prompt": value["prompt_fingerprint"], "config": "c" * 64}
    complete_adapter(directory, identities, 20)
    (tmp_path / "run_manifest.json").write_text(json.dumps({"fingerprints": identities, "status": "complete"}))
    assert evaluation().validate_adapter(directory, value)["files"]["adapter_model.safetensors"] == file_hash(directory / "adapter_model.safetensors")
    with pytest.raises(ValueError, match="adapter_fingerprint_mismatch"):
        evaluation().validate_adapter(directory, {**value, "track_id": "published"})
    (directory / "adapter_model.safetensors").write_bytes(b"changed")
    with pytest.raises(ValueError, match="adapter_integrity"):
        evaluation().validate_adapter(directory, value)


def test_adapter_validation_rejects_replacing_validation_with_training_rows(tmp_path):
    module = evaluation()
    from policy_trace_monitor.train import complete_adapter, validate_training_inputs
    value = config()
    data = tmp_path / "data"
    manifest = prepared(data, value)
    _, original = validate_training_inputs(training_config(True), data)
    directory = tmp_path / "training-run/final_adapter"
    directory.mkdir(parents=True)
    (directory / "adapter_config.json").write_text(json.dumps({"base_model_name_or_path": value["model_id"]}))
    (directory / "adapter_model.safetensors").write_bytes(b"constructed integrity fixture, not model weights")
    complete_adapter(directory, original, 20)
    (directory.parent / "run_manifest.json").write_text(json.dumps({"fingerprints": original, "status": "complete"}))
    assert module.validate_evaluation_inputs(value, data, "validation", adapter=directory)[0][0]["example_id"].startswith("validation")
    (data / "validation.jsonl").write_bytes((data / "train.jsonl").read_bytes())
    manifest["split_sha256"]["validation"] = module.file_hash(data / "validation.jsonl")
    (data / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="adapter_partition_mismatch"):
        module.validate_evaluation_inputs(value, data, "validation", adapter=directory)


def test_frozen_test_rejects_replacing_test_with_training_rows_before_access(tmp_path, monkeypatch):
    module = evaluation()
    value = config()
    data = tmp_path / "data"
    manifest = prepared(data, value)
    path = data / "test.jsonl"
    path.write_text((data / "validation.jsonl").read_text().replace("validation", "test"))
    manifest["split_sha256"]["test"] = module.file_hash(path)
    manifest["counts"]["test"] = 2
    manifest["label_counts"]["test"] = {"violation": 1, "no_violation": 1}
    (data / "split_manifest.json").write_text(json.dumps(manifest))
    _, original, _, _ = module.validate_evaluation_inputs(value, data, "validation")
    bundle = {**module.select_validation(predictions(), value),
              "identities": module.selection_identity(value, manifest, None, manifest_sha256=original["manifest"]),
              "fit_split": "validation", "majority_label": 0}
    bundle["selection_identity"] = module.fingerprint(bundle)
    previous = tmp_path / "baseline-validation"
    previous.mkdir()
    calibration = previous / "calibration.json"
    calibration.write_text(json.dumps(bundle))
    (previous / "run_manifest.json").write_text(json.dumps({"status": "complete", "fingerprints": original,
        "files": {"calibration.json": module.file_hash(calibration)}}))
    value.update(model_selection_approved=True, frozen_selection={"calibration_sha256": module.file_hash(calibration),
                                                                 "selection_identity": bundle["selection_identity"]})
    assert module.validate_evaluation_inputs(value, data, "test", calibration=calibration)[0][0]["example_id"].startswith("test")
    path.write_bytes((data / "train.jsonl").read_bytes())
    manifest["split_sha256"]["test"] = module.file_hash(path)
    (data / "split_manifest.json").write_text(json.dumps(manifest))
    real_safe_file = module.safe_file
    def prohibit_test_access(candidate):
        if candidate == path:
            pytest.fail("partition change must be rejected before accessing test rows")
        real_safe_file(candidate)
    monkeypatch.setattr(module, "safe_file", prohibit_test_access)
    with pytest.raises(ValueError, match="frozen_selection_identity_mismatch"):
        module.validate_evaluation_inputs(value, data, "test", calibration=calibration)


def test_frozen_bundle_is_bound_to_validation_candidate_and_approval(tmp_path):
    module = evaluation()
    value = config()
    data = tmp_path / "data"
    manifest = prepared(data, value)
    content = (data / "validation.jsonl").read_text().replace("validation", "test")
    (data / "test.jsonl").write_text(content)
    import hashlib
    manifest["split_sha256"]["test"] = hashlib.sha256(content.encode()).hexdigest()
    manifest["counts"]["test"] = 2
    manifest["label_counts"]["test"] = {"violation": 1, "no_violation": 1}
    (data / "split_manifest.json").write_text(json.dumps(manifest))
    bundle = {**module.select_validation(predictions(), value),
              "identities": module.selection_identity(value, manifest, None, manifest_sha256=module.file_hash(data / "split_manifest.json")),
              "fit_split": "validation", "majority_label": 0}
    bundle["selection_identity"] = module.fingerprint(bundle)
    previous = tmp_path / "validation-run"
    previous.mkdir()
    path = previous / "calibration.json"
    path.write_text(json.dumps(bundle))
    (previous / "run_manifest.json").write_text(json.dumps({"status": "complete", "fingerprints": {**bundle["identities"], "split_name": "validation"},
                                                           "files": {"calibration.json": module.file_hash(path)}}))
    value.update(model_selection_approved=True, frozen_selection={"calibration_sha256": module.file_hash(path), "selection_identity": bundle["selection_identity"]})
    assert module.validate_evaluation_inputs(value, data, "test", calibration=path)[3] == bundle
    with pytest.raises(ValueError, match="identity_mismatch"):
        module.validate_evaluation_inputs({**value, "max_length": 1024}, data, "test", calibration=path)
    value["model_selection_approved"] = False
    with pytest.raises(ValueError, match="frozen_selection"):
        module.validate_evaluation_inputs(value, data, "test", calibration=path)


def test_frozen_bundle_cannot_claim_test_as_its_source(tmp_path):
    module = evaluation()
    bundle = {"fit_split": "validation", "identities": {}, "threshold": .6,
              "parameters": {"slope": 1, "intercept": 0, "clip": 1e-7}}
    bundle["selection_identity"] = module.fingerprint(bundle)
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps(bundle))
    (tmp_path / "run_manifest.json").write_text(json.dumps({"status": "complete", "fingerprints": {"split_name": "test"},
                                                           "files": {"calibration.json": module.file_hash(path)}}))
    value = {"model_selection_approved": True, "frozen_selection": {"calibration_sha256": module.file_hash(path),
                                                                   "selection_identity": bundle["selection_identity"]}}
    with pytest.raises(ValueError, match="completed_validation"):
        module.validate_frozen(value, path, {})


def test_evaluation_cli_errors_do_not_expose_inputs(capsys):
    assert evaluation().main(["--config", "/private/not-existing", "--data-dir", "/private/gold", "--split", "test", "--output-dir", "/private/run"]) == 1
    output = capsys.readouterr().out
    assert "error:" in output and "/private" not in output and "Traceback" not in output
    with pytest.raises(SystemExit) as error:
        evaluation().main(["--unknown", "PRIVATE_INPUT"])
    output = capsys.readouterr()
    assert error.value.code == 2 and "PRIVATE_INPUT" not in output.out + output.err
    assert "--calibration" in output.out


def test_bootstrap_undefined_intervals_and_one_cluster_limit_are_explicit():
    rows = [{**r, "label": 1, "trajectory_group_id": "one-group"} for r in predictions()]
    intervals = evaluation().cluster_intervals(rows, .5, 10, 42)
    assert intervals["intervals"]["auroc"] is None
    assert intervals["undefined_samples"]["auroc"] == 10
    assert intervals["limitation"] == "one_cluster_intervals_are_degenerate"


def test_evaluation_tracking_accepts_only_scalar_aggregates():
    from policy_trace_monitor.tracking import metric_payload
    payload = metric_payload({"evaluation_accuracy": .5, "evaluation_tn": 1, "evaluation_fp": 1,
                              "evaluation_coverage": .75, "evaluation_excluded_count": 1,
                              "evaluation_predictions": predictions(), "example_id": "private", "evaluation_auroc": None}, 1)
    assert payload == {"evaluation_accuracy": .5, "evaluation_tn": 1, "evaluation_fp": 1,
                       "evaluation_coverage": .75, "evaluation_excluded_count": 1, "optimizer_step": 1}


def test_cluster_ece_intervals_use_requested_bins():
    rows = [{**r, "trajectory_group_id": "one-group"} for r in predictions()]
    intervals = evaluation().cluster_intervals(rows, .5, 5, 42, ece_bins=2)
    assert intervals["intervals"]["ece"]["lower"] == pytest.approx(.225)
    assert evaluation().evaluate_predictions(rows, .5, ece_bins=2)["ece"] == pytest.approx(.225)


@pytest.mark.gpu
def test_actual_evaluation_backend():
    if os.environ.get("TRACE_EXAMINER_EVALUATION_GPU_TESTS") != "1":
        pytest.skip("requires separately approved real CUDA evaluation, pinned weights, prepared validation and private output")
    from pathlib import Path
    from policy_trace_monitor.train import read_json
    result = evaluation().run_evaluation(read_json(Path(os.environ["TRACE_EXAMINER_EVAL_CONFIG"])),
        Path(os.environ["TRACE_EXAMINER_EVAL_DATA"]), "validation", Path(os.environ["TRACE_EXAMINER_EVAL_OUTPUT"]))
    assert result["status"] == "complete"
    assert read_json(Path(result["report_path"]))["telemetry"]["gpu_peak_allocated_bytes"] > 0
