"""Validate supplied human attestations and measure actual local tokenizer coverage."""
from collections import defaultdict
import hashlib
import json
import re
import sys

from .data import fingerprint
from .splits import LABELS

MAX_LENGTH = 2048


def _review_identity(evidence, records, revision, input_sha256):
    if (not isinstance(evidence, dict) or type(evidence.get("schema_version")) is not int or evidence["schema_version"] != 1
            or evidence.get("source_revision") != revision or evidence.get("input_sha256") != input_sha256
            or evidence.get("normalized_pairs_sha256") != fingerprint(records)):
        raise ValueError("review_source_identity_mismatch")
    review = evidence.get("review")
    if (not isinstance(review, dict) or review.get("status") != "reviewed"
            or any(not isinstance(review.get(key), str) or not review[key].strip() for key in ("approver", "basis"))):
        raise ValueError("explicit_human_review_required")


def validate_review_evidence(human, mapping, records, revision, input_sha256):
    """Attestations are validated for consistency, not authenticated as human actions."""
    summary = {"human_review": {"status": "pending", "reviewed_pairs": 0},
               "variant_grouping": "exact_action_summary_only"}
    if human is not None:
        _review_identity(human, records, revision, input_sha256)
        ids = human.get("reviewed_pair_ids")
        by_id = {r["example_id"]: r for r in records}
        if (not isinstance(ids, list) or any(not isinstance(i, str) for i in ids)
                or len(ids) != len(set(ids)) or not set(ids) <= by_id.keys() or len(ids) < 200):
            raise ValueError("human_review_requires_200_unique_source_pairs")
        strata = {(r["domain"], r["label"]) for r in records}
        if {(by_id[i]["domain"], by_id[i]["label"]) for i in ids} != strata:
            raise ValueError("human_review_domain_label_strata_missing")
        summary["human_review"] = {"status": "reviewed", "reviewed_pairs": len(ids),
                                   "review": human["review"], "reviewed_pair_ids": sorted(ids)}
    if mapping is None:
        return records, summary
    _review_identity(mapping, records, revision, input_sha256)
    exact = defaultdict(set)
    for record in records:
        exact[record["trajectory_group_id"]].add(record["example_id"])
    groups = mapping.get("groups")
    if not isinstance(groups, list):
        raise ValueError("complete_variant_mapping_required")
    mapped = {}
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("invalid_variant_mapping")
        key, ids, underlying = (group.get(k) for k in ("trajectory_group_id", "example_ids", "underlying_trajectory_id"))
        if (not isinstance(key, str) or key not in exact or key in mapped
                or not isinstance(ids, list) or any(not isinstance(i, str) for i in ids)
                or len(ids) != len(set(ids)) or set(ids) != exact[key]
                or not isinstance(underlying, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", underlying)):
            raise ValueError("ambiguous_or_unbound_variant_mapping")
        mapped[key] = underlying
    if mapped.keys() != exact.keys():
        raise ValueError("complete_variant_mapping_required")
    reviewed = [{**r, "exact_trajectory_group_id": r["trajectory_group_id"],
                 "underlying_trajectory_id": mapped[r["trajectory_group_id"]],
                 "trajectory_group_id": fingerprint(["reviewed_underlying_trajectory", mapped[r["trajectory_group_id"]]]),
                 "audit_flags": [flag for flag in r["audit_flags"] if flag != "unverified_trajectory_variants"]}
                for r in records]
    summary["variant_grouping"] = "reviewed_underlying_trajectory"
    summary["variant_review"] = mapping["review"]
    return reviewed, summary


def audit_token_lengths(records):
    from .prompts import encode_pair, load_tokenizer, MODEL_ID, MODEL_REVISION, PROMPT_FINGERPRINT
    try:
        tokenizer = load_tokenizer(local_files_only=True)
    except (ImportError, OSError):
        raise ValueError("cached_pinned_tokenizer_required") from None
    lengths, excluded = [], []
    for row in records:
        # Measure full completions; eligibility is decided afterwards, never by truncation.
        candidates = {label: len(encode_pair(tokenizer, {**row, "label": label}, sys.maxsize)["input_ids"])
                      for label in sorted(LABELS)}
        eligible = max(candidates.values()) <= MAX_LENGTH
        lengths.append({"example_id": row["example_id"], "candidate_lengths": candidates, "eligible": eligible})
        if not eligible:
            excluded.append(row["example_id"])
    percentiles = {}
    for label in sorted(LABELS):
        ordered = sorted(row["candidate_lengths"][label] for row in lengths)
        percentiles[label] = {name: ordered[round((len(ordered) - 1) * quantile)] if ordered else None
                              for name, quantile in (("p50", .5), ("p95", .95), ("p99", .99), ("max", 1))}
    return {"status": "measured_actual_pinned_tokenizer", "model_id": MODEL_ID, "model_revision": MODEL_REVISION,
            "prompt_fingerprint": PROMPT_FINGERPRINT, "max_length": MAX_LENGTH, "truncation": False,
            "total_pairs": len(records), "eligible_pairs": len(records) - len(excluded),
            "eligible_fraction": (len(records) - len(excluded)) / len(records) if records else None,
            "excluded_pairs": len(excluded), "excluded_pair_ids": excluded,
            "candidate_percentiles": percentiles, "percentile_method": "nearest index, round((n-1)*q)",
            "pair_lengths": lengths}


def preparation_readiness(config, config_dir, records, revision, input_sha256):
    evidence, hashes = {}, {}
    for key in ("human_audit_json", "variant_mapping_json"):
        name = config.get(key)
        if name is None:
            evidence[key] = None
            continue
        if not isinstance(name, str) or not name:
            raise ValueError("invalid_review_evidence_path")
        try:
            raw = (config_dir / name).read_bytes()
            evidence[key] = json.loads(raw)
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("review_evidence_unreadable") from None
        if not isinstance(evidence[key], dict):
            raise ValueError("invalid_review_evidence_structure")
        hashes[key] = hashlib.sha256(raw).hexdigest()
    reviewed, audit = validate_review_evidence(evidence["human_audit_json"], evidence["variant_mapping_json"],
                                             records, revision, input_sha256)
    enabled = config.get("tokenizer_audit", False)
    if type(enabled) is not bool:
        raise ValueError("tokenizer_audit_boolean_required")
    audit["token_lengths"] = audit_token_lengths(reviewed) if enabled else {"status": "pending_actual_pinned_tokenizer"}
    gates = [gate for gate, pending in (("human_stratified_review", evidence["human_audit_json"] is None),
             ("actual_tokenizer_length_audit", not enabled),
             ("underlying_trajectory_variant_mapping", evidence["variant_mapping_json"] is None)) if pending]
    return reviewed, audit, {"review_evidence_sha256": hashes, "pending_gates": gates, "training_ready": not gates,
                             "accepted_max_length": MAX_LENGTH if enabled else None,
                             "normalized_pairs_sha256": fingerprint(records)}


def identity_config_copies(config, config_dir, manifest):
    """Resolve identity in explicitly requested copies; preserve every approval setting."""
    names = config.get("identity_config_paths", [])
    if not isinstance(names, list) or any(not isinstance(name, str) or not name for name in names):
        raise ValueError("invalid_identity_config_paths")
    if names and not manifest["training_ready"]:
        raise ValueError("ready_dataset_required_for_config_copies")
    copies = {}
    for name in names:
        path = config_dir / name
        if path.name in copies:
            raise ValueError("duplicate_identity_config_name")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("identity_config_unreadable") from None
        if not isinstance(value, dict):
            raise ValueError("invalid_identity_config")
        from .prompts import MODEL_ID, MODEL_REVISION, PROMPT_VERSION, PROMPT_FINGERPRINT
        from .splits import track_targets
        copies[path.name] = {**value, "dataset_fingerprint": manifest["dataset_fingerprint"],
                             "track_id": manifest["track_id"],
                             "max_length": manifest["accepted_max_length"], "model_id": MODEL_ID,
                             "model_revision": MODEL_REVISION, "prompt_version": PROMPT_VERSION,
                             "prompt_fingerprint": PROMPT_FINGERPRINT}
        if "split_targets" in value:
            copies[path.name]["split_targets"] = track_targets(manifest["track_id"])
    return copies
