"""Constructed evidence contracts, never a human audit or experiment result."""
import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from policy_trace_monitor.data import fingerprint, normalize_row, prepare


def fixture_records():
    return [normalize_row({"input": f"Policy: Rule {label}\n\nTrajectory Actions:\nStep 1: Click {i}\n\nDomain: domain{i % 2}",
                           "output": label}, f"train:{i * 2 + j}", "a" * 40)
            for i in range(100) for j, label in enumerate(("violation", "no_violation"))]


def evidence(records):
    identity = {"schema_version": 1, "source_revision": "a" * 40, "input_sha256": "b" * 64,
                "normalized_pairs_sha256": fingerprint(records),
                "review": {"status": "reviewed", "approver": "constructed validator fixture",
                           "basis": "Artificial contract test; no human or source audit claimed"}}
    human = {**identity, "reviewed_pair_ids": [r["example_id"] for r in records]}
    groups = sorted({r["trajectory_group_id"] for r in records})
    mapping = {**identity, "groups": [{"trajectory_group_id": group,
              "example_ids": sorted(r["example_id"] for r in records if r["trajectory_group_id"] == group),
              "underlying_trajectory_id": f"constructed:{i // 2}"} for i, group in enumerate(groups)]}
    return human, mapping


def validate(human, mapping, records=None):
    from policy_trace_monitor.readiness import validate_review_evidence
    return validate_review_evidence(human, mapping, records or fixture_records(), "a" * 40, "b" * 64)


def test_reviews_bind_original_pairs_and_merge_variants():
    records = fixture_records()
    human, mapping = evidence(records)
    reviewed, summary = validate(human, mapping, records)
    assert len({r["trajectory_group_id"] for r in reviewed}) == 50
    assert {r["example_id"] for r in reviewed} == {r["example_id"] for r in records}
    assert len({r["trajectory_group_id"] for r in records}) == 100
    assert summary["human_review"]["reviewed_pairs"] == 200
    assert all("unverified_trajectory_variants" not in r["audit_flags"] for r in reviewed)


@pytest.mark.parametrize("fault", ["revision", "input", "normalized", "status", "approver", "basis", "duplicate", "unknown", "few", "stratum",
                                   "missing_group", "extra_group", "duplicate_group", "pair_binding", "underlying"])
def test_bad_review_evidence_rejected(fault):
    records = fixture_records()
    human, mapping = evidence(records)
    if fault in ("revision", "input", "normalized"):
        human[{"revision": "source_revision", "input": "input_sha256", "normalized": "normalized_pairs_sha256"}[fault]] = "f" * 64
    elif fault in ("status", "approver", "basis"):
        mapping["review"][fault] = "pending" if fault == "status" else ""
    elif fault == "duplicate":
        human["reviewed_pair_ids"][-1] = human["reviewed_pair_ids"][0]
    elif fault == "unknown":
        human["reviewed_pair_ids"][-1] = "unknown"
    elif fault == "few":
        human["reviewed_pair_ids"].pop()
    elif fault == "stratum":
        records += [normalize_row({"input": "Policy: Rule\n\nTrajectory Actions:\nStep 1: Special\n\nDomain: unseen",
                                  "output": "violation"}, "local:999", "a" * 40)]
        human["normalized_pairs_sha256"] = mapping["normalized_pairs_sha256"] = fingerprint(records)
    elif fault == "missing_group":
        mapping["groups"].pop()
    elif fault == "extra_group":
        mapping["groups"].append({"trajectory_group_id": "unknown", "example_ids": [], "underlying_trajectory_id": "new"})
    elif fault == "duplicate_group":
        mapping["groups"].append(copy.deepcopy(mapping["groups"][0]))
    elif fault == "pair_binding":
        mapping["groups"][0]["example_ids"].pop()
    else:
        mapping["groups"][0]["underlying_trajectory_id"] = " ambiguous "
    with pytest.raises(ValueError):
        validate(human, mapping, records)


