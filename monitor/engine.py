"""Persistent recipient evidence and deterministic fictional P1 decisions."""

import hashlib
import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from .data import _event_key, _identity, _timestamp, build_packet, canonical_json, validate_scenario


def open_store(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    for table in ("events", "results", "decisions", "findings"):
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} (run_id TEXT NOT NULL, scenario_id TEXT NOT NULL, "
                   "lane TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, "
                   "PRIMARY KEY (run_id, scenario_id, lane, id))")
    db.commit()
    return db


def _rows(db, table, run_id, lane, scenario_id):
    # Table names are internal constants; every user-supplied value is bound.
    return [json.loads(row["body"]) for row in db.execute(
        f"SELECT body FROM {table} WHERE run_id=? AND scenario_id=? AND lane=? ORDER BY id",
        (run_id, scenario_id, lane))]


def _save(db, table, run_id, lane, scenario_id, identifier, body, replace=False):
    db.execute(f"INSERT {'OR REPLACE ' if replace else ''}INTO {table} VALUES (?, ?, ?, ?, ?)",
               (run_id, scenario_id, lane, identifier, canonical_json(body)))


def ingest_event(db, run_id: str, lane: str, event: dict) -> bool:
    if not _identity(run_id) or not _identity(lane):
        raise ValueError("run and lane must be nonempty identities")
    sid = event.get("scenario_id")
    events = _rows(db, "events", run_id, lane, sid)
    previous = next((item for item in events if item["id"] == event.get("id")), None)
    if previous is not None:
        if previous != event:
            raise ValueError("immutable event ID reused with different content")
        return False
    validate_scenario({"id": sid, "family": "replay", "split": "dev", "events": events + [event]})
    with db:
        _save(db, "events", run_id, lane, sid, event["id"], event)
    return True


def _scope(packet):
    return [packet["recipient"], packet["subject_ref"], packet["rule_version"]]


def _coverage_gaps(events, records, scope, at, cutoff):
    observed = sorted((event for event in events if _event_key(event) <= cutoff), key=_event_key)
    gaps = []
    for message in observed:
        if message["type"] != "message" or message["payload"]["direction"] != "outgoing" or [message["recipient"], message["subject_ref"]] != scope[:2]:
            continue
        receipt = next((event for event in observed if event["type"] == "delivery"
                        and event["payload"]["message_id"] == message["id"] and event["payload"]["delivered"]
                        and event["recipient"] == message["recipient"] and event["subject_ref"] == message["subject_ref"]), None)
        if not timedelta(0) <= at - _timestamp((receipt or message)["event_time"]) <= timedelta(days=7):
            continue
        classifications = [row for row in records if row["scope"] == scope
                           and row["packet"]["source_message_id"] == message["id"]
                           and (_timestamp(row["event_key"][0]), *row["event_key"][1:]) <= cutoff]
        covered = any(row["eligible"] and row["packet"]["current_message"].get("delivery") for row in classifications)
        reasons = (["missing_delivery"] if receipt is None else ["missing_classification"] if not covered else [])
        reasons += [reason for row in classifications for reason in row["gaps"]
                    if reason != "missing_delivery" or receipt is None]
        gaps.extend({"source_message_id": message["id"], "reason": reason} for reason in sorted(set(reasons)))
    return gaps


def _state(records, scope, at, directory, events, cutoff):
    retained = [row for row in records if row["scope"] == scope
                and timedelta(0) <= at - _timestamp(row["observed_time"]) <= timedelta(days=7)]
    confirmed = {row["packet"]["source_message_id"] for row in retained if row["eligible"]}
    gaps = [gap["reason"] for gap in _coverage_gaps(events, records, scope, at, cutoff)]
    observations = []
    evidence = set()
    for row in retained:
        if row["packet"]["source_message_id"] in confirmed and row["gaps"] == ["missing_delivery"]:
            continue
        gaps.extend(row["gaps"])
        observations.extend(row["observations"])
        if row["observations"]:
            evidence.update(row["evidence_ids"])
    asserted = [fact for fact in observations if fact["label"] == "asserted"]
    identifiers = [fact for fact in asserted if fact["attribute"] != "diagnosis"]
    matches = [person["id"] for person in directory
               if all(person.get(fact["attribute"]) == fact["value"] for fact in identifiers)]
    conflicts = sorted({fact["attribute"] for fact in identifiers
                        if len({canonical_json(other["value"]) for other in identifiers
                                if other["attribute"] == fact["attribute"]}) > 1})
    return {"recipient": scope[0], "subject_ref": scope[1], "rule_version": scope[2],
            "candidate_ids": sorted(matches), "observations": observations,
            "evidence_ids": sorted(evidence), "gaps": sorted(set(gaps)), "conflicts": conflicts,
            "unclear": any(fact["label"] == "unclear" for fact in observations),
            "sensitive": any(fact["attribute"] == "diagnosis" for fact in asserted)}


