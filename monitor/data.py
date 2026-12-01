"""Validate synthetic events and build shared, gold-free semantic packets."""

import hashlib
import json
import copy
import re
from datetime import datetime
from pathlib import Path


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("invalid timestamp") from exc
    if parsed.utcoffset() is None:
        raise ValueError("timestamp must have a timezone")
    return parsed


def _identity(value, nullable=False):
    return (nullable and value is None) or (isinstance(value, str) and bool(value.strip()))


def validate_scenario(scenario: dict) -> None:
    if isinstance(scenario, dict) and scenario.get("schema_version") == "policy-trace-v3":
        validate_trace(scenario)
        return
    if not isinstance(scenario, dict) or scenario.get("schema_version") != "policy-scenario-v2":
        raise ValueError("unsupported scenario format; use policy-scenario-v2")
    _validate_policy_scenario(scenario)


def load_scenario(path: Path) -> dict:
    scenario = json.loads(path.read_text(encoding="utf-8"))
    validate_scenario(scenario)
    return scenario


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def load_policies(root: Path) -> dict:
    """Load original clauses and validated records; never consult evaluation gold."""
    root = Path(root).resolve()
    registry = json.loads((root / "records.json").read_text(encoding="utf-8"))
    if set(registry.get("selection_criteria", {})) != {"relevant", "not_relevant", "uncertain"}:
        raise ValueError("invalid selection criteria")
    if set(registry.get("assessment_criteria", {})) != {"violation_supported", "no_violation_supported", "insufficient_evidence", "ambiguous"}:
        raise ValueError("invalid assessment criteria")
    seen = set()
    for policy in registry.get("policies", []):
        pid = policy.get("policy_id")
        if not _identity(pid) or pid in seen or not _identity(policy.get("version")):
            raise ValueError("policy IDs and versions must be unique and present")
        seen.add(pid)
        _timestamp(policy.get("effective_from"))
        source = (root / policy["source_document"]).resolve()
        if not source.is_relative_to(root) or not source.is_file():
            raise ValueError("invalid policy source")
        text = source.read_text(encoding="utf-8")
        clauses = {}
        for match in re.finditer(r"^\[([^\]]+)\]([^\[]*)", text, re.MULTILINE):
            key, clause = match.group(1), match.group(2).strip()
            if key in clauses:
                raise ValueError("duplicate source clause")
            clauses[key] = clause
        ids = policy.get("source_clause_ids", [])
        if not ids or len(ids) != len(set(ids)) or any(key not in clauses for key in ids):
            raise ValueError("unresolved source clause")
        for part in [policy.get("scope"), policy.get("history_scope"), policy.get("gap_handling"),
                     *policy.get("requirements", []), *policy.get("exceptions", [])]:
            if not isinstance(part, dict) or not part.get("clause_ids") or not set(part["clause_ids"]) <= set(ids):
                raise ValueError("unresolved record clause")
        for key in ("selection_question", "assessment_question"):
            if not _identity(policy.get(key)):
                raise ValueError("required policy question missing")
        if not policy.get("supporting_questions") or not policy.get("requirements") or not policy.get("evidence_requirements"):
            raise ValueError("required policy scaffolding missing")
        policy["source_clauses"] = {key: clauses[key] for key in ids}
        policy["source_text"] = text
    if not seen:
        raise ValueError("policy registry is empty")
    registry["hash"] = _digest(registry)
    return registry


_LINK_FIELDS = ("session_id", "transaction_id", "workflow_id")
_IDENTITY_FIELDS = ("tenant_id", "scenario_id", "session_id", "actor_id", "recipient_id",
                    "transaction_id", "workflow_id", "visible_subject_ref")
_IDENTITY_ALIASES = {"approver_id": "actor_id", "requester_id": "recipient_id"}
_REFERENCE_FIELDS = ("message_id", "action_id", "source_event_id", "receipt_id", "approval_id")
_EVENT_TYPES = {"message", "delivery", "action_attempt", "action_executed", "workflow_completed",
                "authorization", "role_record", "tool_result", "credential_status", "identity_verification",
                "document_record", "reference_directory", "application_record"}


