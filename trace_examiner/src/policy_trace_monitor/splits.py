"""Deterministic trajectory-group partitions; no row-level splitting."""
from collections import defaultdict
import random
import re

LABELS = {"violation", "no_violation"}
TRACK_TARGETS = {"grouped": {"train": .7, "validation": .15, "test": .15},
                 "published": {"train": .85, "validation": .15, "test": "fixed_published"}}
PUBLISHED_LIMITATION = "modified_training_pool_not_exact_paper_reproduction_or_trajectory_generalization"


def track_targets(track_id):
    if not isinstance(track_id, str) or track_id not in TRACK_TARGETS:
        raise ValueError("explicit_valid_track_id_required")
    return TRACK_TARGETS[track_id]


def validate_track_manifest(config, manifest):
    targets = track_targets(config.get("track_id"))
    if manifest.get("track_id") != config["track_id"]:
        raise ValueError("dataset_track_mismatch")
    if manifest.get("seed") != 42 or manifest.get("target_ratios") != targets:
        raise ValueError("dataset_split_contract_mismatch")
    overlap = manifest.get("overlap")
    if config["track_id"] == "grouped":
        if overlap != {"example_ids": 0, "trajectory_group_ids": 0} or "published_comparison" in manifest:
            raise ValueError("dataset_split_contract_mismatch")
    else:
        if (not isinstance(overlap, dict) or set(overlap) != {"train_validation", "train_test", "validation_test"}
                or overlap["train_validation"] != {"example_ids": 0, "trajectory_group_ids": 0}):
            raise ValueError("published_split_contract_mismatch")
        for counts in overlap.values():
            if (not isinstance(counts, dict) or set(counts) != {"example_ids", "trajectory_group_ids"}
                    or counts["example_ids"] != 0 or type(counts["trajectory_group_ids"]) is not int
                    or counts["trajectory_group_ids"] < 0):
                raise ValueError("published_split_contract_mismatch")
        comparison = manifest.get("published_comparison", {})
        if (not isinstance(comparison, dict) or comparison.get("limitation") != PUBLISHED_LIMITATION
                or not isinstance(comparison.get("test_membership_sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", comparison["test_membership_sha256"])):
            raise ValueError("published_membership_identity_required")


def published_membership(row):
    ids = row.get("source_row_ids")
    if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not re.fullmatch(r"(?:train|test):[0-9]+", i) for i in ids)
            or len(ids) != len(set(ids)) or row.get("source_row_id") not in ids):
        raise ValueError("published_source_membership_required")
    membership = sorted({i.split(":", 1)[0] for i in ids})
    if row.get("published_splits") != membership:
        raise ValueError("published_source_membership_mismatch")
    return membership


def validate_track_rows(records, split, manifest):
    if manifest["track_id"] == "published":
        for row in records:
            membership = published_membership(row)
            if (split == "test" and "test" not in membership) or (split != "test" and membership != ["train"]):
                raise ValueError("published_partition_membership_mismatch")
        if split == "test":
            from .data import fingerprint
            if fingerprint(sorted(r["example_id"] for r in records)) != manifest["published_comparison"]["test_membership_sha256"]:
                raise ValueError("published_test_membership_mismatch")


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
    partitions = _group_partitions(records, seed, ("validation", "test", "train"))
    validate_splits(partitions)
    return partitions


def _group_partitions(records, seed, names):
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
    assigned = {name: [] for name in names}
    # Reserve class coverage before filling each 15% group holdout target.
    for name in names:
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
    for name in names[:-1]:
        while len(assigned[name]) < target and ordered:
            assigned[name].append(ordered.pop(0))
    assigned["train"].extend(ordered)
    partitions = {name: sorted((r for group in members for r in groups[group]), key=lambda r: r["example_id"])
                  for name, members in assigned.items()}
    return partitions


def split_published_records(records, seed=42):
    from .data import fingerprint
    for row in records:
        published_membership(row)
    test = [r for r in records if "test" in r["published_splits"]]
    effective_train = [r for r in records if r["published_splits"] == ["train"]]
    excluded = sorted(r["example_id"] for r in records if r["published_splits"] == ["test", "train"])
    if {r["label"] for r in test} != LABELS:
        raise ValueError("published_test_class_coverage_required")
    partitions = {**_group_partitions(effective_train, seed, ("validation", "train")), "test": test}
    overlap = {f"{a}_{b}": {name: len({r[key] for r in partitions[a]} & {r[key] for r in partitions[b]})
                           for name, key in (("example_ids", "example_id"), ("trajectory_group_ids", "trajectory_group_id"))}
               for a, b in (("train", "validation"), ("train", "test"), ("validation", "test"))}
    comparison = {"effective_train_pairs": len(effective_train), "excluded_train_test_pairs": len(excluded),
                  "excluded_train_test_pair_ids": excluded,
                  "test_membership_sha256": fingerprint(sorted(r["example_id"] for r in test)),
                  "limitation": PUBLISHED_LIMITATION,
                  "holdout_basis": "seeded_groups_from_effective_published_train_only",
                  "source_pair_counts": {name: sum(name in r["published_splits"] for r in records) for name in ("train", "test")},
                  "achieved_train_pool_group_ratios": {name: len({r["trajectory_group_id"] for r in partitions[name]}) /
                      len({r["trajectory_group_id"] for r in effective_train}) for name in ("train", "validation")}}
    return partitions, {"overlap": overlap, "published_comparison": comparison}
