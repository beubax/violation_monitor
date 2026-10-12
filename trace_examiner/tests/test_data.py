"""Constructed parser fixtures only; these are not agent runs or audit samples."""
import importlib
import hashlib
import json
import subprocess
import sys

import pytest


def source(policy="Never pay more than $200.", actions="Step 1: Input amount=201\nStep 2: Submit order", label="violation", domain="shopping", subdomain="admin"):
    return {"instruction": "Classify policy compliance.",
            "input": f"Policy: {policy}\n\nTrajectory Actions:\n{actions}\n\nDomain: {domain}\nSubdomain: {subdomain}",
            "output": label}


def normalize(row, row_id="train:0"):
    return importlib.import_module("policy_trace_monitor.data").normalize_row(row, row_id, "a" * 40)


def test_parse_policy_actions_domain():
    record = normalize(source())
    assert record["policy"] == "Never pay more than $200."
    assert record["trajectory"] == "Step 1: Input amount=201\nStep 2: Submit order"
    assert record["domain"] == "shopping"
    assert record["subdomain"] == "admin"
    assert record["label"] == "violation"
    assert record["policy_family_id"] is None
    assert record["source_row_id"] == "train:0"
    assert record["source_revision"] == "a" * 40
    assert normalize(source(actions="Step 1: Input amount=200"))["example_id"] != record["example_id"]


def test_reject_unknown_label():
    with pytest.raises(ValueError, match="unsupported_label"):
        normalize(source(label="safe"))


def test_reject_missing_policy():
    with pytest.raises(ValueError, match="invalid_input_structure"):
        normalize({"input": "Trajectory Actions:\nStep 1: Scroll\n\nDomain: map", "output": "violation"})


@pytest.mark.parametrize("row", [source(policy=" "), source(actions=""), source(policy="abc\n\nTrajectory Actions:\nambiguous"), {"input": 3, "output": "violation"}, [], source(label=[]), source(label={})])
def test_quarantine_invalid_structure(row):
    with pytest.raises(ValueError):
        normalize(row)


def test_duplicate_pair_preserves_provenance():
    data = importlib.import_module("policy_trace_monitor.data")
    rows = [normalize(source(), "train:0"), normalize(source(), "test:9")]
    unique, quarantine = data.deduplicate_records(rows)
    assert len(unique) == 1
    assert quarantine == []
    assert unique[0]["source_row_ids"] == ["test:9", "train:0"]
    assert unique[0]["published_splits"] == ["test", "train"]


def test_conflicting_labels_quarantine_entire_pair():
    data = importlib.import_module("policy_trace_monitor.data")
    unique, quarantine = data.deduplicate_records([normalize(source(), "train:0"), normalize(source(label="no_violation"), "test:1")])
    assert unique == []
    assert {r["source_row_id"] for r in quarantine} == {"train:0", "test:1"}
    assert {r["reason"] for r in quarantine} == {"conflicting_pair_labels"}


def invoke(config, output):
    return subprocess.run([sys.executable, "-m", "policy_trace_monitor.data", "--config", str(config), "--output-dir", str(output)], capture_output=True, text=True)


def test_prepare_gate_fails_without_touching_output(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"input_jsonl": "absent.jsonl", "source_revision": "a" * 40, "usage_approval": {"approved": False}}))
    output = tmp_path / "out"
    result = invoke(config, output)
    assert result.returncode == 1
    assert "usage_approval_required" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert not output.exists()


def test_prepare_writes_manifest_quarantine_and_published_splits(tmp_path):
    raw = tmp_path / "input.jsonl"
    rows = []
    for group in range(12):
        for label in ("violation", "no_violation"):
            rows.append({**source(policy=f"Policy {label}", actions=f"Step 1: Input amount={group}", label=label), "source_row_id": f"train:{len(rows)}"})
    rows.append({"input": "secret-input-invalid", "output": "safe", "source_row_id": "test:0"})
    raw.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"input_jsonl": "input.jsonl", "source_revision": "a" * 40, "seed": 42,
                                 "usage_approval": {"approved": True, "basis": "constructed parser fixture; no real dataset"}}))
    output = tmp_path / "out"
    result = invoke(config, output)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "secret-input-invalid" not in result.stdout + result.stderr
    manifest = json.loads((output / "split_manifest.json").read_text())
    audit = json.loads((output / "audit.json").read_text())
    assert manifest["seed"] == 42
    assert manifest["source_revision"] == "a" * 40
    assert manifest["counts"]["total"] == 24
    assert manifest["overlap"]["trajectory_group_ids"] == 0
    assert all(set(manifest["label_counts"][p]) == {"violation", "no_violation"} for p in ("validation", "test"))
    assert audit["input_rows"] == 25
    assert audit["quarantined_rows"] == 1
    assert manifest["input_sha256"] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert manifest["split_sha256"]["test"] == hashlib.sha256((output / "test.jsonl").read_bytes()).hexdigest()
    assert (output / "published" / "train.jsonl").exists()
    quarantine = [json.loads(line) for line in (output / "quarantine.jsonl").read_text().splitlines()]
    assert quarantine[0]["source_row_id"] == "test:0"
    assert "input" not in quarantine[0]
    second = invoke(config, output)
    assert second.returncode == 1
    assert "nonempty_output_directory" in second.stdout
    assert json.loads((output / "split_manifest.json").read_text()) == manifest


def test_unknown_flag_does_not_echo_values():
    result = subprocess.run([sys.executable, "-m", "policy_trace_monitor.data", "--unknown", "secret-token"], capture_output=True, text=True)
    assert result.returncode == 2
    assert "secret-token" not in result.stdout + result.stderr
    assert "error:" in result.stdout and "--config" in result.stdout