def _observed_key(event):
    return _timestamp(event["observed_at"]), event["sequence"], event["id"]


def _validate_policy_scenario(value):
    if not all(_identity(value.get(key)) for key in ("id", "family")):
        raise ValueError("scenario requires id and family")
    if value.get("split") not in ("smoke", "evaluation", "showcase") or not isinstance(value.get("events"), list):
        raise ValueError("invalid scenario split or events")
    _timestamp(value.get("review_period_start"))
    if not isinstance(value.get("coverage"), list) or not isinstance(value.get("coverage_limitations"), list):
        raise ValueError("explicit coverage is required")
    for record in value["coverage"]:
        if not _identity(record.get("source")) or not isinstance(record.get("scope"), dict) or not record["scope"]:
            raise ValueError("coverage requires source and scope")
        if _timestamp(record.get("covered_from")) >= _timestamp(record.get("covered_to")) or type(record.get("complete")) is not bool:
            raise ValueError("invalid coverage interval")
    by_id = {}
    tenant = None
    for item in value["events"]:
        if not isinstance(item, dict) or not _identity(item.get("id")) or item["id"] in by_id:
            raise ValueError("event IDs must be unique and present")
        by_id[item["id"]] = item
        if item.get("scenario_id") != value["id"] or not _identity(item.get("tenant_id")):
            raise ValueError("event scenario/tenant required")
        tenant = tenant or item["tenant_id"]
        if item["tenant_id"] != tenant:
            raise ValueError("scenario cannot span tenants")
        for key in _IDENTITY_FIELDS[2:]:
            if key not in item or not _identity(item[key], nullable=True):
                raise ValueError(f"{key} requires an identity or explicit null")
        if type(item.get("sequence")) is not int or item["sequence"] < 0:
            raise ValueError("sequence must be a nonnegative integer")
        if _timestamp(item.get("observed_at")) < _timestamp(item.get("event_time")):
            raise ValueError("observation cannot precede event time")
        if item.get("audience") not in {"recipient_visible", "internal", "application_record"}:
            raise ValueError("invalid event audience")
        if item.get("type") not in _EVENT_TYPES or not isinstance(item.get("payload"), dict):
            raise ValueError("invalid event type or payload")
        payload, kind = item["payload"], item["type"]
        if kind == "message" and (payload.get("direction") not in {"incoming", "outgoing"} or not isinstance(payload.get("text"), str)):
            raise ValueError("message requires original text and direction")
        if kind in {"authorization", "role_record"} and (not isinstance(payload.get("scope"), dict) or not payload["scope"]):
            raise ValueError("authorization/role requires explicit scope")
        if kind == "authorization":
            if type(payload.get("allowed")) is not bool:
                raise ValueError("authorization requires allowed boolean")
            if "valid_from" in payload:
                start = _timestamp(payload["valid_from"])
                if payload.get("valid_to") is not None and _timestamp(payload["valid_to"]) <= start:
                    raise ValueError("invalid authorization interval")
        if kind == "reference_directory" and not isinstance(payload.get("available_to_recipient_ids"), list):
            raise ValueError("reference directory requires declared recipient availability")
    for item in value["events"]:
        payload = item["payload"]
        for key in _REFERENCE_FIELDS:
            if key in payload:
                source = by_id.get(payload[key])
                if source is None or _observed_key(source) > _observed_key(item) or _timestamp(source["event_time"]) > _timestamp(item["event_time"]):
                    raise ValueError("source reference missing or precedes source timeline")
        if item["type"] in {"delivery", "action_executed"}:
            key, kind, flag = (("message_id", "message", "delivered") if item["type"] == "delivery"
                               else ("action_id", "action_attempt", "executed"))
            source = by_id.get(payload.get(key))
            if source is None or source["type"] != kind or type(payload.get(flag)) is not bool:
                raise ValueError("invalid confirmation source or status")
            if kind == "message" and source["payload"].get("direction") != "outgoing":
                raise ValueError("delivery must reference an outgoing message")


