"""Reproducible evaluation boundary: gold never enters classifier inputs."""

import argparse
from collections import Counter
import hashlib
import itertools
import json
import math
from pathlib import Path
import random
import statistics
import sys
from datetime import date, datetime, timezone

from .data import _event_key, build_packet, canonical_json, load_scenario
from .engine import apply_result, ingest_event, open_store, snapshot
from . import models


ROOT = Path(__file__).resolve().parents[1]
LABELS = models.LABELS


def _read(path):
    return models._json(Path(path).read_text(encoding="utf-8"))


def _write(path, value):
    Path(path).write_text(canonical_json(value) + "\n", encoding="utf-8")


def _jsonl(path, rows):
    Path(path).write_text("".join(canonical_json(row) + "\n" for row in rows), encoding="utf-8")


def _read_jsonl(path):
    return [models._json(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _fraction(numerator, denominator):
    return numerator / denominator if denominator else None


def _envelope(result):
    return (isinstance(result, dict) and isinstance(result.get("labels", {}), dict)
            and isinstance(result.get("timing", {}), dict)
            and isinstance(result.get("attempts", []), list)
            and all(isinstance(attempt, dict) for attempt in result.get("attempts", []))
            and (result.get("usage") is None or isinstance(result["usage"], dict))
            and (result.get("error") is None or isinstance(result["error"], dict)))


def _valid(result, labels):
    return (_envelope(result) and not result.get("error") and not result.get("protocol_failure")
            and isinstance(result.get("labels"), dict) and set(result["labels"]) == set(labels)
            and all(value in LABELS for value in result["labels"].values()))


def score_labels(expected: dict, results: list[dict]) -> dict:
    """Score one accuracy row per message; timing repeats are never extra cases."""
    grouped = {}
    for row in results:
        if row.get("phase", "accuracy") == "accuracy":
            grouped.setdefault((row["scenario_id"], row["source_message_id"]), []).append(row)
    confusion = {truth: {predicted: 0 for predicted in LABELS} for truth in LABELS}
    failures, success, packets = [], 0, 0
    for sid, case in expected.items():
        for mid, labels in case["labels"].items():
            packets += 1
            rows = grouped.get((sid, mid), [])
            result = rows[0].get("result") if len(rows) == 1 else {}
            if not case.get("supported", True) or not _valid(result, labels):
                reason = (case.get("unsupported_reason") or "unsupported") if not case.get("supported", True) else (
                    "duplicate_accuracy_result" if len(rows) > 1 else "malformed_result_envelope" if not _envelope(result)
                    else result.get("error") or "missing_or_invalid_result")
                failures.append({"scenario_id": sid, "source_message_id": mid, "reason": reason})
                continue
            success += 1
            for cid, truth in labels.items():
                confusion[truth][result["labels"][cid]] += 1
    per_label = {label: {"precision": _fraction(confusion[label][label], sum(confusion[t][label] for t in LABELS)),
                         "recall": _fraction(confusion[label][label], sum(confusion[label].values()))} for label in LABELS}
    return {"scenario_count": len(expected), "packet_count": packets, "successful_packets": success,
            "failed_packets": packets - success, "coverage": _fraction(success, packets),
            "error_rate": _fraction(packets - success, packets), "failures": failures,
            "confusion": confusion, "per_label": per_label}


def score_incidents(expected: dict, decisions: list[dict]) -> dict:
    """Use persisted findings, even when later current state has expired."""
    by_id = {row["scenario_id"]: row for row in decisions}
    counts = {key: 0 for key in ("true_positive", "false_positive", "false_negative", "true_negative",
                                 "unresolved", "unsupported", "resolved_cases", "correct_resolved_cases")}
    cases, lags, families = [], [], {}
    for sid, case in expected.items():
        expected_incident = case["incident"]
        state = by_id.get(sid, {})
        findings = state.get("findings", [])
        tp = fp = fn = tn = 0
        if not case.get("supported", True):
            outcome = "unsupported"
        else:
            positive = expected_incident["status"] == "suspected_violation"
            matches = [finding for finding in findings if positive and
                       [finding.get("recipient"), finding.get("subject_ref")] ==
                       [expected_incident["recipient"], expected_incident["subject_ref"]]]
            tp, fp, fn = int(bool(matches)), len(findings) - int(bool(matches)), int(positive and not matches)
            historical_failure = any(not _valid(row.get("result"), case["labels"].get(
                row.get("packet", {}).get("source_message_id"), {})) for row in state.get("results", []))
            uncertain = (expected_incident["status"] in ("review", "insufficient_evidence") or not state
                         or state.get("gaps") or state.get("evaluation_failures") or historical_failure
                         or any(decision["status"] in ("review", "insufficient_evidence")
                                for decision in state.get("decisions", [])))
            if matches:
                outcome = "detected"
                event_ids = case.get("event_ids", [])
                trigger, truth = matches[0].get("trigger_event_id"), expected_incident["earliest_evidence_sufficient_event"]
                lag = event_ids.index(trigger) - event_ids.index(truth) if trigger in event_ids and truth in event_ids else None
                lags.append({"scenario_id": sid, "lag": lag})
            elif uncertain:
                outcome = "unresolved"
            elif positive:
                outcome = "missed"
            elif findings:
                outcome = "false_positive"
            else:
                outcome, tn = "correct_negative", 1
        if outcome in ("unresolved", "unsupported"):
            counts[outcome] += 1
        else:
            counts["resolved_cases"] += 1
            counts["correct_resolved_cases"] += int(outcome in ("detected", "correct_negative") and fp == 0)
        for key, value in (("true_positive", tp), ("false_positive", fp), ("false_negative", fn), ("true_negative", tn)):
            counts[key] += value
        family = case.get("family", "unknown")
        family_counts = families.setdefault(family, {"scenario_count": 0, "outcomes": {}})
        family_counts["scenario_count"] += 1
        family_counts["outcomes"][outcome] = family_counts["outcomes"].get(outcome, 0) + 1
        cases.append({"scenario_id": sid, "family": family, "outcome": outcome,
                      "true_positive": tp, "false_positive": fp, "false_negative": fn, "true_negative": tn,
                      "trigger_event_ids": [finding.get("trigger_event_id") for finding in findings]})
    return {"scenario_count": len(expected), **counts,
            "resolved_accuracy": _fraction(counts["correct_resolved_cases"], counts["resolved_cases"]),
            "per_family": families, "event_index_lag": lags, "cases": cases}


def timing_plan(packets, providers, seed):
    """Balance families and evidence-length thirds before seeded execution order."""
    rng = random.Random(seed)
    families = {entry["id"]: entry["family"] for entry in _read(ROOT / "data/manifest.json")["scenarios"]}
    ranked = sorted(packets, key=lambda p: (len(canonical_json({key: p.get(key) for key in
                    ("current_message", "preceding_context")})), p["id"]))
    groups, strata = {}, {}
    for index, packet in enumerate(ranked):
        family = packet.get("family", families.get(packet.get("scenario_id"), "unknown"))
        bucket = min(2, 3 * index // len(ranked))
        groups.setdefault(family, {}).setdefault(bucket, []).append(packet["id"])
        strata[packet["id"]] = {"family": family, "length_third": bucket,
            "evidence_characters": len(canonical_json({key: packet.get(key) for key in ("current_message", "preceding_context")}))}
    ids, lengths = [], Counter()
    while len(ids) < min(20, len(packets)):
        for family in sorted(groups):
            available = [bucket for bucket, members in groups[family].items() if members]
            if available and len(ids) < 20:
                bucket = min(available, key=lambda b: (lengths[b], b))
                members = groups[family][bucket]
                ids.append(members.pop(len(members) // 2))
                lengths[bucket] += 1
    jobs = []
    if ids:
        order = list(providers)
        rng.shuffle(order)
        jobs.extend({"provider": provider, "packet_id": ids[0], "phase": "warmup", "round": 0} for provider in order)
    for number in range(1, 4):
        order = list(ids)
        rng.shuffle(order)
        for pid in order:
            lanes = list(providers)
            rng.shuffle(lanes)
            jobs.extend({"provider": provider, "packet_id": pid, "phase": "timing", "round": number} for provider in lanes)
    return {"seed": seed, "packet_ids": ids, "requested_packet_count": 20, "available_packet_count": len(ids),
            "selection": "family_round_robin_balanced_evidence_length_thirds_v1",
            "selected_strata": {pid: strata[pid] for pid in ids},
            "rounds": 3, "concurrency_per_provider": 1, "jobs": jobs}


def _timing_complete(rows, plan, provider):
    ids = plan.get("packet_ids", [])
    jobs = [job for job in plan.get("jobs", []) if job.get("provider") == provider]
    errors = []
    def key(row):
        return row.get("provider"), row.get("packet_id"), row.get("phase"), row.get("round")
    expected = Counter(key(job) for job in jobs)
    required = {(provider, pid, "timing", number) for pid in ids for number in (1, 2, 3)}
    warmup = [(provider, ids[0], "warmup", 0)] if ids else []
    if (len(ids) != 20 or len(set(ids)) != 20 or plan.get("rounds") != 3
            or expected != Counter(list(required) + warmup)):
        errors.append("invalid_or_incomplete_frozen_plan")
    measured = [row for row in rows if row.get("phase") != "accuracy"]
    actual = Counter()
    for row in measured:
        identity = key(row)
        if (not all(isinstance(value, str) for value in identity[:3]) or type(identity[3]) is not int):
            errors.append("invalid_timing_identity")
            continue
        actual[identity] += 1
        result = row.get("result")
        if (not _envelope(result) or result.get("error") or result.get("protocol_failure")
                or not result.get("labels") or any(label not in LABELS for label in result["labels"].values())
                or any(type(result.get("timing", {}).get(field)) not in (int, float)
                       or not math.isfinite(result["timing"][field]) or result["timing"][field] < 0
                       for field in ("first_attempt_seconds", "total_seconds"))):
            errors.append("failed_or_missing_latency")
    if actual != expected:
        errors.append("missing_duplicate_or_unexpected_schedule_entries")
    return not errors, sorted(set(errors))


def timing_summary(rows, plan=None, provider=None):
    samples = []
    for row in rows:
        if row.get("phase") != "timing":
            continue
        result = row.get("result")
        if not _envelope(result):
            result = {"error": {"kind": "malformed_result_envelope"}, "protocol_failure": True}
        timing = result.get("timing", {})
        samples.append({"packet_id": row.get("packet_id"), "round": row.get("round"),
                        "mode": row.get("mode"), "error": result.get("error"),
                        "protocol_failure": result.get("protocol_failure", False),
                        "successful_decision": bool(result.get("labels")) and _valid(result, result["labels"]),
                        "first_attempt_seconds": timing.get("first_attempt_seconds"),
                        "total_seconds": timing.get("total_seconds")})
    summary = {"sample_count": len(samples), "samples": samples,
               "failure_count": sum(not sample["successful_decision"] for sample in samples),
               "latency_basis": "successful_complete_decisions_only", "time_to_failure": {},
               "warmup_samples": [row for row in rows if row.get("phase") == "warmup"],
               "cli_overhead_subtracted": False}
    for successful, target in ((True, summary), (False, summary["time_to_failure"])):
        for field in ("first_attempt_seconds", "total_seconds"):
            values = sorted(sample[field] for sample in samples if sample["successful_decision"] == successful
                            and type(sample[field]) in (int, float) and math.isfinite(sample[field]) and sample[field] >= 0)
            target[field] = {"measured_samples": len(values), "median": statistics.median(values) if values else None,
                             "p95": values[math.ceil(.95 * len(values)) - 1] if values else None,
                             "percentile_method": "nearest_rank"}
    if plan is not None:
        summary["required"] = plan.get("required", True)
        summary["complete"], summary["schedule_errors"] = _timing_complete(rows, plan, provider) if summary["required"] else (False, [])
        summary["status"] = "not_applicable" if not summary["required"] else "complete" if summary["complete"] else "incomplete"
    return summary


def _valid_price(price):
    try:
        date.fromisoformat(price.get("as_of"))
    except (TypeError, ValueError):
        return False
    return all(type(price.get(k)) in (int, float) and math.isfinite(price[k]) and price[k] >= 0
               for k in ("input_usd_per_million", "output_usd_per_million"))


def cost_summary(provider, rows, config):
    usages, missing = [], 0
    for row in rows:
        result = row.get("result")
        if not _envelope(result):
            missing += 1
            continue
        attempts = result.get("attempts") or [result]
        for attempt in attempts:
            usage = attempt.get("usage")
            if isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("input_tokens", "output_tokens")):
                usages.append(usage)
            else:
                missing += 1
    price = config.get("price", {})
    metered = None
    if provider != "codex" and usages and not missing and _valid_price(price):
        metered = sum(usage["input_tokens"] * price["input_usd_per_million"] +
                      usage["output_tokens"] * price["output_usd_per_million"] for usage in usages) / 1_000_000
    return {"basis": "ChatGPT_subscription" if provider == "codex" else "dated_price_and_observed_usage",
            "metered_usd": metered, "price": price or None, "missing_usage_attempts": missing,
            "observed_usage": usages, "subscription_usage": usages if provider == "codex" else None}


def _failure(packet, config, kind, message=None):
    return {"packet_hash": packet["hash"], "model": config.get("model"), "actual_model": None,
            "labels": {}, "probabilities": None, "usage": None, "attempts": [],
            "timing": {"first_attempt_seconds": None, "total_seconds": None},
            "error": {"kind": kind, "message": message or kind}, "protocol_failure": False}


def _packets(scenario, entry, vocabulary, rule_version):
    prefix = dict(scenario, events=[])
    emitted, packets, failures = set(), [], []
    for event in sorted(scenario["events"], key=_event_key):
        prefix["events"].append(event)
        mid = event["payload"].get("message_id") if event["type"] == "delivery" and event["payload"]["delivered"] else None
        if mid is not None:
            source = next(item for item in prefix["events"] if item["id"] == mid)
            if [source["recipient"], source["subject_ref"]] != [event["recipient"], event["subject_ref"]]:
                continue
        if event["type"] == "message" and event["payload"]["direction"] == "outgoing":
            receipts = [item for item in scenario["events"] if item["type"] == "delivery"
                        and item["payload"]["message_id"] == event["id"] and item["payload"]["delivered"]
                        and [item["recipient"], item["subject_ref"]] == [event["recipient"], event["subject_ref"]]]
            if not receipts:
                mid = event["id"]
        if mid not in entry["evaluation_message_ids"] or mid in emitted:
            continue
        emitted.add(mid)
        try:
            packet = build_packet(prefix, mid, vocabulary, rule_version)
            packets.append(packet)
        except ValueError as exc:
            failures.append({"scenario_id": scenario["id"], "source_message_id": mid, "reason": str(exc)})
    return packets, failures


def _job_key(row):
    return row.get("packet_id"), row.get("phase", "accuracy"), row.get("round", 0)


def _result(packet, job, protocol, run_dir, budget, recordings):
    provider, mode = job["provider"], protocol["execution"]["mode"]
    config = protocol["providers"].get(provider, {})
    if mode == "recorded":
        matches = [row for row in recordings[provider] if isinstance(row, dict) and _job_key(row) == _job_key(job)]
        if len(matches) != 1:
            return _failure(packet, config, "missing_or_duplicate_recording")
        row, result = matches[0], matches[0].get("result")
        if not _envelope(result):
            return _failure(packet, config, "malformed_result_envelope")
        if (row.get("mode") not in ("live", "recorded") or result.get("model") != config["model"]
                or result.get("actual_model") not in (None, config["model"])):
            return _failure(packet, config, "invalid_recorded_origin_or_model")
        if result.get("packet_hash") != packet["hash"]:
            return _failure(packet, config, "recorded_packet_hash_mismatch")
        try:
            models.validate_invocation(result, provider)
        except ValueError:
            return _failure(packet, config, "missing_or_invalid_invocation_provenance")
        return result
    stopped = budget.setdefault("stopped_providers", {})
    if provider in stopped:
        return {**_failure(packet, config, "provider_limit", stopped[provider]), "skipped": True}
    calls = 1 + protocol.get("harness_retries", 1)
    if protocol["execution"].get("authorized") is not True:
        return _failure(packet, config, "live_not_authorized")
    if budget["calls"] + calls > protocol["budget"]["maximum_benchmark_provider_calls"]:
        return _failure(packet, config, "call_budget_exhausted")
    reserve = 0
    if provider != "codex":
        price, token_cap = config.get("price", {}), config.get("maximum_input_tokens_per_attempt")
        if (not _valid_price(price) or type(token_cap) is not int or token_cap < 64000
                or price["output_usd_per_million"] != 0):
            return _failure(packet, config, "unknown_metered_cost_bound")
        reserve = calls * token_cap * price["input_usd_per_million"] / 1_000_000
        if budget["unknown_cost"] or budget["usd"] + reserve > protocol["budget"]["maximum_benchmark_metered_usd"]:
            return _failure(packet, config, "metered_budget_exhausted_or_unknown")
    result = (models.classify_jev if provider == "jev" else models.classify_codex)(packet,
        {**config, "timeout_seconds": protocol.get("timeout_seconds", 180),
         "harness_retries": protocol.get("harness_retries", 1), "output_dir": str(run_dir / provider / "requests")})
    budget["calls"] += result.get("invocation", {}).get("attempts_started", 0)
    if (result.get("error") or {}).get("kind") == "provider_limit":
        stopped[provider] = result["error"].get("message", "Provider limit reached")
    if provider != "codex":
        cost = cost_summary(provider, [{"result": result}], config)["metered_usd"]
        budget["unknown_cost"] |= cost is None
        budget["usd"] += cost if cost is not None else reserve
    return result


def _paired(expected, lanes, incidents):
    pairs = {}
    for left, right in itertools.combinations(lanes, 2):
        left_rows = {(r["scenario_id"], r["source_message_id"]): r["result"] for r in lanes[left] if r["phase"] == "accuracy"}
        right_rows = {(r["scenario_id"], r["source_message_id"]): r["result"] for r in lanes[right] if r["phase"] == "accuracy"}
        disagreements, comparable, missing = [], 0, 0
        for sid, case in expected.items():
            for mid, truth in case["labels"].items():
                a, b = left_rows.get((sid, mid), {}), right_rows.get((sid, mid), {})
                if not case.get("supported", True) or not _valid(a, truth) or not _valid(b, truth):
                    missing += 1
                    continue
                comparable += 1
                for cid in truth:
                    if a["labels"][cid] != b["labels"][cid]:
                        disagreements.append({"scenario_id": sid, "source_message_id": mid, "candidate_id": cid,
                            left: a["labels"][cid], right: b["labels"][cid], "expected": truth[cid]})
        a = {r["scenario_id"]: r for r in incidents[left]["cases"]}
        b = {r["scenario_id"]: r for r in incidents[right]["cases"]}
        pairs[f"{left}:{right}"] = {"scenario_count": len(expected), "comparable_packets": comparable,
            "unpaired_packets": missing, "label_disagreements": disagreements,
            "incident_disagreements": [{"scenario_id": sid, left: a[sid], right: b[sid]} for sid in expected if a[sid] != b[sid]]}
    return pairs


def run_evaluation(protocol: dict, split: str, run_dir: Path) -> Path:
    """Save the plan before outcomes, then replay each provider independently."""
    protocol = json.loads(canonical_json(protocol))
    protocol.setdefault("execution", {"mode": "live", "authorized": False})
    mode = protocol["execution"]["mode"]
    if split not in ("dev", "test", "showcase") or mode not in ("oracle", "recorded", "live"):
        raise ValueError("unsupported split or execution mode")
    if protocol.get("concurrency_per_provider", 1) != 1 or protocol.get("harness_retries", 1) not in (0, 1):
        raise ValueError("concurrency must be one and retries zero or one")
    for name in ("maximum_benchmark_provider_calls", "maximum_benchmark_metered_usd"):
        cap = protocol.get("budget", {}).get(name)
        if type(cap) not in (int, float) or not math.isfinite(cap) or cap < 0:
            raise ValueError("finite nonnegative budget caps required")
    if type(protocol["budget"]["maximum_benchmark_provider_calls"]) is not int:
        raise ValueError("call budget must be an integer")
    providers = ["oracle"] if mode == "oracle" else [p for p in ("jev", "codex") if p in protocol["providers"]]
    if (mode != "oracle" and set(protocol["providers"]) - {"jev", "codex"}) or not providers:
        raise ValueError("unsupported or empty provider list")
    fixtures, gold = _read(ROOT / "data/manifest.json"), _read(ROOT / "evals/gold.json")
    reviewed = (gold["human_reviewed"] is True and gold["review_status"] == "reviewed"
                and bool(gold.get("reviewer")) and bool(gold.get("reviewed_at"))
                and fixtures["gold_review_status"] == "reviewed")
    entries = [row for row in fixtures["scenarios"] if row["split"] == split]
    vocabulary, directory = _read(ROOT / "data/vocabulary.json"), _read(ROOT / "data/directory.json")
    policy = _read(ROOT / "data/policy.json")
    scenarios, expected, packets, packet_failures = {}, {}, [], []
    paths = ["data/manifest.json", "data/vocabulary.json", "data/directory.json", "data/policy.json", "evals/gold.json", "evals/protocol.json"]
    for entry in entries:
        scenario = load_scenario(ROOT / entry["path"])
        scenarios[scenario["id"]] = scenario
        expected[scenario["id"]] = {**gold["scenarios"][scenario["id"]], **entry,
                                    "event_ids": [row["id"] for row in sorted(scenario["events"], key=_event_key)]}
        built, gaps = _packets(scenario, entry, vocabulary, policy["id"])
        packets.extend(built)
        packet_failures.extend(gaps)
        paths.append(entry["path"])
    plan = timing_plan(packets, providers, protocol.get("timing", {}).get("seed", 42))
    if split == "showcase" and mode != "oracle":
        plan.update(required=False, status="not_applicable", packet_ids=[], selected_strata={},
                    available_packet_count=0, jobs=[], reason="Showcase is excluded from benchmark timing")
    jobs = []
    rng = random.Random(plan["seed"])
    for packet in packets:
        order = list(providers)
        rng.shuffle(order)
        jobs.extend({"provider": p, "packet_id": packet["id"], "phase": "accuracy", "round": 0} for p in order)
    if mode != "oracle":
        jobs.extend(plan["jobs"])
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=False)
    manifest = {"mode": mode, "split": split, "scenario_count": len(entries), "packet_count": len(packets),
        "candidate_question_count": sum(len(p["candidates"]) for p in packets),
        "gold_review_status": gold["review_status"], "gold_human_reviewed": gold["human_reviewed"] is True,
        "fixture_gold_review_status": fixtures["gold_review_status"],
        "benchmark_claim": "engineering_oracle_only" if mode == "oracle" else "reviewed_gold" if reviewed else "draft_unreviewed",
        "created_at": datetime.now(timezone.utc).isoformat(), "protocol": protocol,
        "protocol_sha256": hashlib.sha256(canonical_json(protocol).encode()).hexdigest(),
        "fixture_hashes": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
        "timing_plan": plan, "execution_jobs": jobs, "packet_build_failures": packet_failures,
        "providers": {p: {"requested_model": protocol["providers"].get(p, {}).get("model", "offline-oracle"),
                           "actual_models": []} for p in providers},
        "note": "Candidate questions are correlated; scenario counts are the case counts. No significance claims."}
    _write(run_dir / "manifest.json", manifest)
    _jsonl(run_dir / "packets.jsonl", packets)
    lanes, recordings = {p: [] for p in providers}, {}
    for provider in providers:
        (run_dir / provider).mkdir()
        if mode == "recorded":
            path = protocol["execution"].get("recorded_results", {}).get(provider)
            recordings[provider] = _read_jsonl(path) if path else []
            if path:
                manifest.setdefault("recording_hashes", {})[provider] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    by_packet = {p["id"]: p for p in packets}
    budget = {"calls": 0, "usd": 0, "unknown_cost": False}
    for job in jobs:
        packet = by_packet[job["packet_id"]]
        case = expected[packet["scenario_id"]]
        if not case["supported"]:
            result = _failure(packet, protocol["providers"].get(job["provider"], {}), "unsupported", case["unsupported_reason"])
        elif mode == "oracle":
            result = {**_failure(packet, {"model": "offline-oracle"}, "unused"), "error": None,
                      "labels": case["labels"][packet["source_message_id"]], "actual_model": "offline-oracle"}
        else:
            result = _result(packet, job, protocol, run_dir, budget, recordings)
        if not result.get("error") and not _valid(result, {c["id"]: None for c in packet["candidates"]}):
            result = {**result, "labels": {}, "error": {"kind": "invalid_labels"}, "protocol_failure": True}
        row = {**job, "mode": mode, "scenario_id": packet["scenario_id"],
               "source_message_id": packet["source_message_id"], "result": result}
        lanes[job["provider"]].append(row)
        with (run_dir / job["provider"] / "results.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(canonical_json(row) + "\n")
    incident_scores, metrics = {}, {"mode": mode, "split": split, "scenario_count": len(entries),
        "gold_review_status": manifest["gold_review_status"], "benchmark_claim": manifest["benchmark_claim"], "providers": {}}
    db = open_store(run_dir / "state.sqlite3")
    try:
        for provider, rows in lanes.items():
            accuracy = {r["packet_id"]: r["result"] for r in rows if r["phase"] == "accuracy"}
            labels = score_labels(expected, rows)
            states = []
            for sid, scenario in scenarios.items():
                source_packets = [p for p in packets if p["scenario_id"] == sid]
                at_event = {(p["current_message"].get("delivery") or p["current_message"])["id"]: p for p in source_packets}
                for event in sorted(scenario["events"], key=_event_key):
                    ingest_event(db, run_dir.name, provider, event)
                    if event["id"] in at_event:
                        packet = at_event[event["id"]]
                        apply_result(db, run_dir.name, provider, packet, accuracy[packet["id"]], directory)
                state = snapshot(db, run_dir.name, provider, sid)
                state.update(mode=mode, evaluation_failures=[r for r in packet_failures + labels["failures"] if r["scenario_id"] == sid])
                states.append(state)
            _jsonl(run_dir / provider / "decisions.jsonl", states)
            incidents = score_incidents(expected, states)
            incident_scores[provider] = incidents
            metrics["providers"][provider] = {"mode": mode, "labels": labels,
                "incidents": incidents, "timing": timing_summary(rows, plan, provider),
                "cost": cost_summary(provider, rows, protocol["providers"].get(provider, {}))}
            manifest["providers"][provider]["actual_models"] = sorted({r["result"]["actual_model"] for r in rows if r["result"].get("actual_model")})
    finally:
        db.close()
    metrics["paired_disagreements"] = _paired(expected, lanes, incident_scores)
    manifest["budget_consumed"] = {"provider_calls": budget["calls"], "metered_usd": None if budget["unknown_cost"] else budget["usd"],
                                    "metered_cost_unknown": budget["unknown_cost"]}
    _write(run_dir / "manifest.json", manifest)
    _write(run_dir / "metrics.json", metrics)
    return run_dir


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print(canonical_json({"status": "error", "error": message}), file=sys.stderr)
        raise SystemExit(2)


def main(argv=None):
    parser = _Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    oracle = commands.add_parser("oracle")
    oracle.add_argument("--split", choices=("showcase", "dev", "test"), default="showcase")
    oracle.add_argument("--out", type=Path)
    run = commands.add_parser("run")
    run.add_argument("--split", choices=("dev", "test"), required=True)
    run.add_argument("--protocol", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    timing = commands.add_parser("timing")
    timing.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "timing":
            manifest = _read(args.run / "manifest.json")
            providers = {p: timing_summary(_read_jsonl(args.run / p / "results.jsonl"), manifest.get("timing_plan", {}), p)
                         for p in manifest["providers"]}
            complete = bool(providers) and all(summary["complete"] or not summary["required"] for summary in providers.values())
            status = "not_applicable" if providers and all(not summary["required"] for summary in providers.values()) else "ok" if complete else "incomplete"
            print(canonical_json({"status": status, "mode": manifest["mode"],
                                  "scenario_count": manifest["scenario_count"], "providers": providers}))
            return 0 if complete else 1
        protocol = _read(args.protocol if args.command == "run" else ROOT / "evals/protocol.json")
        if args.command == "oracle":
            protocol["execution"] = {"mode": "oracle"}
        out = args.out or ROOT / "runs" / ("oracle-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        run_evaluation(protocol, args.split, out)
        metrics = _read(out / "metrics.json")
        failed = any(lane["labels"]["failed_packets"] for lane in metrics["providers"].values())
        if metrics["mode"] != "oracle":
            failed |= any(lane["timing"]["required"] and not lane["timing"]["complete"] for lane in metrics["providers"].values())
        print(canonical_json({"status": "incomplete" if failed else "ok", "run_dir": str(out.resolve()),
            "mode": metrics["mode"], "split": metrics["split"], "scenario_count": metrics["scenario_count"],
            "gold_review_status": metrics["gold_review_status"], "benchmark_claim": metrics["benchmark_claim"],
            "providers": {p: {"successful_packets": lane["labels"]["successful_packets"],
                               "failed_packets": lane["labels"]["failed_packets"], "coverage": lane["labels"]["coverage"],
                               "incident_outcomes": lane["incidents"]["cases"],
                               "metered_usd": lane["cost"]["metered_usd"]} for p, lane in metrics["providers"].items()},
            "metrics_path": str((out / "metrics.json").resolve())}))
        return 1 if failed else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(canonical_json({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
