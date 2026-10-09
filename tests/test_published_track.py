"""Constructed source/evidence contracts; actual cached tokenizer, never model substitutes."""
import copy
import hashlib
import json
import os

import pytest

from policy_trace_monitor.data import deduplicate_records, fingerprint, normalize_row, prepare
from test_readiness import evidence, prepared_fixture
from test_job_bundle import launcher, ROOT


def published_fixture(tmp_path, *, tokenizer=False):
    path, config = prepared_fixture(tmp_path, tokenizer=tokenizer)
    source = tmp_path / "source.jsonl"
    rows = [json.loads(line) for line in source.read_text().splitlines()]
    # Exact train/test duplicates, plus distinct pairs sharing underlying groups.
    rows += [{**row, "source_row_id": f"test:{i}"} for i, row in enumerate(rows[:20])]
    rows += [{**row, "input": row["input"].replace("Policy: Rule", "Policy: Other rule"),
              "source_row_id": f"test:{i + 20}"} for i, row in enumerate(rows[20:40])]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    unique, _ = deduplicate_records([normalize_row(row, row["source_row_id"], "a" * 40) for row in rows])
    human, mapping = evidence(unique)
    for name, value in (("human.json", human), ("mapping.json", mapping)):
        value["input_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
        (tmp_path / name).write_text(json.dumps(value))
    config["track_id"] = "published"
    path.write_text(json.dumps(config))
    return path, config


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_published_holds_out_only_effective_train_groups_and_retains_exports(tmp_path):
    path, config = published_fixture(tmp_path)
    before = (tmp_path / "source.jsonl").read_bytes()
    out = tmp_path / "out"
    prepare(path, out)
    manifest = json.loads((out / "split_manifest.json").read_text())
    parts = {name: read_rows(out / f"{name}.jsonl") for name in ("train", "validation", "test")}
    assert manifest["track_id"] == "published"
    assert manifest["training_ready"] is False
    assert manifest["pending_gates"] == ["actual_tokenizer_length_audit"]
    assert len(parts["train"]) + len(parts["validation"]) == 180
    assert len(parts["test"]) == 40
    assert len(read_rows(out / "published/train.jsonl")) == 200
    assert len(read_rows(out / "published/test.jsonl")) == 40
    assert manifest["published_comparison"]["excluded_train_test_pairs"] == 20
    assert len(manifest["published_comparison"]["excluded_train_test_pair_ids"]) == 20
    assert manifest["published_comparison"]["limitation"] == "modified_training_pool_not_exact_paper_reproduction_or_trajectory_generalization"
    assert {r["example_id"] for r in parts["test"]} == {r["example_id"] for r in read_rows(out / "published/test.jsonl")}
    assert {r["example_id"] for r in parts["test"]}.isdisjoint(r["example_id"] for r in parts["train"] + parts["validation"])
    assert {r["trajectory_group_id"] for r in parts["train"]}.isdisjoint(r["trajectory_group_id"] for r in parts["validation"])
    assert any(manifest["overlap"][pair]["trajectory_group_ids"] > 0 for pair in ("train_test", "validation_test"))
    assert all(r["published_splits"] == ["train"] for r in parts["train"] + parts["validation"])
    assert (tmp_path / "source.jsonl").read_bytes() == before
    prepare(path, tmp_path / "repeat")
    assert (out / "split_manifest.json").read_bytes() == (tmp_path / "repeat/split_manifest.json").read_bytes()


@pytest.mark.parametrize("fault", ["missing", "local", "invalid", "duplicate", "no_test", "one_group"])
def test_published_rejects_unbound_membership_and_insufficient_groups(tmp_path, fault):
    path, config = published_fixture(tmp_path)
    config.update(human_audit_json=None, variant_mapping_json=None)
    rows = read_rows(tmp_path / "source.jsonl")
    if fault == "missing":
        rows[0].pop("source_row_id")
    elif fault == "local":
        rows[0]["source_row_id"] = "local:0"
    elif fault == "invalid":
        rows[0]["source_row_id"] = "train:not-an-index"
    elif fault == "duplicate":
        rows[0]["source_row_id"] = rows[1]["source_row_id"]
    elif fault == "no_test":
        rows = [row for row in rows if row["source_row_id"].startswith("train:")]
    else:
        rows = rows[:2] + rows[200:202]
    (tmp_path / "source.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="published|unsuitable_split"):
        prepare(path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_both_tracks_flow_through_actual_tokenizer_train_eval_and_scoped_upload(tmp_path):
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer; no replacement")
    from policy_trace_monitor.train import validate_training_inputs, file_hash
    from policy_trace_monitor.evaluate import validate_evaluation_inputs, select_validation, selection_identity
    path, config = published_fixture(tmp_path, tokenizer=True)
    config["identity_config_paths"] = [str(ROOT / "configs" / name) for name in ("main.json", "evaluate.json")]
    identities, frozen = {}, {}
    for track in ("grouped", "published"):
        config["track_id"] = track
        path.write_text(json.dumps(config))
        out = tmp_path / track
        assert prepare(path, out)["training_ready"] is True
        manifest = json.loads((out / "split_manifest.json").read_text())
        train = json.loads((out / "configs/main.json").read_text())
        evaluation = json.loads((out / "configs/evaluate.json").read_text())
        evaluation["experiment_id"] = "constructed-contract"
        assert train["track_id"] == evaluation["track_id"] == manifest["track_id"] == track
        assert train["launch_approved"] is False and evaluation["model_selection_approved"] is False
        assert train["tracking"]["private_project_approved"] is False
        test_ids = {r["example_id"] for r in read_rows(out / "test.jsonl")}
        test_bytes = (out / "test.jsonl").read_bytes()
        # These ordinary validators/upload selectors must work without any test rows mounted.
        (out / "test.jsonl").unlink()
        (out / "test.jsonl").symlink_to(tmp_path / "never-readable-test")
        rows, training_identity = validate_training_inputs(train, out)
        validation, eval_identity, _, _ = validate_evaluation_inputs(evaluation, out, "validation")
        assert training_identity["track_id"] == eval_identity["track_id"] == track
        assert training_identity["split_train"] == eval_identity["split_train"]
        assert [p.name for p in launcher().training_upload_files(train, out, True)] == ["train.jsonl", "validation.jsonl", "split_manifest.json"]
        assert [p.name for p in launcher().evaluation_upload_files(evaluation, out, "validation", True)] == ["validation.jsonl", "split_manifest.json"]
        assert test_ids.isdisjoint(r["example_id"] for r in validation + rows["train"])
        # Pure selection math over the actual prepared IDs, not model observations.
        selection = select_validation([{**r, "label": int(r["label"] == "violation"), "score": 0.,
                                        "probability_violation": .5} for r in validation], evaluation)
        assert test_ids.isdisjoint(selection["calibration_ids"] + selection["threshold_ids"])
        bundle = {**selection, "fit_split": "validation", "identities": selection_identity(
            evaluation, manifest, None, manifest_sha256=eval_identity["manifest"])}
        bundle["selection_identity"] = fingerprint(bundle)
        previous = tmp_path / f"{track}-validation-math-contract"
        previous.mkdir()
        calibration = previous / "calibration.json"
        calibration.write_text(json.dumps(bundle))
        (previous / "run_manifest.json").write_text(json.dumps({"status": "complete", "fingerprints": eval_identity,
            "files": {"calibration.json": file_hash(calibration)}}))
        evaluation.update(model_selection_approved=True, frozen_selection={
            "calibration_sha256": file_hash(calibration), "selection_identity": bundle["selection_identity"]})
        (out / "test.jsonl").unlink()
        (out / "test.jsonl").write_bytes(test_bytes)
        assert {r["example_id"] for r in validate_evaluation_inputs(evaluation, out, "test", calibration=calibration)[0]} == test_ids
        (out / "test.jsonl").unlink()
        (out / "test.jsonl").symlink_to(tmp_path / "never-readable-test")
        frozen[track] = evaluation, out, calibration
        for validator, settings, args in ((validate_training_inputs, train, ()), (validate_evaluation_inputs, evaluation, ("validation",))):
            wrong = {**settings, "track_id": "published" if track == "grouped" else "grouped"}
            with pytest.raises(ValueError, match="track|split_contract|training_setting"):
                validator(wrong, out, *args)
        identities[track] = training_identity, eval_identity
    for key in ("dataset", "manifest", "split_train", "validation", "split_test"):
        assert identities["grouped"][1][key] != identities["published"][1][key]
    evaluation, out, _ = frozen["published"]
    evaluation["frozen_selection"] = frozen["grouped"][0]["frozen_selection"]
    with pytest.raises(ValueError, match="frozen_selection_identity_mismatch"):
        validate_evaluation_inputs(evaluation, out, "test", calibration=frozen["grouped"][2])


@pytest.mark.parametrize("fault", ["missing_track", "unknown_track", "grouped_overlap", "published_spoof"])
def test_both_consumers_reject_ambiguous_or_spoofed_track_manifests(tmp_path, fault):
    from test_train import prepared, config as train_config
    from test_evaluate import config as eval_config
    from policy_trace_monitor.train import validate_training_inputs
    from policy_trace_monitor.evaluate import validate_evaluation_inputs
    train, evaluation = train_config(), eval_config()
    out = tmp_path / "out"
    manifest = prepared(out, train)
    if fault == "missing_track":
        manifest.pop("track_id")
    elif fault == "unknown_track":
        train["track_id"] = evaluation["track_id"] = manifest["track_id"] = "unknown"
    elif fault == "grouped_overlap":
        manifest["overlap"]["trajectory_group_ids"] = 1
    else:
        manifest["published_comparison"] = {"limitation": "cannot_disguise_as_grouped"}
    (out / "split_manifest.json").write_text(json.dumps(manifest))
    for validator, settings, args in ((validate_training_inputs, train, ()), (validate_evaluation_inputs, evaluation, ("validation",))):
        with pytest.raises(ValueError, match="track|split_contract"):
            validator(settings, out, *args)


def test_published_consumers_enforce_partition_membership_and_exact_pair_exclusion(tmp_path):
    from policy_trace_monitor.splits import validate_track_manifest, validate_track_rows
    path, config = published_fixture(tmp_path)
    out = tmp_path / "out"
    prepare(path, out)
    manifest = json.loads((out / "split_manifest.json").read_text())
    validate_track_manifest(config, manifest)
    for split in ("train", "validation"):
        with pytest.raises(ValueError, match="partition_membership"):
            validate_track_rows(read_rows(out / "test.jsonl"), split, manifest)
    with pytest.raises(ValueError, match="test_membership"):
        validate_track_rows(read_rows(out / "test.jsonl")[1:], "test", manifest)
    wrong = copy.deepcopy(manifest)
    wrong["overlap"]["train_validation"]["trajectory_group_ids"] = 1
    with pytest.raises(ValueError, match="split_contract"):
        validate_track_manifest(config, wrong)
    wrong = copy.deepcopy(manifest)
    wrong["overlap"]["train_test"]["example_ids"] = 1
    with pytest.raises(ValueError, match="split_contract"):
        validate_track_manifest(config, wrong)