def prepared_fixture(tmp_path, *, tokenizer=False):
    records = fixture_records()
    raw = tmp_path / "source.jsonl"
    raw.write_text("".join(json.dumps({"input": f"Policy: {r['policy']}\n\nTrajectory Actions:\n{r['trajectory']}\n\nDomain: {r['domain']}",
                                    "output": r["label"], "source_row_id": r["source_row_id"]}) + "\n" for r in records))
    # Preparation sorts canonical pairs during deduplication.
    records.sort(key=lambda r: r["example_id"])
    human, mapping = evidence(records)
    for value in (human, mapping):
        value["input_sha256"] = hashlib.sha256(raw.read_bytes()).hexdigest()
    for name, value in (("human.json", human), ("mapping.json", mapping)):
        (tmp_path / name).write_text(json.dumps(value))
    config = {"input_jsonl": "source.jsonl", "source_revision": "a" * 40,
              "usage_approval": {"approved": True, "basis": "constructed fixture only"},
              "human_audit_json": "human.json", "variant_mapping_json": "mapping.json",
              "tokenizer_audit": tokenizer}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    return path, config


def test_invalid_audit_fails_before_output_and_preserves_source(tmp_path):
    config_path, _ = prepared_fixture(tmp_path)
    raw_before = (tmp_path / "source.jsonl").read_bytes()
    human = json.loads((tmp_path / "human.json").read_text())
    human["reviewed_pair_ids"].pop()
    (tmp_path / "human.json").write_text(json.dumps(human))
    with pytest.raises(ValueError):
        prepare(config_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert (tmp_path / "source.jsonl").read_bytes() == raw_before


def test_mapped_groups_resplit_with_hashes_but_token_gate_stays_pending(tmp_path):
    config_path, _ = prepared_fixture(tmp_path)
    output = tmp_path / "out"
    result = prepare(config_path, output)
    manifest = json.loads((output / "split_manifest.json").read_text())
    assert result["training_ready"] is False
    assert manifest["pending_gates"] == ["actual_tokenizer_length_audit"]
    assert sum(manifest["group_counts"].values()) == 50
    for name in ("human_audit_json", "variant_mapping_json"):
        source = "human.json" if name == "human_audit_json" else "mapping.json"
        assert manifest["review_evidence_sha256"][name] == hashlib.sha256((tmp_path / source).read_bytes()).hexdigest()


def test_merges_cannot_bypass_split_class_coverage(tmp_path):
    config_path, _ = prepared_fixture(tmp_path)
    mapping = json.loads((tmp_path / "mapping.json").read_text())
    for entry in mapping["groups"]:
        entry["underlying_trajectory_id"] = "same"
    (tmp_path / "mapping.json").write_text(json.dumps(mapping))
    with pytest.raises(ValueError, match="unsuitable_split_class_coverage"):
        prepare(config_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_supplied_null_review_is_invalid_not_an_absent_gate(tmp_path):
    config_path, _ = prepared_fixture(tmp_path)
    (tmp_path / "human.json").write_text("null")
    with pytest.raises(ValueError):
        prepare(config_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("paths", [["missing.json"], [str(Path(__file__).parents[1] / "configs/train.json")]])
def test_identity_config_copies_require_ready_dataset_before_output(tmp_path, paths):
    config_path, config = prepared_fixture(tmp_path)
    config["identity_config_paths"] = paths
    config_path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="ready_dataset_required"):
        prepare(config_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_noncontract_seed_remains_inspectable_but_unready(tmp_path):
    config_path, config = prepared_fixture(tmp_path)
    config["seed"] = 17
    config_path.write_text(json.dumps(config))
    out = tmp_path / "out"
    prepare(config_path, out)
    assert "split_contract_seed" in json.loads((out / "split_manifest.json").read_text())["pending_gates"]


def test_actual_cached_tokenizer_completes_readiness_and_identity_copies(tmp_path):
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer; no replacement")
    config_path, config = prepared_fixture(tmp_path, tokenizer=True)
    templates = [Path(__file__).parents[1] / "configs" / name for name in ("train.json", "smoke.json", "main.json", "evaluate.json")]
    template = templates[0]
    config["identity_config_paths"] = [str(path) for path in templates]
    config_path.write_text(json.dumps(config))
    out = tmp_path / "out"
    assert prepare(config_path, out)["training_ready"] is True
    manifest = json.loads((out / "split_manifest.json").read_text())
    audit = json.loads((out / "audit.json").read_text())
    resolved = json.loads((out / "configs/train.json").read_text())
    assert manifest["pending_gates"] == []
    assert audit["token_lengths"]["eligible_pairs"] == 200
    assert set(audit["token_lengths"]["candidate_percentiles"]) == {"violation", "no_violation"}
    assert resolved["dataset_fingerprint"] == manifest["dataset_fingerprint"]
    assert resolved["max_length"] == manifest["accepted_max_length"] == 2048
    assert resolved["launch_approved"] is False
    assert resolved["tracking"] == json.loads(template.read_text())["tracking"]
    from policy_trace_monitor.train import validate_training_inputs
    for path in templates:
        copied = json.loads((out / "configs" / path.name).read_text())
        assert copied["dataset_fingerprint"] == manifest["dataset_fingerprint"]
        assert copied["tracking"] == json.loads(path.read_text())["tracking"]
        if path.name != "evaluate.json":
            rows, _ = validate_training_inputs(copied, out)
            assert sum(len(rows[split]) for split in rows) == manifest["counts"]["train"] + manifest["counts"]["validation"]


def test_actual_tokenizer_allows_training_without_human_or_variant_evidence(tmp_path):
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer; no replacement")
    config_path, config = prepared_fixture(tmp_path, tokenizer=True)
    config.pop("human_audit_json")
    config.pop("variant_mapping_json")
    config["identity_config_paths"] = [str(Path(__file__).parents[1] / "configs/smoke.json")]
    config_path.write_text(json.dumps(config))
    out = tmp_path / "out"
    assert prepare(config_path, out)["training_ready"] is True
    manifest = json.loads((out / "split_manifest.json").read_text())
    assert manifest["pending_gates"] == []
    assert manifest["grouping"] == "exact_action_summary_only"
    assert manifest["review_evidence_sha256"] == {}
    assert manifest["group_counts"] == {"train": 70, "validation": 15, "test": 15}
    from policy_trace_monitor.train import validate_training_inputs
    resolved = json.loads((out / "configs/smoke.json").read_text())
    rows, _ = validate_training_inputs(resolved, out)
    assert len(rows["train"]) == 140
    assert len(rows["validation"]) == 30


def test_actual_tokenizer_audits_overlength_without_truncation():
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer; no replacement")
    from policy_trace_monitor.readiness import audit_token_lengths
    row = fixture_records()[0]
    row["trajectory"] = "Click amount=200\n" * 2500
    audit = audit_token_lengths([row])
    assert audit["eligible_pairs"] == 0
    assert audit["excluded_pair_ids"] == [row["example_id"]]
    assert all(audit["candidate_percentiles"][label]["max"] > 2048 for label in ("violation", "no_violation"))


def test_actual_overlength_source_cannot_be_ready_or_emit_identity_copies(tmp_path):
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer; no replacement")
    config_path, config = prepared_fixture(tmp_path, tokenizer=True)
    raw = tmp_path / "source.jsonl"
    rows = [json.loads(line) for line in raw.read_text().split("\n") if line]
    for row in rows:
        row["input"] = row["input"].replace("\n\nDomain:", "\n" + "Click amount=200\n" * 350 + "\nDomain:")
    raw.write_text("".join(json.dumps(row) + "\n" for row in rows))
    records = sorted((normalize_row(row, row["source_row_id"], "a" * 40) for row in rows), key=lambda r: r["example_id"])
    human, mapping = evidence(records)
    for name, value in (("human.json", human), ("mapping.json", mapping)):
        value["input_sha256"] = hashlib.sha256(raw.read_bytes()).hexdigest()
        (tmp_path / name).write_text(json.dumps(value))
    out = tmp_path / "out"
    assert prepare(config_path, out)["training_ready"] is False
    assert "eligible_split_class_coverage" in json.loads((out / "split_manifest.json").read_text())["pending_gates"]
    config["identity_config_paths"] = [str(Path(__file__).parents[1] / "configs/main.json")]
    config_path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="ready_dataset_required"):
        prepare(config_path, tmp_path / "copies")
    assert not (tmp_path / "copies").exists()