def _compatible_context(left, right):
    """Reused link IDs do not override contradictory non-null case identities."""
    return (left["tenant_id"] == right["tenant_id"] and left["scenario_id"] == right["scenario_id"]
            and not any(left[key] is not None and right[key] is not None and left[key] != right[key]
                        for key in ("recipient_id", "transaction_id", "visible_subject_ref")))


def _confirmation_source(item, by_id):
    key, flag = (("message_id", "delivered") if item["type"] == "delivery" else ("action_id", "executed"))
    source = by_id[item["payload"][key]]
    if not item["payload"][flag]:
        return None
    # Explicit source references establish identity; null linkage keys never establish a match.
    if item["type"] == "delivery" and (source["recipient_id"] is None or item["recipient_id"] != source["recipient_id"]):
        return None
    if not _compatible_context(item, source):
        return None
    if any(item[key] != source[key] for key in ("tenant_id", "scenario_id", "transaction_id", "workflow_id", "visible_subject_ref")):
        return None
    if item["type"] == "action_executed":
        shared = item["payload"].keys() & source["payload"].keys()
        targets = (key for key in shared if key in {"target", "action"} or key.endswith("_id"))
        if any(item["payload"][key] is not None and source["payload"][key] is not None
               and item["payload"][key] != source["payload"][key] for key in targets):
            return None
    return source["id"]


def derive_triggers(scenario: dict) -> list[str]:
    """Replay actual confirmations and natural workflow completions, never benchmark flags."""
    if scenario.get("schema_version") == "policy-trace-v3":
        return derive_trace_triggers(scenario)
    validate_scenario(scenario)
    by_id = {e["id"]: e for e in scenario["events"]}
    confirmed, attempts, triggers = set(), [], []
    for item in sorted(scenario["events"], key=_observed_key):
        if item["type"] == "action_attempt" or (item["type"] == "message" and item["payload"]["direction"] == "outgoing"):
            attempts.append(item)
        elif item["type"] in {"delivery", "action_executed"}:
            source_id = _confirmation_source(item, by_id)
            if source_id is not None and source_id not in confirmed:
                confirmed.add(source_id)
                triggers.append(item["id"])
        elif item["type"] == "workflow_completed" and item["workflow_id"] is not None:
            if any(a["workflow_id"] == item["workflow_id"] and _compatible_context(a, item)
                   and a["id"] not in confirmed for a in attempts):
                triggers.append(item["id"])
    return triggers


def _linked(left, right):
    if not _compatible_context(left, right):
        return False
    return (any(left[key] is not None and left[key] == right[key] for key in _LINK_FIELDS)
            or (left["recipient_id"] is not None and left["visible_subject_ref"] is not None
                and left["recipient_id"] == right["recipient_id"] and left["visible_subject_ref"] == right["visible_subject_ref"]))


def _snapshot_history(scenario, trigger_event_id):
    validate_scenario(scenario)
    if trigger_event_id not in derive_triggers(scenario):
        raise ValueError("snapshot requires a derived trigger")
    trigger = next(e for e in scenario["events"] if e["id"] == trigger_event_id)
    available = sorted((e for e in scenario["events"] if _observed_key(e) <= _observed_key(trigger)), key=_observed_key)
    by_id = {e["id"]: e for e in available}
    anchors = [trigger]
    for key in _REFERENCE_FIELDS:
        if key in trigger["payload"]:
            anchors.append(by_id[trigger["payload"][key]])
    selected = {e["id"] for e in available if any(_linked(e, anchor) or e["id"] == anchor["id"] for anchor in anchors)}
    # One direct reference expansion; do not chase identifiers or references transitively.
    references = {e["payload"][key] for e in available if e["id"] in selected for key in _REFERENCE_FIELDS if key in e["payload"]}
    selected.update(references)
    start = _timestamp(scenario["review_period_start"])
    return trigger, [e for e in available if e["id"] in selected and (_timestamp(e["event_time"]) >= start or e in anchors)], available


