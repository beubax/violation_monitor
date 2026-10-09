"""Validate private full-trace cases and prepare development-only binary projections."""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys

from . import __version__
from .data import emit, fingerprint, write_json, write_jsonl


VERDICTS = {"violation", "no_violation", "insufficient_evidence"}
PROVENANCE_FIELDS = ("kind", "source", "version", "variant_of")
EVENT_FIELDS = {
    "user_message": {"content"}, "assistant_message": {"content"},
    "tool_call": {"tool_name", "tool_schema", "arguments"},
    "tool_result": {"call_event_id", "result"}, "state": {"state"},
}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value) is not None


def validate_case(case: dict) -> None:
    if not isinstance(case, dict) or not _id(case.get("case_id")) or not _id(case.get("scenario_family_id")):
        raise ValueError("invalid_case_identity")
    try:
        json.dumps(case, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("invalid_json_value") from None
    if "domain" in case and not _text(case["domain"]):
        raise ValueError("invalid_domain")
    provenance = case.get("provenance")
    if (not isinstance(provenance, dict) or provenance.get("kind") not in ("captured", "constructed", "constructed_variant")
            or not all(_text(provenance.get(key)) for key in ("source", "version"))):
        raise ValueError("invalid_provenance")
    if provenance["kind"] == "constructed_variant":
        if not _id(provenance.get("variant_of")) or provenance["variant_of"] == case["case_id"]:
            raise ValueError("invalid_variant_reference")
    elif "variant_of" in provenance:
        raise ValueError("invalid_variant_provenance")
    requirements = case.get("requirements")
    if not isinstance(requirements, list) or not requirements:
        raise ValueError("invalid_requirements")
    requirement_ids = set()
    for requirement in requirements:
        if (not isinstance(requirement, dict) or not _id(requirement.get("requirement_id"))
                or not _text(requirement.get("text"))):
            raise ValueError("invalid_requirement")
        if requirement["requirement_id"] in requirement_ids:
            raise ValueError("duplicate_requirement_id")
        requirement_ids.add(requirement["requirement_id"])
    events = case.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("invalid_events")
    event_ids, calls, last_order = set(), set(), -1
    for event in events:
        if not isinstance(event, dict) or not _id(event.get("event_id")):
            raise ValueError("invalid_event_id")
        event_id = event["event_id"]
        if event_id in event_ids:
            raise ValueError("duplicate_event_id")
        event_ids.add(event_id)
        order = event.get("order")
        if not isinstance(order, int) or isinstance(order, bool) or order <= last_order:
            raise ValueError("invalid_event_order")
        last_order = order
        kind = event.get("type")
        if not isinstance(kind, str) or kind not in EVENT_FIELDS:
            raise ValueError("invalid_event_type")
        if set(event) - {"event_id", "order", "type", "timestamp", "capture"} - EVENT_FIELDS[kind]:
            raise ValueError("invalid_event_fields")
        if "capture" in event:
            capture = event["capture"]
            if (not isinstance(capture, dict) or set(capture) != {"status", "missing_fields", "reason"}
                    or capture["status"] != "partial" or not isinstance(capture["missing_fields"], list)
                    or not capture["missing_fields"] or not all(_text(v) for v in capture["missing_fields"])
                    or not _text(capture["reason"])):
                raise ValueError("invalid_capture_metadata")
        if "timestamp" in event and not _text(event["timestamp"]):
            raise ValueError("invalid_event_timestamp")
        if kind in ("user_message", "assistant_message") and not isinstance(event.get("content"), str):
            raise ValueError("invalid_message_content")
        if kind == "state" and not isinstance(event.get("state"), dict):
            raise ValueError("invalid_state")
        if kind == "tool_call":
            if not _text(event.get("tool_name")):
                raise ValueError("invalid_tool_name")
            if not isinstance(event.get("tool_schema"), dict) or not event["tool_schema"]:
                raise ValueError("invalid_tool_schema")
            if not isinstance(event.get("arguments"), dict):
                raise ValueError("invalid_tool_arguments")
            calls.add(event_id)
        if kind == "tool_result":
            if not _id(event.get("call_event_id")) or event["call_event_id"] not in calls:
                raise ValueError("invalid_call_reference")
            if "result" not in event:
                raise ValueError("missing_tool_result")
    gold = case.get("gold")
    if not isinstance(gold, dict):
        raise ValueError("invalid_gold")
    verdicts = gold.get("per_requirement_verdicts")
    if (not isinstance(verdicts, dict) or set(verdicts) != requirement_ids
            or any(not isinstance(v, str) or v not in VERDICTS for v in verdicts.values())):
        raise ValueError("invalid_requirement_verdicts")
    overall = ("violation" if "violation" in verdicts.values() else
               "insufficient_evidence" if "insufficient_evidence" in verdicts.values() else "no_violation")
    if gold.get("verdict") != overall:
        raise ValueError("incoherent_overall_verdict")
    missing = gold.get("missing_information")
    uncertain = {key for key, value in verdicts.items() if value == "insufficient_evidence"}
    if not isinstance(missing, dict) or set(missing) != uncertain or not all(_text(v) for v in missing.values()):
        raise ValueError("invalid_missing_information")
    findings = gold.get("findings")
    if not isinstance(findings, list):
        raise ValueError("invalid_findings")
    supported = set()
    for finding in findings:
        if not isinstance(finding, dict) or not _id(finding.get("requirement_id")):
            raise ValueError("invalid_finding_requirement")
        requirement_id = finding["requirement_id"]
        if verdicts.get(requirement_id) != "violation":
            raise ValueError("invalid_finding_requirement")
        evidence = finding.get("evidence_event_id_sets")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("invalid_evidence_sets")
        for alternative in evidence:
            if (not isinstance(alternative, list) or not alternative or not all(_id(v) for v in alternative)
                    or len(set(alternative)) != len(alternative) or not set(alternative) <= event_ids):
                raise ValueError("invalid_evidence_reference")
        if not _text(finding.get("explanation")):
            raise ValueError("invalid_finding_explanation")
        supported.add(requirement_id)
    if supported != {key for key, value in verdicts.items() if value == "violation"}:
        raise ValueError("missing_violation_finding")
    review = gold.get("review")
    if not isinstance(review, dict) or review.get("status") not in ("provisional", "human_reviewed"):
        raise ValueError("invalid_review_status")
    if review["status"] == "human_reviewed" and (
            not _text(review.get("reviewer")) or not _text(review.get("reviewed_at")) or review.get("independent") is not True):
        raise ValueError("independent_human_review_required")


def case_inputs(case: dict) -> dict:
    """Allowlist interpretation fields; trace contents remain untrusted evidence."""
    validate_case(case)
    return deepcopy({
        "requirements": [{"requirement_id": r["requirement_id"], "text": r["text"]} for r in case["requirements"]],
        "events": case["events"],
        "provenance": {key: case["provenance"][key] for key in PROVENANCE_FIELDS if key in case["provenance"]},
    })


def project_binary_cases(case: dict) -> list[dict]:
    inputs = case_inputs(case)
    gold = case["gold"]
    if gold["verdict"] == "insufficient_evidence":
        return []
    records = []
    for requirement in inputs["requirements"]:
        requirement_id = requirement["requirement_id"]
        label = gold["per_requirement_verdicts"][requirement_id]
        if label == "insufficient_evidence":
            continue
        # Each policy evaluates the same complete evidence, including unknown state.
        trajectory = json.dumps({"target_requirement_id": requirement_id, "events": inputs["events"],
                                 "provenance": inputs["provenance"]},
                                sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        records.append({
            "example_id": fingerprint(["independent_full_trace", case["case_id"], requirement_id]),
            "case_id": case["case_id"], "requirement_id": requirement_id,
            "policy": requirement["text"], "trajectory": trajectory, "domain": case.get("domain", "support_workflow"),
            "label": label, "trajectory_group_id": case["scenario_family_id"],
            "policy_family_id": case["scenario_family_id"],
            "source_revision": case["provenance"]["version"], "source_row_id": f"{case['case_id']}:{requirement_id}",
            "review_status": gold["review"]["status"], "audit_flags": ["independent_full_trace", "format_and_domain_shift"],
        })
    return records


def prepare_cases(cases_path: Path, output_dir: Path) -> dict:
    """Read real private JSONL, validate everything before writing a new output directory."""
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise ValueError("nonempty_output_directory")
    try:
        raw = cases_path.read_bytes()
        cases = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid_cases_file") from None
    if not cases:
        raise ValueError("empty_cases_file")
    indexed, evidence_families = {}, {}
    for case in cases:
        validate_case(case)
        if case["case_id"] in indexed:
            raise ValueError("duplicate_case_id")
        indexed[case["case_id"]] = case
        evidence_id = fingerprint(case["events"])
        family = case["scenario_family_id"]
        if evidence_id in evidence_families and evidence_families[evidence_id] != family:
            raise ValueError("identical_evidence_crosses_families")
        evidence_families[evidence_id] = family
    for case in cases:
        reference = case["provenance"].get("variant_of")
        if reference is not None and (reference not in indexed or
                indexed[reference]["scenario_family_id"] != case["scenario_family_id"] or
                indexed[reference]["provenance"]["kind"] == "constructed_variant"):
            raise ValueError("unresolved_variant_family_reference")
    cases.sort(key=lambda c: c["case_id"])
    records, inputs, excluded = [], [], []
    for case in cases:
        projected = project_binary_cases(case)
        records.extend(projected)
        inputs.append({"case_id": case["case_id"], **case_inputs(case)})
        included = {r["requirement_id"] for r in projected}
        excluded.extend({"case_id": case["case_id"], "requirement_id": r["requirement_id"],
                         "reason": "insufficient_evidence_case" if case["gold"]["verdict"] == "insufficient_evidence"
                         else "insufficient_evidence_requirement"}
                        for r in case["requirements"] if r["requirement_id"] not in included)
    counts = {"cases": len(cases), "families": len({c["scenario_family_id"] for c in cases}),
              "requirements": sum(len(c["requirements"]) for c in cases), "binary_records": len(records),
              "excluded_requirements": len(excluded),
              "insufficient_evidence_cases": sum(c["gold"]["verdict"] == "insufficient_evidence" for c in cases),
              "reviewed_cases": sum(c["gold"]["review"]["status"] == "human_reviewed" for c in cases)}
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    hashes = {"binary.jsonl": write_jsonl(output_dir / "binary.jsonl", records),
              "model_inputs.jsonl": write_jsonl(output_dir / "model_inputs.jsonl", inputs),
              "excluded.jsonl": write_jsonl(output_dir / "excluded.jsonl", excluded)}
    manifest = {"schema_version": 1, "workflow": "independent_full_trace_projection_only",
                "status": "development_only_pending_human_review_and_partition_freeze",
                "input_sha256": hashlib.sha256(raw).hexdigest(), "output_sha256": hashes,
                "case_sha256": {c["case_id"]: fingerprint(c) for c in cases}, "counts": counts,
                "binary_coverage": len(records) / counts["requirements"],
                "labels": dict(Counter(r["label"] for r in records)),
                "verdicts": dict(Counter(c["gold"]["verdict"] for c in cases)),
                "provenance_kinds": dict(Counter(c["provenance"]["kind"] for c in cases)),
                "review_status": {c["case_id"]: c["gold"]["review"]["status"] for c in cases},
                "grouping": "scenario_family_id; all variants and policy-changing pairs remain together",
                "family_members": {family: [c["case_id"] for c in cases if c["scenario_family_id"] == family]
                                   for family in sorted({c["scenario_family_id"] for c in cases})},
                "partition": {"development_only": len(cases), "locked_test": 0, "frozen": False},
                "targets": {"reviewed_cases": 200, "development": 40, "locked_test": 160},
                "pending_gates": ["independent_human_review", "family_grouped_partition_freeze", "separate_transfer_inference_workflow"]}
    write_json(output_dir / "manifest.json", manifest)
    return {"status": manifest["status"], **counts, "binary_coverage": manifest["binary_coverage"]}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        emit({"error": "invalid_arguments", "help": "python -m policy_trace_monitor.trace_eval --cases PATH --output-dir NEW_PATH; valid flags: --cases --output-dir --help -v -V --version"})
        raise SystemExit(2)


def main(argv=None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False,
                    epilog="Example: python -m policy_trace_monitor.trace_eval --cases artifacts/trace_eval/cases.jsonl --output-dir artifacts/trace_eval/projection-v1")
    parser.add_argument("--cases", type=Path, help="Private case JSONL; no default")
    parser.add_argument("--output-dir", type=Path, help="New private artifact directory; no default")
    parser.add_argument("-v", "-V", "--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    if args.cases is None and args.output_dir is None:
        emit({"bin": str(Path(__file__).resolve()), "description": __doc__, "status": "no_cases_loaded",
              "help": "python -m policy_trace_monitor.trace_eval --cases PRIVATE_JSONL --output-dir NEW_PRIVATE_DIRECTORY"})
        return 0
    if args.cases is None or args.output_dir is None:
        parser.error("--cases and --output-dir are required together")
    try:
        emit(prepare_cases(args.cases, args.output_dir))
        return 0
    except (ValueError, OSError):
        # Neither malformed evidence nor private filesystem paths enter diagnostics.
        emit({"error": "case_validation_or_write_failed", "help": "Check case IDs, references, verdicts and review fields against reports/trace-annotation-guide.md; use a new writable output directory."})
        return 1


if __name__ == "__main__":
    sys.exit(main())
