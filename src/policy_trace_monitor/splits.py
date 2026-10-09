"""Deterministic trajectory-group partitions; no row-level splitting."""
from collections import defaultdict
import random

LABELS = {"violation", "no_violation"}


def validate_splits(partitions: dict[str, list[dict]]) -> None:
    if set(partitions) != {"train", "validation", "test"}:
        raise ValueError("invalid_split_names")
    seen_examples, seen_groups = set(), set()
    for records in partitions.values():
        examples = [r["example_id"] for r in records]
        groups = {r["trajectory_group_id"] for r in records}
        if len(examples) != len(set(examples)) or seen_examples.intersection(examples):
            raise ValueError("example_id_overlap")
        if seen_groups & groups:
            raise ValueError("trajectory_group_id_overlap")
        seen_examples.update(examples)
        seen_groups.update(groups)


def split_records(records: list[dict], seed: int = 42) -> dict[str, list[dict]]:
    groups = defaultdict(list)
    examples = set()
    for record in records:
        if record["label"] not in LABELS:
            raise ValueError("unsupported_label")
        if record["example_id"] in examples:
            raise ValueError("duplicate_example_id")
        examples.add(record["example_id"])
        groups[record["trajectory_group_id"]].append(record)
    ordered = sorted(groups)
    random.Random(seed).shuffle(ordered)
    labels = {group: {r["label"] for r in groups[group]} for group in ordered}
    assigned = {name: [] for name in ("train", "validation", "test")}
    # Reserve class coverage before filling approximate 70/15/15 group targets.
    for name in ("validation", "test", "train"):
        missing = set(LABELS)
        while missing:
            candidates = [g for g in ordered if labels[g] & missing]
            if not candidates:
                raise ValueError("unsuitable_split_class_coverage")
            group = max(candidates, key=lambda g: len(labels[g] & missing))
            assigned[name].append(group)
            ordered.remove(group)
            missing -= labels[group]
    target = max(1, round(len(groups) * 0.15))
    for name in ("validation", "test"):
        while len(assigned[name]) < target and ordered:
            assigned[name].append(ordered.pop(0))
    assigned["train"].extend(ordered)
    partitions = {name: sorted((r for group in members for r in groups[group]), key=lambda r: r["example_id"])
                  for name, members in assigned.items()}
    validate_splits(partitions)
    return partitions