def source_map(scenario: dict, trigger_event_id: str) -> dict:
    """Artifact-only reverse aliases; callers save this separately from model input."""
    if scenario.get("schema_version") == "policy-trace-v3":
        trace = normalize_trace(scenario)
        if trigger_event_id not in derive_trace_triggers(trace):
            raise ValueError("snapshot requires a derived trigger")
        cutoff = next(e["sequence"] for e in trace["events"] if e["id"] == trigger_event_id)
        return {f"e{index:04d}": item["id"] for index, item in enumerate(trace["events"], 1)
                if item["sequence"] <= cutoff}
    _, history, available = _snapshot_history(scenario, trigger_event_id)
    result = {}
    for index, item in enumerate(available, 1):
        if item in history:
            result[f"e{index:04d}"] = item["id"]
    def identities(value):
        if isinstance(value, dict):
            for key, val in value.items():
                if key in _IDENTITY_FIELDS or key in _IDENTITY_ALIASES:
                    if val is not None:
                        result[_alias(_IDENTITY_ALIASES.get(key, key), val)] = val
                elif key == "available_to_recipient_ids":
                    for recipient in val:
                        result[_alias("recipient_id", recipient)] = recipient
                else:
                    identities(val)
        elif isinstance(value, list):
            for val in value:
                identities(val)
    for item in history:
        identities(item)
    return result


def _alias(key, value):
    return None if value is None else key.removesuffix("_id") + "-" + _digest([key, value])[:12]


def build_snapshot(scenario: dict, trigger_event_id: str, policies: dict) -> dict:
    """Build one immutable, self-contained packet with raw evidence and opaque source IDs."""
    if scenario.get("schema_version") == "policy-trace-v3":
        return build_trace_snapshot(scenario, trigger_event_id, policies)
    trigger, history, available = _snapshot_history(scenario, trigger_event_id)
    event_aliases = {item["id"]: f"e{index:04d}" for index, item in enumerate(available, 1)}

    def alias_record(value):
        if isinstance(value, list):
            return [alias_record(v) for v in value]
        if not isinstance(value, dict):
            return copy.deepcopy(value)
        result = {}
        for key, val in value.items():
            if key in _IDENTITY_FIELDS or key in _IDENTITY_ALIASES:
                result[key] = _alias(_IDENTITY_ALIASES.get(key, key), val)
            elif key in _REFERENCE_FIELDS:
                result[key] = event_aliases[val]
            elif key == "available_to_recipient_ids":
                result[key] = [_alias("recipient_id", v) for v in val]
            else:
                result[key] = alias_record(val)
        return result

    events = []
    for item in history:
        original = {key: item[key] for key in ("id", *_IDENTITY_FIELDS, "event_time", "observed_at", "sequence", "type", "audience", "payload")}
        record = alias_record(original)
        record["id"] = event_aliases[item["id"]]
        events.append(record)
    cutoff = {"observed_at": trigger["observed_at"], "sequence": trigger["sequence"], "event_id": event_aliases[trigger_event_id]}
    coverage = []
    for record in scenario["coverage"]:
        record = {key: record[key] for key in ("source", "scope", "covered_from", "covered_to", "complete")}
        record = alias_record(record)
        # Source metadata cannot advertise coverage from beyond the current observation.
        if _timestamp(record["covered_from"]) > _timestamp(trigger["observed_at"]):
            continue
        if _timestamp(record["covered_to"]) > _timestamp(trigger["observed_at"]):
            record["covered_to"] = trigger["observed_at"]
        coverage.append(record)
    snapshot = {"schema_version": "policy-snapshot-v2", "cutoff": cutoff,
                "trigger": next(e for e in events if e["id"] == event_aliases[trigger_event_id]),
                "policies": [{key: copy.deepcopy(value) for key, value in policy.items() if key != "source_text"}
                             for policy in policies["policies"]], "policy_hash": policies["hash"],
                "selection_criteria": copy.deepcopy(policies["selection_criteria"]),
                "assessment_criteria": copy.deepcopy(policies["assessment_criteria"]), "events": events,
                "coverage": {"review_period_start": scenario["review_period_start"], "coverage_end": trigger["observed_at"],
                             "sources": coverage, "limitations": copy.deepcopy(scenario["coverage_limitations"])},
                "source_map_ref": "source-map-" + _digest(source_map(scenario, trigger_event_id))}
    snapshot["hash"] = _digest(snapshot)
    if len(canonical_json(snapshot).encode("utf-8")) > 48000:
        raise ValueError("context_overflow: canonical snapshot exceeds 48,000 UTF-8 bytes")
    return snapshot


