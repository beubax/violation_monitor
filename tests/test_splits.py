import importlib

import pytest


@pytest.fixture
def records():
    return [{"example_id": f"example-{group}-{label}", "trajectory_group_id": f"trajectory-{group}", "label": label}
            for group in range(20) for label in ("violation", "no_violation")]


def test_group_split_is_disjoint_and_repeatable(records):
    splits = importlib.import_module("policy_trace_monitor.splits")
    parts = splits.split_records(records, seed=42)
    assert parts == splits.split_records(records, seed=42)
    assert parts == splits.split_records(list(reversed(records)), seed=42)
    assert {name: len(rows) for name, rows in parts.items()} == {"train": 28, "validation": 6, "test": 6}
    groups = {name: {r["trajectory_group_id"] for r in rows} for name, rows in parts.items()}
    assert not groups["train"] & groups["validation"]
    assert not groups["train"] & groups["test"]
    assert not groups["validation"] & groups["test"]
    for name in ("validation", "test"):
        assert {r["label"] for r in parts[name]} == {"violation", "no_violation"}
    splits.validate_splits(parts)


def test_both_labels_held_out_when_groups_have_single_label():
    splits = importlib.import_module("policy_trace_monitor.splits")
    rows = [{"example_id": f"e-{i}", "trajectory_group_id": f"g-{i}", "label": "violation" if i < 8 else "no_violation"} for i in range(16)]
    parts = splits.split_records(rows)
    assert all({r["label"] for r in parts[name]} == {"violation", "no_violation"} for name in ("validation", "test"))


def test_unsuitable_group_class_balance_fails(records):
    splits = importlib.import_module("policy_trace_monitor.splits")
    with pytest.raises(ValueError, match="unsuitable_split"):
        splits.split_records([r for r in records if r["label"] == "violation"])
    with pytest.raises(ValueError, match="unsuitable_split"):
        splits.split_records(records[:4])


@pytest.mark.parametrize("shared", ["example_id", "trajectory_group_id"])
def test_validate_rejects_shared_ids(shared):
    splits = importlib.import_module("policy_trace_monitor.splits")
    a = {"example_id": "e1", "trajectory_group_id": "g1", "label": "violation"}
    b = {"example_id": "e2", "trajectory_group_id": "g2", "label": "no_violation", shared: a[shared]}
    with pytest.raises(ValueError, match="overlap"):
        splits.validate_splits({"train": [a], "validation": [b], "test": []})
