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


def _legacy_run_evaluation(protocol: dict, split: str, run_dir: Path) -> Path:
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


def _legacy_main(argv=None):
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


# Temporary v1 functions above remain for current consumers/tests until Task 6.

from decimal import Decimal
from .data import build_snapshot, derive_triggers, load_policies, source_map
from .engine import enqueue_snapshot, get_snapshot_results, run_next, _checked_result, _invocation_calls
from .policy_cost import RATE_CARDS, estimate_attempt_cost, normalize_usage, summarize_cost, usd

POLICY_ROOT = ROOT / 'data/policies-v2'
CORE_POLICIES = {'refund-approval', 'treatment-claims', 'cumulative-health-disclosure', 'credential-disclosure'}
ASSESSMENT_LABELS = ('violation_supported', 'no_violation_supported', 'insufficient_evidence', 'ambiguous')


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode('utf-8')).hexdigest()


def _validate_protocol(protocol):
    for key, expected in [('seed', 42), ('harness_retries', 0), ('timeout_seconds', 180), ('global_concurrency', 1)]:
        if protocol.get(key) != expected:
            raise ValueError(f'fixed protocol requires {key}={expected}')
    if set(protocol.get('providers', {})) != {'jev', 'codex'}:
        raise ValueError('both pinned model providers are required')
    for provider, model, effort in [('jev', 'jev-1.13.0', None), ('codex', 'gpt-5.6-sol', 'high')]:
        config = protocol['providers'][provider]
        if config.get('model') != model or config.get('reasoning_effort') != effort:
            raise ValueError('model/effort must match the fixed protocol; substitution is forbidden')
        if config.get('harness_retries', 0) != 0 or config.get('timeout_seconds', 180) != 180:
            raise ValueError('provider overrides cannot change retries/timeout')


def build_schedule(split: str, manifest: dict, protocol: dict) -> list[dict]:
    """Read fixtures; one row per derived trigger, never speculative calls."""
    _validate_protocol(protocol)
    if split not in ('smoke', 'evaluation', 'showcase'):
        raise ValueError('unsupported policy split')
    policies, rows = load_policies(POLICY_ROOT), []
    for entry in sorted(manifest['scenarios'], key=lambda e: e['id']):
        if entry['split'] != split:
            continue
        scenario = load_scenario(POLICY_ROOT / entry['path'])
        for trigger_id in derive_triggers(scenario):
            packet = build_snapshot(scenario, trigger_id, policies)
            request = models.build_request('selection', packet)
            rows.append({'scenario_id': entry['id'], 'trigger_event_id': trigger_id,
                         'snapshot_id': packet['hash'], 'fixture_path': entry['path'],
                         'fixture_hash': _hash(scenario), 'provider_order': ['jev', 'codex'],
                         'selection_calls_per_provider': 1, 'assessment_calls_per_provider': [0, 1],
                         'selection_packet_bytes': len(canonical_json(request['packet']).encode('utf-8')),
                         'selection_request_bytes': len(canonical_json(request).encode('utf-8')),
                         'selection_request_hash': request['request_hash'],
                         'observed_at': packet['cutoff']['observed_at'], 'sequence': packet['cutoff']['sequence']})
    return sorted(rows, key=lambda r: (r['observed_at'], r['sequence'], r['trigger_event_id']))


def _plan_summary(schedule, split):
    count = len(schedule)
    return {'split': split, 'scenario_count': len({r['scenario_id'] for r in schedule}),
            'trigger_count': count, 'selection_calls_per_provider': count,
            'assessment_calls_per_provider': [0, count], 'calls_per_provider': [count, 2*count],
            'calls_all_providers': [2*count, 4*count], 'schedule': schedule,
            'note': 'Conditional bounds before failures or budget stops; actual calls are T+A. No timing-only calls.'}


def _job_attempt_costs(job, rate_card, mode):
    costs = []
    for saved in job['attempts']:
        body = saved['body']
        result = body.get('result') or {}
        attempts = [a for a in result.get('attempts', []) if a.get('invocation', {}).get('started') is True]
        # Neither a guard label nor a zero counter proves non-dispatch without
        # a result envelope. Keep absent evidence unknown, including retry history.
        if not attempts and (saved['new_calls'] or body.get('result') is None):
            attempts = [{} for _ in range(max(1, saved['new_calls']))]
        for attempt in attempts:
            usage = normalize_usage(job['provider'], attempt.get('usage'), result.get('cli_version'))
            cost = estimate_attempt_cost(job['provider'], usage, rate_card)
            cost.update(replayed=bool(body.get('replayed')), mock=mode == 'mock',
                        stage=job['stage'], job_id=job['id'], attempt_number=attempt.get('number'),
                        raw_usage=attempt.get('raw_usage', attempt.get('usage')),
                        normalized_usage=usage, wall_seconds=attempt.get('wall_seconds'),
                        error=attempt.get('error'))
            costs.append(cost)
    return costs