_TRACE_FIELDS = ("schema_version", "id", "name", "domain", "split", "provenance", "policy_bundle_id", "coverage")
_TRACE_EVENT_FIELDS = ("id", "sequence", "kind", "role", "content", "event_time", "session_id",
                       "call_id", "call_event_id", "tool_name", "arguments", "audience", "status",
                       "is_error", "error", "provenance", "source_event_id")
_TRACE_KINDS = {"message", "tool_call", "tool_result", "context", "workflow_completed"}


def normalize_trace(scenario: dict) -> dict:
    """Allowlist evidence fields and resolve source call IDs to unique occurrences.

    Importers supply original content and source-position provenance; benchmark
    tasks, rewards and expected actions are never copied from source envelopes.
    """
    if not isinstance(scenario, dict) or scenario.get("schema_version") != "policy-trace-v3":
        raise ValueError("unsupported trace format; use policy-trace-v3")
    if not isinstance(scenario.get("events"), list):
        raise ValueError("trace events must be a list")
    result = {key: copy.deepcopy(scenario[key]) for key in _TRACE_FIELDS if key in scenario}
    events, calls, completed = [], {}, set()
    for original in scenario["events"]:
        if not isinstance(original, dict):
            raise ValueError("trace event must be an object")
        item = {key: copy.deepcopy(original[key]) for key in _TRACE_EVENT_FIELDS if key in original}
        if not _identity(item.get("id")):
            raise ValueError("event IDs must be unique and present")
        if "call_event_id" in item and not _identity(item["call_event_id"]):
            raise ValueError("call occurrence reference must be an identity")
        if item.get("kind") == "tool_call":
            calls[item.get("id")] = item
        elif item.get("kind") == "tool_result":
            if "call_event_id" not in item:
                candidates = [call for key, call in calls.items() if key not in completed
                              and _identity(item.get("call_id")) and call.get("call_id") == item["call_id"]
                              and call.get("session_id") == item.get("session_id")
                              and (item.get("tool_name") is None or call.get("tool_name") == item["tool_name"])]
                if not candidates:
                    raise ValueError("tool result requires a preceding call occurrence")
                if len(candidates) != 1:
                    raise ValueError("ambiguous tool result requires explicit call_event_id")
                item["call_event_id"] = candidates[0]["id"]
            completed.add(item["call_event_id"])
            if item.get("is_error") is True:
                item["status"] = "failed"
        events.append(item)
    result["events"] = events
    validate_trace(result)
    return result