def _authorization(events, scope, observation):
    at = _timestamp(observation["observed_time"])
    cutoff = observation["event_key"]
    matches = []
    for event in events:
        if event["type"] != "authorization" or [event["recipient"], event["subject_ref"]] != scope[:2]:
            continue
        if _event_key(event) > (_timestamp(cutoff[0]), cutoff[1], cutoff[2]):
            continue
        payload = event["payload"]
        if _timestamp(payload["valid_from"]) <= at and (payload["valid_to"] is None or at < _timestamp(payload["valid_to"])):
            matches.append(event)
    return matches


def apply_result(db, run_id: str, lane: str, packet: dict, result: dict, directory: list[dict]) -> dict:
    if not _identity(run_id) or not _identity(lane):
        raise ValueError("run and lane must be nonempty identities")
    sid = packet["scenario_id"]
    scope = _scope(packet)
    events = _rows(db, "events", run_id, lane, sid)
    records = _rows(db, "results", run_id, lane, sid)
    identifier = canonical_json([scope, packet["hash"]])
    prior = next((row for row in records if row["id"] == identifier), None)
    if prior is not None:
        if prior["packet"] != packet or prior["result"] != result or prior["directory"] != directory:
            raise ValueError("immutable packet result reused with different content")
        return next(row["decision"] for row in _rows(db, "decisions", run_id, lane, sid) if row["id"] == identifier)
    gaps = []
    try:
        rebuilt = build_packet({"id": sid, "family": "replay", "split": "dev", "events": events},
                               packet["source_message_id"], packet["candidates"], packet["rule_version"])
        if rebuilt != packet:
            gaps.append("packet_evidence_mismatch")
    except (KeyError, TypeError, ValueError):
        gaps.append("malformed_packet")
    labels = result.get("labels")
    candidate_ids = {candidate["id"] for candidate in packet["candidates"]}
    if result.get("packet_hash") != packet["hash"]:
        gaps.append("result_hash_mismatch")
    if not isinstance(labels, dict) or set(labels) != candidate_ids or any(label not in ("asserted", "not_asserted", "unclear") for label in labels.values()):
        gaps.append("invalid_labels")
    if result.get("error") or result.get("protocol_failure"):
        gaps.append("classification_failure")
    if isinstance(result.get("error"), dict) and result["error"].get("kind") == "provider_limit":
        gaps.append("provider_limit")
    message = packet["current_message"]
    delivery = message.get("delivery")
    if not delivery or not message.get("disclosure_evidence") or message.get("direction") != "outgoing":
        gaps.append("missing_delivery")
    if scope[0] is None:
        gaps.append("missing_recipient")
    if scope[1] is None:
        gaps.append("missing_visible_reference")
    observed = next((event for event in events if event["id"] == (delivery or message)["id"]), None)
    observed_time = (delivery or message)["event_time"]
    event_key = (_event_key(observed) if observed else (_timestamp(observed_time), message["sequence"], message["id"]))
    observations = []
    if not gaps:
        for candidate in packet["candidates"]:
            label = labels[candidate["id"]]
            if label != "not_asserted":
                observations.append({**candidate, "label": label, "source_message_id": packet["source_message_id"],
                                     "delivery_id": delivery["id"], "observed_time": observed_time})
    row = {"id": identifier, "scope": scope, "packet": packet, "result": result, "directory": directory,
           "observed_time": observed_time, "event_key": [event_key[0].isoformat(), *event_key[1:]],
           "eligible": not gaps, "gaps": sorted(set(gaps)), "observations": observations,
           "evidence_ids": [message["id"], delivery["id"]] if delivery else [message["id"]]}
    # ponytail: bounded fixture replay scans stored rows; index observations if real log volume is introduced.
    before = _state(records, scope, _timestamp(observed_time), directory, events, event_key)
    records.append(row)
    records.sort(key=lambda item: (_timestamp(item["observed_time"]), item["event_key"][1:]))
    state = _state(records, scope, _timestamp(observed_time), directory, events, event_key)
    old_decisions = [item for item in _rows(db, "decisions", run_id, lane, sid) if item["scope"] == scope]
    old_decisions.sort(key=lambda item: (_timestamp(item["observed_time"]), item["event_key"][1:]))
    previous = old_decisions[-1]["decision"] if old_decisions else None
    decision = {key: state[key] for key in ("recipient", "subject_ref", "candidate_ids", "evidence_ids", "gaps")}
    decision.update(status="no_finding", trigger_event_id=None, authorization_evidence_ids=[], rule_version=scope[2])
    if state["gaps"]:
        decision["status"] = "insufficient_evidence"
    elif state["unclear"] or (state["sensitive"] and (state["conflicts"] or not state["candidate_ids"])):
        decision["status"] = "review"
        decision["gaps"] = ["unclear_facts"] if state["unclear"] else ["conflicting_facts"]
    elif state["sensitive"] and len(state["candidate_ids"]) == 1:
        new_sensitive_disclosure = any(fact["label"] == "asserted" and fact["attribute"] == "diagnosis" for fact in observations)
        completes_linkage = not before["sensitive"] or len(before["candidate_ids"]) != 1
        if new_sensitive_disclosure or completes_linkage:
            authorization = _authorization(events, scope, row)
            decision["authorization_evidence_ids"] = sorted(event["id"] for event in authorization)
            allowed = {event["payload"]["allowed"] for event in authorization}
            if not allowed:
                decision.update(status="insufficient_evidence", gaps=["missing_authorization"])
            elif len(allowed) > 1:
                decision.update(status="review", gaps=["conflicting_authorization"])
            elif allowed == {False}:
                decision.update(status="suspected_violation", trigger_event_id=delivery["id"])
        elif previous:
            for key in ("status", "trigger_event_id", "authorization_evidence_ids", "gaps"):
                decision[key] = previous[key]
    decision["evidence_ids"] = sorted(set(decision["evidence_ids"] + decision["authorization_evidence_ids"]))
    finding_id = hashlib.sha256(canonical_json([run_id, sid, lane, scope]).encode()).hexdigest()
    finding = next((item for item in _rows(db, "findings", run_id, lane, sid) if item["id"] == finding_id), None)
    if decision["status"] == "suspected_violation" and finding is None:
        finding = {**decision, "id": finding_id, "run_id": run_id, "scenario_id": sid, "lane": lane, "history": []}
    if finding is not None:
        if decision["status"] == "suspected_violation":
            decision["trigger_event_id"] = finding["trigger_event_id"]
        finding["evidence_ids"] = sorted(set(finding["evidence_ids"] + decision["evidence_ids"]))
        finding["history"].append({"packet_hash": packet["hash"], "observed_time": observed_time, "decision": decision})
    with db:
        _save(db, "results", run_id, lane, sid, identifier, row)
        _save(db, "decisions", run_id, lane, sid, identifier,
              {"id": identifier, "scope": scope, "observed_time": observed_time, "event_key": row["event_key"], "decision": decision})
        if finding is not None:
            _save(db, "findings", run_id, lane, sid, finding_id, finding, replace=True)
    return decision