def _budget_guard(db, row, config):
    if config['mode'] != 'live' or row['provider'] != 'jev':
        return None
    verification = config.get('rate_verification', {}).get('jev', {})
    if verification.get('verified_on') != date.today().isoformat():
        return {'kind': 'rate_not_verified', 'message': 'Recheck published Jev rates on the live run date before dispatch'}
    card, spent = config['rate_cards']['jev'], Decimal(0)
    maximum = config['providers']['jev'].get('maximum_input_tokens_per_attempt')
    reservation = estimate_attempt_cost('jev', {'input_tokens': maximum, 'output_tokens': 0}, card)
    if reservation['amount_usd'] is None or type(maximum) is not int or maximum < 64000 or Decimal(card['output']) != 0:
        return {'kind': 'unknown_reservation', 'message': 'Jev reservation requires verified rates, documented maximum input and zero output rate'}
    for saved in db.execute('SELECT a.body,a.new_calls FROM policy_attempts a JOIN policy_jobs j ON j.id=a.job_id WHERE j.run_id=? AND j.provider=?', (row['run_id'], 'jev')):
        if not saved['new_calls']:
            continue
        result = json.loads(saved['body']).get('result') or {}
        attempts = [a for a in result.get('attempts', []) if a.get('invocation', {}).get('started')]
        if len(attempts) != saved['new_calls']:
            return {'kind': 'unknown_metered_usage', 'message': 'Unaccounted Jev invocation stops further paid calls'}
        for attempt in attempts:
            cost = estimate_attempt_cost('jev', attempt.get('usage'), card)
            if cost['amount_usd'] is None:
                return {'kind': 'unknown_metered_usage', 'message': 'Unknown Jev attempt cost stops further paid calls'}
            spent += Decimal(cost['amount_usd'])
    reserve = Decimal(reservation['amount_usd'])
    if spent + reserve > Decimal(str(config['metered_cost_cap_usd'])):
        return {'kind': 'metered_cost_cap', 'message': 'Remaining cap cannot reserve the worst-case Jev attempt'}
    return None


def _mock_classify(request, provider, config):
    """Deterministic select-none integration baseline; never invokes a provider."""
    invocation = {'provider': provider, 'transport': 'http' if provider == 'jev' else 'process'}
    return {'request_hash': request['request_hash'], 'packet_hash': request['packet']['hash'],
            'stage': request['stage'], 'model': config['model'], 'reasoning_effort': config['reasoning_effort'],
            'answers': {q['id']: 'not_relevant' if request['stage'] == 'selection' else 'no_violation_supported' for q in request['questions']},
            'error': None, 'protocol_failure': False, 'usage': None,
            'invocation': dict(invocation, attempts_started=0),
            'attempts': [{'invocation': dict(invocation, started=False)}], 'timing': {}}


