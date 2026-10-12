"""Offline PolicyGuardBench preparation from approved immutable JSONL inputs."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

from . import __version__
from .splits import LABELS, split_records, split_published_records, track_targets


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def normalize_row(row: dict, source_row_id: str, source_revision: str) -> dict:
    if not isinstance(row, dict):
        raise ValueError("invalid_row_type")
    if not isinstance(row.get("output"), str) or row["output"] not in LABELS:
        raise ValueError("unsupported_label")
    text = row.get("input")
    if not isinstance(text, str):
        raise ValueError("invalid_input_structure")
    # Only newline encoding changes; numbers, arguments, and whitespace survive.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.count("\n\nTrajectory Actions:\n") != 1 or text.count("\n\nDomain: ") != 1:
        raise ValueError("invalid_input_structure")
    match = re.fullmatch(r"Policy: (.*?)\n\nTrajectory Actions:\n(.*?)\n\nDomain: ([^\n]+)(?:\nSubdomain: ([^\n]+))?\n?", text, re.DOTALL)
    if not match:
        raise ValueError("invalid_input_structure")
    policy, trajectory, domain, subdomain = match.groups()
    if not policy.strip() or not trajectory.strip() or not domain.strip():
        raise ValueError("empty_required_text")
    if not isinstance(source_row_id, str) or not source_row_id or not isinstance(source_revision, str) or not source_revision:
        raise ValueError("invalid_provenance")
    source_split = source_row_id.split(":", 1)[0]
    return {
        "example_id": fingerprint([policy, trajectory, domain, subdomain]),
        "policy": policy, "trajectory": trajectory, "domain": domain, "subdomain": subdomain,
        "label": row["output"], "trajectory_group_id": fingerprint(trajectory),
        "policy_family_id": None, "source_revision": source_revision, "source_row_id": source_row_id,
        "source_row_ids": [source_row_id], "published_splits": [source_split] if source_split in ("train", "test") else [],
        "audit_flags": ["action_summary_only", "unverified_trajectory_variants", "policy_family_unresolved"],
    }


def deduplicate_records(records: list[dict]) -> tuple[list[dict], list[dict]]:
    pairs = defaultdict(list)
    for record in records:
        pairs[record["example_id"]].append(record)
    unique, quarantine = [], []
    for example_id in sorted(pairs):
        copies = sorted(pairs[example_id], key=lambda r: r["source_row_id"])
        if len({r["label"] for r in copies}) != 1:
            quarantine.extend({"source_row_id": r["source_row_id"], "source_revision": r["source_revision"],
                               "example_id": example_id, "reason": "conflicting_pair_labels"} for r in copies)
            continue
        record = dict(copies[0])
        record["source_row_ids"] = sorted({row_id for r in copies for row_id in r["source_row_ids"]})
        record["published_splits"] = sorted({split for r in copies for split in r["published_splits"]})
        unique.append(record)
    return unique, quarantine


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_jsonl(path: Path, records: list[dict]) -> str:
    content = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
    path.write_text(content, encoding="utf-8")
    return hashlib.sha256(content.encode()).hexdigest()


def jsonl_lines(raw: bytes) -> list[str]:
    """LF delimits records; Unicode separators inside JSON strings remain evidence."""
    lines = raw.decode("utf-8").split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def prepare(config_path: Path, output_dir: Path) -> dict:
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid_config_file") from None
    if not isinstance(config, dict):
        raise ValueError("invalid_config_structure")
    track_id = config.get("track_id", "grouped")
    targets = track_targets(track_id)
    approval = config.get("usage_approval")
    if not isinstance(approval, dict) or approval.get("approved") is not True or not isinstance(approval.get("basis"), str) or not approval["basis"].strip():
        raise ValueError("usage_approval_required")
    revision = config.get("source_revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("immutable_source_revision_required")
    seed = config.get("seed", 42)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("invalid_split_seed")
    input_name = config.get("input_jsonl")
    if not isinstance(input_name, str) or not input_name:
        raise ValueError("input_jsonl_required")
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise ValueError("nonempty_output_directory")
    input_path = config_path.parent / input_name
    try:
        raw = input_path.read_bytes()
        lines = jsonl_lines(raw)
    except (OSError, UnicodeError):
        raise ValueError("input_file_unreadable") from None
    records, quarantine = [], []
    seen_source_ids = set()
    for number, line in enumerate(lines):
        source_row_id = f"local:{number}"
        try:
            row = json.loads(line)
            if isinstance(row, dict) and "source_row_id" in row:
                source_row_id = row["source_row_id"]
            if track_id == "published" and (not isinstance(source_row_id, str)
                    or not re.fullmatch(r"(?:train|test):[0-9]+", source_row_id) or source_row_id in seen_source_ids):
                raise ValueError("published_source_membership_required")
            if not isinstance(source_row_id, str) or not re.fullmatch(r"(?:train|test|local):[0-9]+", source_row_id):
                raise ValueError("invalid_source_row_id")
            if source_row_id in seen_source_ids:
                raise ValueError("duplicate_source_row_id")
            seen_source_ids.add(source_row_id)
            records.append(normalize_row(row, source_row_id, revision))
        except ValueError as error:
            if str(error) == "published_source_membership_required":
                raise
            # Raw input stays immutable; exclusions carry pointers, never trace text.
            reason = "invalid_json" if isinstance(error, json.JSONDecodeError) else str(error)
            valid_id = isinstance(source_row_id, str) and re.fullmatch(r"(?:train|test|local):[0-9]+", source_row_id)
            quarantine.append({"source_row_id": source_row_id if valid_id else f"local:{number}",
                               "source_revision": revision, "reason": reason, "line_number": number + 1})
    unique, conflicts = deduplicate_records(records)
    quarantine.extend(conflicts)
    from .readiness import identity_config_copies, preparation_readiness
    input_sha256 = hashlib.sha256(raw).hexdigest()
    unique, readiness_audit, readiness = preparation_readiness(config, config_path.parent, unique, revision, input_sha256)
    if seed != 42:
        readiness["pending_gates"].append("split_contract_seed")
        readiness["training_ready"] = False
    track_metadata = {"overlap": {"example_ids": 0, "trajectory_group_ids": 0}}
    if track_id == "published":
        partitions, track_metadata = split_published_records(unique, seed)
    else:
        partitions = split_records(unique, seed)
    if readiness["accepted_max_length"] is not None:
        lengths = readiness_audit["token_lengths"]
        eligible = {row["example_id"] for row in lengths["pair_lengths"] if row["eligible"]}
        lengths["split_coverage"] = {
            name: {"total_pairs": len(rows), "eligible_pairs": sum(r["example_id"] in eligible for r in rows),
                   "eligible_label_counts": dict(Counter(r["label"] for r in rows if r["example_id"] in eligible)),
                   "excluded_pair_ids": [r["example_id"] for r in rows if r["example_id"] not in eligible]}
            for name, rows in partitions.items()}
        if any(set(coverage["eligible_label_counts"]) != LABELS for coverage in lengths["split_coverage"].values()):
            readiness["pending_gates"].append("eligible_split_class_coverage")
            readiness["training_ready"] = False
    dataset_fingerprint = fingerprint({"track_id": track_id, "records": unique})
    identity_manifest = {**readiness, "track_id": track_id, "dataset_fingerprint": dataset_fingerprint}
    config_copies = identity_config_copies(config, config_path.parent, identity_manifest)
    output_dir.mkdir(parents=True, exist_ok=True)
    split_hashes = {name: write_jsonl(output_dir / f"{name}.jsonl", rows) for name, rows in partitions.items()}
    quarantine_hash = write_jsonl(output_dir / "quarantine.jsonl", quarantine)
    published = output_dir / "published"
    published.mkdir()
    published_counts, published_hashes = {}, {}
    conflict_ids = {q["example_id"] for q in conflicts}
    for name in ("train", "test"):
        rows = [r for r in records if name in r["published_splits"] and r["example_id"] not in conflict_ids]
        published_hashes[name] = write_jsonl(published / f"{name}.jsonl", rows)
        published_counts[name] = len(rows)
    audit = {"track_id": track_id, "input_rows": len(lines), "parsed_rows": len(records), "prepared_pairs": len(unique),
             "quarantined_rows": len(quarantine), "duplicate_rows": len(records) - len(unique) - len(conflicts),
             "quarantine_reasons": dict(Counter(q["reason"] for q in quarantine)),
             "domains": dict(Counter(r["domain"] for r in unique)), "labels": dict(Counter(r["label"] for r in unique)),
             "trajectory_groups": len({r["trajectory_group_id"] for r in unique}),
             "policy_family_grouping": "unresolved", **readiness_audit}
    manifest = {"schema_version": 1, "track_id": track_id, "source_revision": revision, "seed": seed,
                "input_sha256": input_sha256, "config_sha256": fingerprint(config),
                "dataset_fingerprint": dataset_fingerprint,
                "split_sha256": split_hashes, "quarantine_sha256": quarantine_hash,
                "counts": {**{name: len(rows) for name, rows in partitions.items()}, "total": len(unique)},
                "label_counts": {name: dict(Counter(r["label"] for r in rows)) for name, rows in partitions.items()},
                "group_counts": {name: len({r["trajectory_group_id"] for r in rows}) for name, rows in partitions.items()},
                "target_ratios": targets,
                "grouping": audit["variant_grouping"],
                **track_metadata, "exclusions": len(quarantine),
                "published_split_counts": published_counts, "published_split_sha256": published_hashes, "usage_approval": approval,
                **readiness}
    if config_copies:
        (output_dir / "configs").mkdir()
        for name, value in config_copies.items():
            write_json(output_dir / "configs" / name, value)
    write_json(output_dir / "audit.json", audit)
    write_json(output_dir / "split_manifest.json", manifest)
    return {"status": "prepared", "records": len(unique), "quarantined": len(quarantine), "training_ready": manifest["training_ready"]}


def emit(fields: dict) -> None:
    # Flat TOON scalars: JSON quotes avoid delimiters/control characters in strings.
    for name, value in fields.items():
        print(f"{name}: {json.dumps(value, ensure_ascii=False)}")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        emit({"error": "invalid_arguments", "help": "python -m policy_trace_monitor.data --config PATH --output-dir PATH; valid flags: --config --output-dir --help -v -V --version"})
        raise SystemExit(2)


def main(argv=None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("-v", "-V", "--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare(args.config, args.output_dir)
    except ValueError as error:
        emit({"error": str(error), "help": "Check the preparation config and recorded usage approval; use a new empty output directory."})
        return 1
    except (OSError, TypeError, KeyError):
        emit({"error": "preparation_failed", "help": "Check local file permissions and input schema; use a new empty output directory."})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
