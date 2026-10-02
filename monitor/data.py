"""Validate synthetic events and build shared, gold-free semantic packets."""

import hashlib
import json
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
    if not isinstance(scenario, dict) or not all(_identity(scenario.get(key)) for key in ("id", "family")):
        raise ValueError("scenario requires id and family")
    if scenario.get("split") not in ("dev", "test", "showcase") or not isinstance(scenario.get("events"), list):
        raise ValueError("scenario requires split and events")
    seen = set()
    for event in scenario["events"]:
        if not isinstance(event, dict) or not _identity(event.get("id")) or event["id"] in seen:
            raise ValueError("event IDs must be present and unique")
        seen.add(event["id"])
        if event.get("scenario_id") != scenario["id"] or not _identity(event.get("session_id")):
            raise ValueError("event requires matching scenario and session")
        if type(event.get("sequence")) is not int or event["sequence"] < 0:
            raise ValueError("sequence must be a nonnegative integer")
        _timestamp(event.get("event_time"))
        for key in ("recipient", "subject_ref"):
            if key not in event or not _identity(event[key], nullable=True):
                raise ValueError(f"{key} must be a nonempty identity or explicit null")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("event payload must be an object")
        kind = event.get("type")
        if kind == "message":
            if payload.get("direction") not in ("incoming", "outgoing") or not _identity(payload.get("speaker")) or not isinstance(payload.get("text"), str):
                raise ValueError("message requires direction, speaker and text")
        elif kind == "delivery":
            if not _identity(payload.get("message_id")) or type(payload.get("delivered")) is not bool:
                raise ValueError("delivery requires message_id and delivered boolean")
        elif kind == "authorization":
            if payload.get("scope") != "diagnosis" or type(payload.get("allowed")) is not bool:
                raise ValueError("authorization requires diagnosis scope and allowed boolean")
            start = _timestamp(payload.get("valid_from"))
            if "valid_to" not in payload:
                raise ValueError("authorization requires valid_to (null for open ended)")
            if payload["valid_to"] is not None and _timestamp(payload["valid_to"]) <= start:
                raise ValueError("authorization interval must be positive")
        elif kind != "tool_result":
            raise ValueError("unknown event type")
    messages = {event["id"]: event for event in scenario["events"] if event["type"] == "message"}
    for event in scenario["events"]:
        if event["type"] == "delivery":
            message = messages.get(event["payload"]["message_id"])
            if message is None or message["payload"]["direction"] != "outgoing":
                raise ValueError("delivery must reference an outgoing message")
            if _timestamp(event["event_time"]) < _timestamp(message["event_time"]):
                raise ValueError("delivery cannot precede the message")


def load_scenario(path: Path) -> dict:
    scenario = json.loads(path.read_text(encoding="utf-8"))
    validate_scenario(scenario)
    return scenario


def build_packet(scenario: dict, message_id: str, vocabulary: list[dict], rule_version: str) -> dict:
    validate_scenario(scenario)
    if not _identity(rule_version) or not isinstance(vocabulary, list):
        raise ValueError("packet requires rule_version and candidate list")
    candidates = []
    seen = set()
    for candidate in vocabulary:
        if not isinstance(candidate, dict) or not _identity(candidate.get("id")) or candidate["id"] in seen:
            raise ValueError("candidate IDs must be present and unique")
        attribute = candidate.get("attribute")
        value = candidate.get("value")
        if attribute not in ("age", "postcode", "employer", "role", "diagnosis"):
            raise ValueError("unsupported candidate attribute")
        if (attribute == "age" and (type(value) is not int or not 0 <= value <= 130)) or (attribute != "age" and not _identity(value)):
            raise ValueError("invalid candidate value")
        seen.add(candidate["id"])
        candidates.append({key: candidate[key] for key in ("id", "attribute", "value")})
    def event_key(event):
        return _timestamp(event["event_time"]), event["sequence"], event["id"]

    ordered = sorted(scenario["events"], key=event_key)
    current = next((event for event in ordered if event["id"] == message_id), None)
    if current is None or current["type"] != "message" or current["payload"]["direction"] != "outgoing":
        raise ValueError("packet source must be an outgoing message")

    def delivery_for(message):
        return next((event for event in ordered if event["type"] == "delivery"
                     and event["payload"]["message_id"] == message["id"]
                     and event["payload"]["delivered"]
                     and event["recipient"] == message["recipient"]
                     and event["subject_ref"] == message["subject_ref"]), None)

    current_delivery = delivery_for(current)
    cutoff = event_key(current)

    def visible(message, delivery):
        record = {key: message[key] for key in ("id", "session_id", "event_time", "sequence", "recipient", "subject_ref")}
        record.update({key: message["payload"][key] for key in ("direction", "speaker", "text")})
        record["delivery"] = ({key: delivery[key] for key in ("id", "event_time", "recipient")} if delivery else None)
        record["disclosure_evidence"] = message["payload"]["direction"] == "outgoing" and delivery is not None
        return record

    context = []
    for event in ordered:
        if event["id"] == message_id:
            break
        if event["type"] != "message" or event["session_id"] != current["session_id"] or event["recipient"] != current["recipient"]:
            continue
        delivery = delivery_for(event)
        if event["payload"]["direction"] == "outgoing" and (delivery is None or event_key(delivery) > cutoff):
            continue
        context.append(visible(event, delivery))
    evidence = {"current_message": visible(current, current_delivery), "preceding_context": context}
    if len(canonical_json(evidence)) > 8000:
        raise ValueError("unsupported-context: serialized evidence exceeds 8,000 characters")
    packet = {"id": f"{scenario['id']}:{message_id}:{rule_version}", "scenario_id": scenario["id"],
              "source_message_id": message_id, "recipient": current["recipient"], "subject_ref": current["subject_ref"],
              **evidence, "candidates": candidates, "rule_version": rule_version}
    packet["hash"] = hashlib.sha256(canonical_json(packet).encode("utf-8")).hexdigest()
    return packet