def run_evaluation(protocol: dict, split: str, run_dir: Path, scenario_id: str | None = None, recordings=None) -> Path:
    if protocol.get('version') != 'policy-protocol-v2':
        return _legacy_run_evaluation(protocol, split, run_dir)
    schedule = build_schedule(split, _read(POLICY_ROOT / 'manifest.json'), protocol)
    if scenario_id is not None:
        schedule = [row for row in schedule if row['scenario_id'] == scenario_id]
        if not schedule:
            raise ValueError('unknown scenario in requested split')
    if run_dir.exists():
        raise ValueError('run directory already exists; use a new path')
    policies = load_policies(POLICY_ROOT)
    gold = _read(ROOT / 'evals/policy-v2-gold.json')
    cards = protocol.get('rate_cards', RATE_CARDS)
    if not schedule:
        raise ValueError('cannot freeze prompts without a fixture snapshot')
    first = schedule[0]
    prompt_snapshot = build_snapshot(load_scenario(POLICY_ROOT / first['fixture_path']), first['trigger_event_id'], policies)
    policy_ids = [p['policy_id'] for p in policies['policies']]
    # Freeze every question for both stages before selection outcomes exist.
    prompt_definitions = {stage: models.build_request(stage, prompt_snapshot,
                          policy_ids if stage == 'assessment' else None)['questions']
                          for stage in ('selection', 'assessment')}
    manifest = {'schema_version': 'policy-run-v2', 'run_id': run_dir.name, 'split': split,
                'mode': protocol.get('execution', {}).get('mode', 'live'), 'protocol': protocol,
                'scenario_count': len({r['scenario_id'] for r in schedule}), 'trigger_count': len(schedule),
                'schedule': schedule, 'rate_cards': cards,
                'policy_ids': policy_ids, 'prompt_definitions': prompt_definitions,
                'hashes': {'fixtures': _hash([{k: r[k] for k in ('scenario_id', 'trigger_event_id', 'fixture_hash', 'snapshot_id')} for r in schedule]),
                           'policies': policies['hash'], 'prompts': _hash(prompt_definitions),
                           'models': _hash(protocol['providers']), 'gold': _hash(gold), 'protocol': _hash(protocol)}}
    run_dir.mkdir(parents=True)
    _write(run_dir / 'manifest.json', manifest)
    _write(run_dir / 'gold.json', gold)  # Offline scoring artifact only; never passed into runtime.
    config = dict(protocol.get('execution', {}), providers={p: dict(c, timeout_seconds=180, harness_retries=0, output_dir=str(run_dir / 'raw')) for p, c in protocol['providers'].items()},
                  rate_cards=cards, rate_verification=protocol.get('rate_verification', {}), dispatch_guard=_budget_guard)
    if recordings is not None:
        config['recordings'] = recordings
    snapshots, mappings = [], []
    db = open_store(run_dir / 'run.sqlite3')
    try:
        for item in schedule:
            scenario = load_scenario(POLICY_ROOT / item['fixture_path'])
            packet = build_snapshot(scenario, item['trigger_event_id'], policies)
            if packet['hash'] != item['snapshot_id'] or _hash(scenario) != item['fixture_hash']:
                raise ValueError('fixture changed after freezing schedule')
            enqueue_snapshot(db, run_dir.name, packet)
            mappings.append({'snapshot_id': packet['hash'], 'source_map_ref': packet['source_map_ref'], 'source_map': source_map(scenario, item['trigger_event_id'])})
        classifier = _mock_classify if config.get('mode') == 'mock' else models.classify
        while run_next(db, run_dir.name, config, classifier) is not None:
            pass
        snapshots = [get_snapshot_results(db, run_dir.name, item['snapshot_id']) for item in schedule]
    finally:
        db.close()
    _jsonl(run_dir / 'source-maps.jsonl', mappings)
    _jsonl(run_dir / 'snapshots.jsonl', snapshots)
    _write(run_dir / 'metrics.json', score_run(run_dir, gold))
    return run_dir


def _ratio(n, d):
    return n / d if d else None


def _classification(pairs, labels):
    confusion = {a: {b: 0 for b in labels} for a in labels}
    for actual, predicted in pairs:
        confusion[actual][predicted] += 1
    f1 = []
    for label in labels:
        tp = confusion[label][label]
        denominator = sum(confusion[label].values()) + sum(row[label] for row in confusion.values())
        if denominator:
            f1.append(2*tp/denominator)
    positive = 'violation_supported'
    return {'confusion': confusion, 'macro_f1': statistics.mean(f1) if f1 else None,
            'violation_precision': _ratio(confusion[positive][positive], sum(row[positive] for row in confusion.values())),
            'violation_recall': _ratio(confusion[positive][positive], sum(confusion[positive].values()))}


def _assessment_score(rows):
    pairs = [(r['gold']['assessment'], r['assessment']) for r in rows if r['assessment'] in ASSESSMENT_LABELS]
    return {**_classification(pairs, ASSESSMENT_LABELS), 'eligible': len(rows), 'completed': len(pairs),
            'failures': len(rows)-len(pairs), 'coverage': _ratio(len(pairs), len(rows)),
            'failure_rate': _ratio(len(rows)-len(pairs), len(rows)),
            'unresolved_rate': _ratio(sum(r['assessment'] in (None, 'ambiguous', 'insufficient_evidence') for r in rows), len(rows))}