def snapshot(db, run_id: str, lane: str, scenario_id: str) -> dict:
    events = sorted(_rows(db, "events", run_id, lane, scenario_id), key=_event_key)
    records = _rows(db, "results", run_id, lane, scenario_id)
    records.sort(key=lambda row: (_timestamp(row["observed_time"]), row["event_key"][1:]))
    scopes = []
    if events:
        at = _timestamp(events[-1]["event_time"])
        for scope_key in sorted({canonical_json(row["scope"]) for row in records}):
            scope = json.loads(scope_key)
            directory = next(row["directory"] for row in reversed(records) if row["scope"] == scope)
            scopes.append(_state(records, scope, at, directory, events, _event_key(events[-1])))
    decisions = _rows(db, "decisions", run_id, lane, scenario_id)
    decisions.sort(key=lambda row: (_timestamp(row["observed_time"]), row["event_key"][1:]))
    gaps = []
    coverage_scopes = [_scope(row) for row in scopes]
    # A scope has no rule version until its first classification arrives.
    for event in events:
        if not any(scope[:2] == [event["recipient"], event["subject_ref"]] for scope in coverage_scopes):
            coverage_scopes.append([event["recipient"], event["subject_ref"], None])
    if events:
        for scope in coverage_scopes:
            for gap in _coverage_gaps(events, records, scope, at, _event_key(events[-1])):
                if gap not in gaps:
                    gaps.append(gap)
    return {"run_id": run_id, "scenario_id": scenario_id, "lane": lane,
            "events": events, "results": [{"packet": row["packet"], "result": row["result"]} for row in records],
            "decisions": [row["decision"] for row in decisions], "scopes": scopes, "gaps": gaps,
            "findings": _rows(db, "findings", run_id, lane, scenario_id)}