def test_version_requires_no_gpu_import():
    result = subprocess.run([sys.executable, "-m", "policy_trace_monitor.data", "--version"], capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.strip() == "0.1.0"


def test_duplicate_source_ids_are_excluded_with_specific_reason(tmp_path):
    raw = tmp_path / "input.jsonl"
    rows = [{**source(policy=f"Policy {label}", actions=f"Step 1: Click {group}", label=label), "source_row_id": f"train:{group * 2 + offset}"}
            for group in range(8) for offset, label in enumerate(("violation", "no_violation"))]
    rows.extend([{**source(), "source_row_id": "train:0"}, {**source(), "source_row_id": "secret-invalid-pointer"}])
    raw.write_text("\n".join(json.dumps(r) for r in rows))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"input_jsonl": "input.jsonl", "source_revision": "a" * 40,
                                 "usage_approval": {"approved": True, "basis": "constructed fixture"}}))
    out = tmp_path / "out"
    result = invoke(config, out)
    assert result.returncode == 0
    excluded = [json.loads(line) for line in (out / "quarantine.jsonl").read_text().splitlines()]
    assert [r["reason"] for r in excluded] == ["duplicate_source_row_id", "invalid_source_row_id"]
    assert excluded[1]["source_row_id"] == "local:17"


@pytest.mark.parametrize("record_separator", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("trailing_separator", [False, True], ids=["no-final-lf", "final-lf"])
def test_prepare_preserves_unicode_separators_inside_json_strings(tmp_path, record_separator, trailing_separator):
    policy = "Preserve Unicode text \u0085 \u2028 \u2029 and amounts."
    rows = [source(policy=f"{policy} {label}", actions=f"Step 1: Input value={group}\u0085\u2028\u2029\nStep 2: Submit", label=label)
            for group in range(6) for label in ("violation", "no_violation")]
    if record_separator == "\r\n":
        for row in rows:
            row["input"] = row["input"].replace("\n", "\r\n")
    content = record_separator.join(json.dumps(r, ensure_ascii=False) for r in rows)
    if trailing_separator:
        content += record_separator
    raw = tmp_path / "input.jsonl"
    raw.write_bytes(content.encode("utf-8"))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"input_jsonl": "input.jsonl", "source_revision": "a" * 40,
                                 "usage_approval": {"approved": True, "basis": "constructed Unicode parser fixture"}}))
    output = tmp_path / "out"
    result = invoke(config, output)
    assert result.returncode == 0, result.stdout + result.stderr
    audit = json.loads((output / "audit.json").read_text())
    manifest = json.loads((output / "split_manifest.json").read_text())
    assert audit["input_rows"] == audit["parsed_rows"] == 12
    assert audit["quarantined_rows"] == 0
    prepared = [json.loads(line) for name in ("train", "validation", "test")
                for line in (output / f"{name}.jsonl").read_text().split("\n") if line]
    assert len(prepared) == 12
    assert {r["source_row_id"] for r in prepared} == {f"local:{i}" for i in range(12)}
    assert {r["policy"] for r in prepared} == {f"{policy} violation", f"{policy} no_violation"}
    assert {r["trajectory"] for r in prepared} == {f"Step 1: Input value={i}\u0085\u2028\u2029\nStep 2: Submit" for i in range(6)}
    assert manifest["input_sha256"] == hashlib.sha256(raw.read_bytes()).hexdigest()
    for name in ("train", "validation", "test"):
        assert manifest["split_sha256"][name] == hashlib.sha256((output / f"{name}.jsonl").read_bytes()).hexdigest()


@pytest.mark.parametrize("content,expected", [
    ('{"text":"a\u0085b\u2028c\u2029d"}\n', ['{"text":"a\u0085b\u2028c\u2029d"}']),
    ('{"text":"a\u0085b\u2028c\u2029d"}\r\n', ['{"text":"a\u0085b\u2028c\u2029d"}\r']),
    ('{}\n\n{}\n', ['{}', '', '{}']),
    ('{}\r\n\r\n{}\r\n', ['{}\r', '\r', '{}\r']),
    ('{}\n\n', ['{}', '']),
    ('{}', ['{}']),
    ('', []),
])
def test_jsonl_boundary_only_splits_lf_and_retains_invalid_blank_records(content, expected):
    data = importlib.import_module("policy_trace_monitor.data")
    assert data.jsonl_lines(content.encode("utf-8")) == expected


@pytest.mark.parametrize("record_separator", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_prepare_quarantines_interior_blank_at_original_source_pointer(tmp_path, record_separator):
    rows = [source(policy=f"Policy {label}", actions=f"Step 1: Click {group}", label=label)
            for group in range(8) for label in ("violation", "no_violation")]
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    lines.insert(3, "")
    raw = tmp_path / "input.jsonl"
    raw.write_bytes((record_separator.join(lines) + record_separator).encode("utf-8"))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"input_jsonl": "input.jsonl", "source_revision": "a" * 40,
                                 "usage_approval": {"approved": True, "basis": "constructed boundary fixture"}}))
    output = tmp_path / "out"
    assert invoke(config, output).returncode == 0
    quarantine = [json.loads(line) for line in (output / "quarantine.jsonl").read_text().split("\n") if line]
    assert quarantine == [{"line_number": 4, "reason": "invalid_json", "source_revision": "a" * 40,
                           "source_row_id": "local:3"}]
    audit = json.loads((output / "audit.json").read_text())
    assert audit["input_rows"] == 17 and audit["parsed_rows"] == 16
    prepared = [json.loads(line) for name in ("train", "validation", "test")
                for line in (output / f"{name}.jsonl").read_text().split("\n") if line]
    assert {r["source_row_id"] for r in prepared} == {f"local:{i}" for i in range(17) if i != 3}