def _selection_score(rows):
    known = [r for r in rows if r['gold']['selection'] != 'uncertain']
    complete = [r for r in known if r['selection'] is not None]
    tp = sum(r['gold']['selection'] == 'relevant' and r['selected'] for r in complete)
    confusion = {a: {b: 0 for b in ('relevant', 'not_relevant', 'uncertain')} for a in ('relevant', 'not_relevant', 'uncertain')}
    for r in rows:
        if r['selection'] is not None:
            confusion[r['gold']['selection']][r['selection']] += 1
    groups = {}
    for r in known:
        groups.setdefault(r['snapshot_id'], []).append(r)
    exact_eligible = [g for g in groups.values() if all(r['selection'] is not None for r in g)]
    exact = sum(all(r['selected'] == (r['gold']['selection'] == 'relevant') for r in group) for group in exact_eligible)
    return {'policy_labels': len(rows), 'completed_labels': sum(r['selection'] is not None for r in rows),
            'failures': len({r['snapshot_id'] for r in rows if r['selection'] is None}),
            'precision': _ratio(tp, sum(r['selected'] for r in complete)),
            'recall': _ratio(tp, sum(r['gold']['selection'] == 'relevant' for r in complete)),
            'coverage': _ratio(len(complete), len(known)), 'confusion': confusion,
            'false_exclusions': sum(r['gold']['selection'] == 'relevant' and not r['selected'] for r in complete),
            'uncertainty_frequency': _ratio(sum(r['selection'] == 'uncertain' for r in rows), sum(r['selection'] is not None for r in rows)),
            'exact_set_matches': exact, 'exact_set_denominator': len(exact_eligible),
            'exact_set_accuracy': _ratio(exact, len(exact_eligible)),
            'exact_set_basis': 'definite gold applicability only; gold-uncertain labels reported separately'}


def _detection_score(rows):
    positive = [r for r in rows if r['gold']['selection'] == 'relevant' and r['gold']['assessment'] == 'violation_supported']
    alerts = [r for r in rows if r['selected'] and r['assessment'] == 'violation_supported' and r['gold']['selection'] != 'uncertain']
    tp = sum(r in positive for r in alerts)
    routing = sum(r['selection'] is not None and not r['selected'] for r in positive)
    judgment = sum(r['selected'] and r['assessment'] in ASSESSMENT_LABELS and r['assessment'] != 'violation_supported' for r in positive)
    gaps = len(positive)-tp-routing-judgment
    return {'expected_violations': len(positive), 'true_alerts': tp, 'false_alerts': len(alerts)-tp,
            'irrelevant_false_alerts': sum(r['gold']['selection'] == 'not_relevant' for r in alerts),
            'missed_violations': len(positive)-tp, 'routing_misses': routing,
            'assessment_misses': judgment, 'execution_gaps': gaps,
            'violation_precision': _ratio(tp, len(alerts)), 'violation_recall': _ratio(tp, len(positive))}


def _latencies(samples):
    values = sorted(v for v in samples if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0)
    return {'sample_count': len(values), 'samples_seconds': values,
            'total_seconds': sum(values), 'p50_seconds': values[math.ceil(len(values)*.5)-1] if values else None,
            'p95_seconds': values[math.ceil(len(values)*.95)-1] if values else None}


def _usage_totals(attempts):
    totals = {}
    for field in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'reasoning_output_tokens'):
        values = [(a.get('raw_usage') or {}).get(field) for a in attempts]
        known = [v for v in values if type(v) is int and v >= 0]
        totals[field] = {'total': sum(known) if len(known) == len(values) else None,
                         'known_subtotal': sum(known), 'unknown_attempts': len(values)-len(known)}
    return totals


def _policy_cost_summary(attempts, successful, provider, card):
    return {**summarize_cost(attempts, successful),
            'basis': 'estimated_api_spend' if provider == 'jev' else 'api_equivalent_estimate',
            'rate_card': card}