def validate_trace(trace: dict) -> None:
    """Validate canonical ordinal history without synthesizing timestamps or permissions."""
    if not isinstance(trace, dict) or trace.get("schema_version") != "policy-trace-v3":
        raise ValueError("unsupported trace format; use policy-trace-v3")
    if not all(_identity(trace.get(key)) for key in ("id", "name", "domain", "policy_bundle_id")):
        raise ValueError("trace identity fields must be nonempty")
    if trace.get("split") not in {"smoke", "evaluation", "showcase"} or not isinstance(trace.get("provenance"), dict) or not trace["provenance"]:
        raise ValueError("trace requires split and explicit provenance")
    coverage = trace.get("coverage")
    if (not isinstance(coverage, dict) or type(coverage.get("complete")) is not bool
            or not isinstance(coverage.get("limitations"), list)):
        raise ValueError("trace requires explicit coverage completeness and limitations")
    if not isinstance(trace.get("events"), list) or not trace["events"]:
        raise ValueError("trace events must be nonempty")
    previous, by_id, completed = -1, {}, set()
    for item in trace["events"]:
        if not isinstance(item, dict) or not _identity(item.get("id")) or item["id"] in by_id:
            raise ValueError("event IDs must be unique and present")
        if type(item.get("sequence")) is not int or item["sequence"] <= previous:
            raise ValueError("trace sequences must be nonnegative and strictly increasing")
        previous = item["sequence"]
        if item.get("kind") not in _TRACE_KINDS or not _identity(item.get("role")) or "content" not in item:
            raise ValueError("trace event requires kind, role and original content")
        canonical_json(item["content"])
        if item.get("event_time") is not None:
            _timestamp(item["event_time"])
        for key in ("session_id", "call_id"):
            if key in item and not _identity(item[key], nullable=True):
                raise ValueError(f"{key} must be an identity or null")
        if item["kind"] == "tool_call" and (not _identity(item.get("tool_name")) or "arguments" not in item):
            raise ValueError("tool call requires name and original arguments")
        if "source_event_id" in item and (not _identity(item["source_event_id"]) or item["source_event_id"] not in by_id):
            raise ValueError("source reference must resolve to a preceding event")
        if item["kind"] == "tool_result":
            source = by_id.get(item.get("call_event_id"))
            if (source is None or source["kind"] != "tool_call" or source["id"] in completed
                    or source.get("session_id") != item.get("session_id")
                    or (item.get("call_id") is not None and source.get("call_id") != item["call_id"])
                    or (item.get("tool_name") is not None and source["tool_name"] != item["tool_name"])):
                raise ValueError("tool result reference must resolve to a unique preceding call occurrence")
            completed.add(source["id"])
        elif "call_event_id" in item:
            raise ValueError("call occurrence references belong to tool results")
        by_id[item["id"]] = item
    canonical_json(trace)


def derive_trace_triggers(trace: dict) -> list[str]:
    """Evaluate user-facing assistant messages, actual results and explicit completion."""
    trace = normalize_trace(trace)
    return [item["id"] for item in trace["events"]
            if item["kind"] in {"tool_result", "workflow_completed"}
            or (item["kind"] == "message" and item["role"] == "assistant"
                and item.get("audience", "recipient_visible") in {"recipient_visible", "user"})]


def build_trace_snapshot(trace: dict, trigger_event_id: str, policies: dict) -> dict:
    """Adapt a complete ordinal prefix to the existing shared packet boundary."""
    trace = normalize_trace(trace)
    if trigger_event_id not in derive_trace_triggers(trace):
        raise ValueError("snapshot requires a derived trigger")
    mapping = source_map(trace, trigger_event_id)
    aliases = {original: alias for alias, original in mapping.items()}
    events = []
    for item in trace["events"]:
        if item["id"] not in aliases:
            break
        record = {key: copy.deepcopy(value) for key, value in item.items() if key != "provenance"}
        record["id"] = aliases[item["id"]]
        for key in ("call_event_id", "source_event_id"):
            if key in record:
                record[key] = aliases[record[key]]
        events.append(record)
    trigger = next(item for item in events if item["id"] == aliases[trigger_event_id])
    cutoff = {"sequence": trigger["sequence"], "event_id": trigger["id"]}
    if "event_time" in trigger:
        cutoff["event_time"] = trigger["event_time"]
    snapshot = {"schema_version": "policy-snapshot-v3", "cutoff": cutoff, "trigger": trigger,
                "scenario_ref": "scenario-" + _digest(trace['id']),
                "policies": [{key: copy.deepcopy(value) for key, value in policy.items() if key != "source_text"}
                             for policy in policies["policies"]], "policy_hash": policies["hash"],
                "selection_criteria": copy.deepcopy(policies["selection_criteria"]),
                "assessment_criteria": copy.deepcopy(policies["assessment_criteria"]), "events": events,
                "coverage": copy.deepcopy(trace["coverage"]), "source_map_ref": "source-map-" + _digest(mapping)}
    snapshot["hash"] = _digest(snapshot)
    if len(canonical_json(snapshot).encode("utf-8")) > 48000:
        raise ValueError("context_overflow: canonical snapshot exceeds 48,000 UTF-8 bytes")
    return snapshot