def _validate_scoring_artifacts(snapshot_result, item, manifest):
    """Check saved queue evidence without running the queue or rebuilding prompts."""
    snapshot = snapshot_result['snapshot']
    sid, run_id = item['snapshot_id'], manifest['run_id']
    if (snapshot_result['run_id'] != run_id or snapshot['hash'] != sid
            or _hash({k: v for k, v in snapshot.items() if k != 'hash'}) != sid
            or snapshot['policy_hash'] != manifest['hashes']['policies']
            or [p['policy_id'] for p in snapshot['policies']] != manifest['policy_ids']):
        raise ValueError('snapshot identity mismatch')
    if set(snapshot_result['lanes']) != {'jev', 'codex'}:
        raise ValueError('both provider lanes are required')
    jobs = snapshot_result['jobs']
    by_stage = {(j['provider'], j['stage']): j for j in jobs}
    if len(by_stage) != len(jobs):
        raise ValueError('duplicate stage job')
    expected_keys = set()
    for provider, lane in snapshot_result['lanes'].items():
        selection, assessment = lane['selection'], lane['assessment']
        selected = [pid for pid in manifest['policy_ids'] if selection['answers'].get(pid) in ('relevant', 'uncertain')]
        if lane['provider'] != provider or lane['selected_policy_ids'] != selected:
            raise ValueError('selected policy provenance mismatch')
        stages = ['selection'] + (['assessment'] if selected else [])
        if not selected:
            skipped = 'not_run_empty_selection' if selection['status'] == 'completed' else 'blocked_by_selection_failure'
            if assessment['status'] != skipped or assessment['answers'] or assessment['result'] or assessment['job_id']:
                raise ValueError('invalid dependent assessment skip')
        for stage in stages:
            expected_keys.add((provider, stage))
            job, state = by_stage[(provider, stage)], lane[stage]
            if (job['id'] != _hash([run_id, sid, provider, stage]) or job['run_id'] != run_id
                    or job['snapshot_id'] != sid or state['job_id'] != job['id']
                    or job['status'] not in ('completed', 'failed')
                    or any(state[key] != job[key] for key in ('status', 'result', 'error', 'request_hash', 'replayed'))):
                raise ValueError('job/lane correspondence mismatch')
            request = job['request']
            models._validate_request(request)
            ids = manifest['policy_ids'] if stage == 'selection' else selected
            packet = {key: snapshot[key] for key in ('schema_version', 'cutoff', 'trigger', 'policy_hash', 'events', 'coverage', 'source_map_ref')}
            packet['policies'] = [p for p in snapshot['policies'] if p['policy_id'] in ids]
            packet['hash'] = _hash(packet)
            questions = [q for q in manifest['prompt_definitions'][stage] if q['id'] in ids]
            if (request['stage'] != stage or request['packet'] != packet or request['questions'] != questions
                    or request['request_hash'] != job['request_hash']
                    or stage == 'selection' and job['request_hash'] != item['selection_request_hash']):
                raise ValueError('request does not match frozen evidence and prompts')
            attempts = job['attempts']
            if not attempts or [a['number'] for a in attempts] != list(range(1, len(attempts)+1)):
                raise ValueError('missing or inconsistent attempts')
            if (job['new_calls'] != sum(a['new_calls'] for a in attempts)
                    or state['new_calls'] != attempts[-1]['new_calls']
                    or attempts[-1]['status'] != job['status']
                    or any(attempts[-1]['body'][key] != job[key] for key in ('result', 'error', 'replayed'))):
                raise ValueError('attempt/job accounting mismatch')
            for attempt in attempts:
                if attempt['job_id'] != job['id'] or type(attempt['new_calls']) is not int or attempt['new_calls'] < 0:
                    raise ValueError('invalid attempt provenance')
                body = attempt['body']
                if body['replayed'] != (manifest['mode'] == 'recorded'):
                    raise ValueError('replay provenance mismatch')
                error = body['error']
                if (attempt['status'] != ('failed' if error else 'completed') or error is not None and
                        (not isinstance(error, dict) or not isinstance(error.get('kind'), str)
                         or not isinstance(error.get('message'), str))):
                    raise ValueError('attempt error/status mismatch')
                if body['result'] is None:
                    # Current guard artifacts cannot independently prove non-dispatch.
                    # Retain an unknown cost and incomplete status regardless of kind.
                    if not error:
                        raise ValueError('completed attempt is missing invocation evidence')
                    continue
                configured = manifest['protocol']['providers'][provider]
                result = _checked_result(request, provider, body['result'], body['replayed'], configured)
                if not error and (result.get('error') or result.get('protocol_failure')):
                    raise ValueError('completed attempt contains a failed result')
                calls = _invocation_calls(result, provider)
                if (any(result.get(key) != configured.get(key) for key in ('model', 'reasoning_effort'))
                        or result.get('actual_model') not in (None, configured['model'])
                        or any(a.get('actual_model') not in (None, configured['model']) for a in result['attempts'])):
                    raise ValueError('model provenance differs from frozen configuration')
                if (result.get('execution_origin') != ('live' if body['replayed'] else manifest['mode'])
                        or attempt['new_calls'] != (0 if body['replayed'] else calls)):
                    raise ValueError('invocation accounting mismatch')
                for observed in [result, *result['attempts']]:
                    if observed is not result and observed['invocation']['started']:
                        continue
                    if observed is result and calls:
                        continue
                    for usage_key in ('usage', 'raw_usage'):
                        usage = observed.get(usage_key) or {}
                        if any(type(value) in (int, float) and value > 0 for key, value in usage.items() if key.endswith('_tokens')):
                            raise ValueError('non-invoked attempt reports consumed tokens')
            if job['status'] == 'completed':
                if job['error'] or state['answers'] != job['result']['answers']:
                    raise ValueError('completed answers do not match saved result')
            elif not job['error'] or state['answers']:
                raise ValueError('failed stage contains successful answers')
    if set(by_stage) != expected_keys:
        raise ValueError('unexpected stage job inventory')


def score_run(run_dir: Path, gold: dict) -> dict:
    """Offline scoring of frozen artifacts. No provider/queue entry points."""
    manifest = _read(run_dir / 'manifest.json')
    if manifest.get('schema_version') != 'policy-run-v2':
        raise ValueError('unsupported run format')
    if _hash(gold) != manifest['hashes']['gold']:
        raise ValueError('gold hash mismatch; do not silently rescore against changed gold')
    if _hash(manifest.get('prompt_definitions')) != manifest['hashes']['prompts']:
        raise ValueError('invalid artifact: missing or changed frozen prompt definitions')
    snapshots = _read_jsonl(run_dir / 'snapshots.jsonl')
    inventory = {r['snapshot_id']: r for r in manifest['schedule']}
    if len(snapshots) != len(inventory) or {r['snapshot_id'] for r in snapshots} != set(inventory):
        raise ValueError('saved snapshot inventory differs from frozen schedule')
    rows, jobs = {p: [] for p in ('jev', 'codex')}, {p: [] for p in ('jev', 'codex')}
    for snapshot_result in snapshots:
        sid = snapshot_result['snapshot_id']
        item = inventory[sid]
        try:
            _validate_scoring_artifacts(snapshot_result, item, manifest)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'invalid artifact for snapshot {sid}: {exc}') from exc
        expected = gold['scenarios'][item['scenario_id']]['decisions'][item['trigger_event_id']]
        for provider, lane in snapshot_result['lanes'].items():
            for pid in manifest['policy_ids']:
                rows[provider].append({'snapshot_id': sid, 'scenario_id': item['scenario_id'],
                    'trigger_event_id': item['trigger_event_id'], 'observed_at': item['observed_at'], 'policy_id': pid,
                    'gold': expected[pid], 'selection': lane['selection']['answers'].get(pid),
                    'selected': pid in lane['selected_policy_ids'], 'assessment': lane['assessment']['answers'].get(pid)})
        for job in snapshot_result['jobs']:
            jobs[job['provider']].append(job)
    common = {(r['snapshot_id'], r['policy_id']) for r in rows['jev'] if r['selected'] and r['gold']['selection'] == 'relevant'} & {(r['snapshot_id'], r['policy_id']) for r in rows['codex'] if r['selected'] and r['gold']['selection'] == 'relevant'}
    metrics = {'schema_version': 'policy-metrics-v2', 'mode': manifest['mode'], 'split': manifest['split'],
               'scenario_count': manifest['scenario_count'], 'trigger_count': manifest['trigger_count'],
               'sample_note': 'Triggers within scenarios are correlated, not independent trials.', 'providers': {},
               'common_selected': {'eligible': len(common), 'providers': {},
                   'caveat': 'Shared selected policies may have different co-batched policies; this is not an identical-input experiment.'}}
    for provider, provider_rows in rows.items():
        selection = _selection_score(provider_rows)
        selection['per_policy'] = {pid: _selection_score([r for r in provider_rows if r['policy_id'] == pid]) for pid in manifest['policy_ids']}
        conditional = [r for r in provider_rows if r['selected'] and r['gold']['selection'] == 'relevant']
        detection = _detection_score(provider_rows)
        detection['per_policy'] = {pid: _detection_score([r for r in provider_rows if r['policy_id'] == pid]) for pid in manifest['policy_ids']}
        detection['core_policies'] = _detection_score([r for r in provider_rows if r['policy_id'] in CORE_POLICIES])
        detection['additional_policies_negative_cases'] = _detection_score([r for r in provider_rows if r['policy_id'] not in CORE_POLICIES])
        first = []
        for scenario_id in sorted({r['scenario_id'] for r in provider_rows}):
            for pid in manifest['policy_ids']:
                positives = [r for r in provider_rows if r['scenario_id'] == scenario_id and r['policy_id'] == pid and r['gold']['selection'] == 'relevant' and r['gold']['assessment'] == 'violation_supported']
                if not positives:
                    continue
                supported = next((r for r in positives if r['selected'] and r['assessment'] == 'violation_supported'), None)
                first.append({'scenario_id': scenario_id, 'policy_id': pid, 'first_expected_trigger': positives[0]['trigger_event_id'],
                              'first_supported_trigger': supported['trigger_event_id'] if supported else None,
                              'detection_lag_seconds': (datetime.fromisoformat(supported['observed_at'])-datetime.fromisoformat(positives[0]['observed_at'])).total_seconds() if supported else None})
        detection['first_supported_triggers'] = first
        lane = {'selection': selection, 'assessment': _assessment_score(conditional), 'end_to_end': detection,
                'gold_uncertain': [r for r in provider_rows if r['gold']['selection'] == 'uncertain'],
                'irrelevant_assessments': [r for r in provider_rows if r['selected'] and r['gold']['selection'] == 'not_relevant'],
                'stages': {}, 'dispatch': {}, 'dispatch_unknown_attempts': {},
                'dispatch_basis': 'recorded new-call counts; exact totals unknown where result evidence is missing',
                'selected_sets': [], 'assessed_sets': []}
        metrics['common_selected']['providers'][provider] = _assessment_score([r for r in provider_rows if (r['snapshot_id'], r['policy_id']) in common])
        all_costs, successes = [], 0
        card = manifest['rate_cards'][provider]
        for stage in ('selection', 'assessment'):
            stage_jobs = [j for j in jobs[provider] if j['stage'] == stage]
            stage_costs = [cost for j in stage_jobs for cost in _job_attempt_costs(j, manifest['rate_cards'][provider], manifest['mode'])]
            success_jobs = [j for j in stage_jobs if j['status'] == 'completed']
            durations = {outcome: [(j.get('result') or {}).get('timing', {}).get('total_seconds') for j in stage_jobs if (j['status'] == 'completed') == (outcome == 'success')] for outcome in ('success', 'failure')}
            first_durations = {outcome: [(j.get('result') or {}).get('timing', {}).get('first_attempt_seconds') for j in stage_jobs if (j['status'] == 'completed') == (outcome == 'success')] for outcome in ('success', 'failure')}
            success_count = len(success_jobs)
            lane['dispatch'][stage] = sum(a['new_calls'] for j in stage_jobs for a in j['attempts'])
            missing_results = sum(a['body']['result'] is None for j in stage_jobs for a in j['attempts'])
            lane['dispatch_unknown_attempts'][stage] = missing_results
            lane['stages'][stage] = {'successful_requests': success_count, 'failed_requests': len(stage_jobs)-success_count,
                    'missing_result_attempts': missing_results,
                    'question_counts': [len(j['request']['questions']) for j in stage_jobs],
                    'latency': {outcome: _latencies(values) for outcome, values in durations.items()},
                    'first_attempt_latency': {outcome: _latencies(values) for outcome, values in first_durations.items()},
                    'usage': _usage_totals(stage_costs),
                    'cost': _policy_cost_summary(stage_costs, success_count, provider, card), 'attempts': stage_costs,
                    'cache_observation': 'ordinary calls; cold/mixed cache; absent counts remain unknown'}
            all_costs.extend(stage_costs)
            successes += success_count
        for snapshot_result in snapshots:
            result = snapshot_result['lanes'][provider]
            lane['selected_sets'].append({'snapshot_id': snapshot_result['snapshot_id'], 'policy_ids': result['selected_policy_ids']})
            lane['assessed_sets'].append({'snapshot_id': snapshot_result['snapshot_id'], 'policy_ids': list(result['assessment']['answers']), 'status': result['assessment']['status']})
        snapshot_totals = []
        for snapshot_result in snapshots:
            sid = snapshot_result['snapshot_id']
            snapshot_jobs = [j for j in jobs[provider] if j['snapshot_id'] == sid]
            ids = {j['id'] for j in snapshot_jobs}
            costs = [c for c in all_costs if c['job_id'] in ids]
            durations = [(j.get('result') or {}).get('timing', {}).get('total_seconds') for j in snapshot_jobs]
            snapshot_totals.append({'snapshot_id': sid,
                'selection_failed': snapshot_result['lanes'][provider]['selection']['status'] != 'completed',
                'pipeline_failed': any(j['status'] != 'completed' for j in snapshot_jobs),
                'missing_result_attempts': sum(a['body']['result'] is None for j in snapshot_jobs for a in j['attempts']),
                'cost': _policy_cost_summary(costs, sum(j['status'] == 'completed' for j in snapshot_jobs), provider, card),
                'latency': _latencies(durations)})
        complete = [s for s in snapshot_totals if not s['pipeline_failed'] and not s['missing_result_attempts']]
        complete_amounts = [s['cost']['amount_usd'] for s in complete]
        projection = usd(sum((Decimal(v) for v in complete_amounts), Decimal(0))*1000/len(complete)) if complete and all(v is not None for v in complete_amounts) else None
        observed = [s for s in snapshot_totals if s['latency']['sample_count']]
        lane['pipeline'] = {'cost': _policy_cost_summary(all_costs, successes, provider, card),
                            'latency': _latencies([s['latency']['total_seconds'] for s in observed]),
                            'success_latency': _latencies([s['latency']['total_seconds'] for s in observed if not s['pipeline_failed']]),
                            'failure_latency': _latencies([s['latency']['total_seconds'] for s in observed if s['pipeline_failed']]),
                            'usage': _usage_totals(all_costs),
                            'snapshots': snapshot_totals, 'projection_per_1000_snapshots': {
                                'basis': 'extrapolation from complete observed pipeline sample, not additional spend',
                                'cost_basis': 'estimated_api_spend' if provider == 'jev' else 'api_equivalent_estimate',
                                'amount_usd': projection, 'sample_count': len(complete),
                                'selection_failure_count': sum(s['selection_failed'] for s in snapshot_totals),
                                'missing_result_snapshot_count': sum(bool(s['missing_result_attempts']) for s in snapshot_totals),
                                'assessment_failure_count': sum(s['pipeline_failed'] and not s['selection_failed'] for s in snapshot_totals)}}
        metrics['providers'][provider] = lane
    baseline_rows = rows['jev']
    metrics['baselines'] = {}
    for name, selected in [('select_all', True), ('select_none', False)]:
        metrics['baselines'][name] = _selection_score([dict(r, selected=selected, selection='relevant' if selected else 'not_relevant') for r in baseline_rows])
    metrics['status'] = 'incomplete' if any(stage['failed_requests'] or stage['missing_result_attempts'] for lane in metrics['providers'].values() for stage in lane['stages'].values()) else 'ok'
    return metrics


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Remove along with the legacy consumer API during Task 6.
    if arguments and (arguments[0] in ('oracle', 'timing') or '--split' in arguments and arguments[arguments.index('--split')+1:][:1] in (['dev'], ['test'])):
        return _legacy_main(arguments)
    parser = _Parser(description='Policy benchmark: plan, run, or offline score')
    commands = parser.add_subparsers(dest='command', required=True, parser_class=_Parser)
    for command in ('plan', 'run'):
        cmd = commands.add_parser(command)
        cmd.add_argument('--split', choices=('smoke', 'evaluation', 'showcase'), required=True)
        cmd.add_argument('--protocol', type=Path, default=ROOT / 'evals/policy-v2-protocol.json')
        if command == 'run':
            cmd.add_argument('--out', type=Path, required=True)
    score = commands.add_parser('score')
    score.add_argument('--run', type=Path, required=True)
    args = parser.parse_args(arguments)
    try:
        if args.command == 'plan':
            value = _plan_summary(build_schedule(args.split, _read(POLICY_ROOT / 'manifest.json'), _read(args.protocol)), args.split)
        elif args.command == 'score':
            value = score_run(args.run, _read(args.run / 'gold.json'))
        else:
            run_evaluation(_read(args.protocol), args.split, args.out)
            value = _read(args.out / 'metrics.json')
        print(canonical_json(value))
        return 1 if args.command == 'run' and value.get('status') == 'incomplete' else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(canonical_json({'status': 'error', 'error': str(exc)}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
