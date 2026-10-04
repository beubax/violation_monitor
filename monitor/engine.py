"""Durable two-stage policy queue; model outcomes are assertions, not legal judgments."""

import copy
import hashlib
import json
import math
import sqlite3
from datetime import timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from .data import _event_key, _identity, _timestamp, build_packet, canonical_json, validate_scenario
from .models import _redact, build_request, validate_answers, validate_invocation


SCHEMA_VERSION = 2
PROVIDERS = ("jev", "codex")
# ponytail: one worker across this local process; move to a service if multiple processes are required.
_WORKER_LOCK = Lock()


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def open_store(path: Path) -> sqlite3.Connection:
    """Open a fresh v2 store; never migrate or write an unsupported archive.

    Reopening after worker termination marks abandoned reservations interrupted.
    Opening an observer while this process is invoking a provider leaves it alone.
    """
    if str(path) != ":memory:" and Path(path).exists():
        archive = sqlite3.connect("file:" + quote(str(Path(path).resolve())) + "?mode=ro", uri=True)
        try:
            version = archive.execute("PRAGMA user_version").fetchone()[0]
            populated = archive.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
            if version != SCHEMA_VERSION and (version != 0 or populated):
                raise ValueError("unsupported database format; use a fresh v2 run database")
        finally:
            archive.close()
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS policy_snapshots (
            run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, body TEXT NOT NULL,
            observed_at TEXT NOT NULL, sequence INTEGER NOT NULL, trigger_id TEXT NOT NULL,
            PRIMARY KEY (run_id, snapshot_id));
        CREATE TABLE IF NOT EXISTS policy_snapshot_revisions (
            revision INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            UNIQUE (run_id, snapshot_id));
        INSERT INTO policy_snapshot_revisions (run_id,snapshot_id)
            SELECT s.run_id,s.snapshot_id FROM policy_snapshots s
            LEFT JOIN policy_snapshot_revisions r
                ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id
            WHERE r.revision IS NULL ORDER BY s.rowid;
        CREATE TABLE IF NOT EXISTS policy_lanes (
            run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, provider TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY (run_id, snapshot_id, provider));
        CREATE TABLE IF NOT EXISTS policy_jobs (
            id TEXT PRIMARY KEY, run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            provider TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
            request_hash TEXT NOT NULL, request TEXT NOT NULL, result TEXT,
            error TEXT, replayed INTEGER NOT NULL DEFAULT 0,
            UNIQUE (run_id, snapshot_id, provider, stage));
        CREATE UNIQUE INDEX IF NOT EXISTS one_policy_invocation
            ON policy_jobs(status) WHERE status='running';
        CREATE TABLE IF NOT EXISTS policy_attempts (
            job_id TEXT NOT NULL, number INTEGER NOT NULL, status TEXT NOT NULL,
            new_calls INTEGER NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY (job_id, number));
        CREATE TABLE IF NOT EXISTS policy_provider_stops (
            run_id TEXT NOT NULL, provider TEXT NOT NULL, reason TEXT NOT NULL,
            PRIMARY KEY (run_id, provider));
        CREATE TABLE IF NOT EXISTS policy_findings (
            run_id TEXT NOT NULL, provider TEXT NOT NULL, id TEXT NOT NULL,
            snapshot_id TEXT NOT NULL, case_scope TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY (run_id, provider, id));
    """)
    # Temporary v1 table surface for the existing app/tests, removed in Task 6.
    # All stores, schema validation and recovery enter through this one function.
    for table in ("events", "results", "decisions", "findings"):
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} (run_id TEXT NOT NULL, scenario_id TEXT NOT NULL, "
                   "lane TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, "
                   "PRIMARY KEY (run_id, scenario_id, lane, id))")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    db.commit()
    if _WORKER_LOCK.acquire(blocking=False):
        try:
            with db:
                for row in db.execute("SELECT * FROM policy_jobs WHERE status='running'").fetchall():
                    error = {"kind": "interrupted", "message": "worker stopped; explicit resumption required"}
                    reservation = db.execute("SELECT body,new_calls FROM policy_attempts WHERE job_id=? AND status='running'",
                                             (row["id"],)).fetchone()
                    if (row["provider"] == "jev" and reservation and reservation["new_calls"]
                            and json.loads(reservation["body"]).get("execution_origin") == "live"):
                        reason = {"kind": "unknown_metered_usage", "message": "interrupted Jev invocation has unknown metered usage"}
                        db.execute("INSERT OR IGNORE INTO policy_provider_stops VALUES (?,?,?)",
                                   (row["run_id"], row["provider"], canonical_json(reason)))
                    db.execute("UPDATE policy_jobs SET status='interrupted', error=? WHERE id=?", (canonical_json(error), row["id"]))
                    db.execute("UPDATE policy_attempts SET status='interrupted' WHERE job_id=? AND status='running'", (row["id"],))
                    lane = _lane(db, row)
                    lane[row["stage"]] = {**lane[row["stage"]], "status": "interrupted", "error": error}
                    _save_lane(db, row, lane)
        finally:
            _WORKER_LOCK.release()
    return db


def _lane(db, row):
    return json.loads(db.execute("SELECT body FROM policy_lanes WHERE run_id=? AND snapshot_id=? AND provider=?",
                                (row["run_id"], row["snapshot_id"], row["provider"])).fetchone()[0])


def _save_lane(db, row, lane):
    db.execute("UPDATE policy_lanes SET body=? WHERE run_id=? AND snapshot_id=? AND provider=?",
               (canonical_json(lane), row["run_id"], row["snapshot_id"], row["provider"]))


def _stage(status="pending"):
    return {"status": status, "answers": {}, "error": None, "result": None,
            "request_hash": None, "job_id": None, "replayed": False, "new_calls": 0}


def _enqueue_job(db, run_id, snapshot_id, provider, request):
    identifier = _digest([run_id, snapshot_id, provider, request["stage"]])
    db.execute("INSERT OR IGNORE INTO policy_jobs (id,run_id,snapshot_id,provider,stage,status,request_hash,request) "
               "VALUES (?,?,?,?,?,'pending',?,?)", (identifier, run_id, snapshot_id, provider,
               request["stage"], request["request_hash"], canonical_json(request)))
    return identifier


def enqueue_snapshot(db, run_id: str, snapshot: dict) -> str:
    """Persist an immutable snapshot/reference, then two independent selection jobs."""
    if not _identity(run_id) or snapshot.get("schema_version") != "policy-snapshot-v2":
        raise ValueError("run ID and policy-snapshot-v2 are required")
    if snapshot.get("hash") != _digest({k: v for k, v in snapshot.items() if k != "hash"}):
        raise ValueError("snapshot hash mismatch")
    request = build_request("selection", snapshot)
    identifier = snapshot["hash"]
    body = canonical_json(snapshot)
    with db:
        old = db.execute("SELECT body FROM policy_snapshots WHERE run_id=? AND snapshot_id=?", (run_id, identifier)).fetchone()
        if old:
            if old[0] != body:
                raise ValueError("immutable snapshot identity reused")
            return identifier
        cutoff = snapshot["cutoff"]
        db.execute("INSERT INTO policy_snapshots VALUES (?,?,?,?,?,?)", (run_id, identifier, body,
                   _timestamp(cutoff["observed_at"]).astimezone(timezone.utc).isoformat(timespec="microseconds"),
                   cutoff["sequence"], cutoff["event_id"]))
        db.execute("INSERT INTO policy_snapshot_revisions (run_id,snapshot_id) VALUES (?,?)", (run_id, identifier))
        for provider in PROVIDERS:
            job_id = _enqueue_job(db, run_id, identifier, provider, request)
            lane = {"provider": provider, "selected_policy_ids": [],
                    "selection": {**_stage(), "job_id": job_id, "request_hash": request["request_hash"]},
                    "assessment": _stage("waiting_for_selection")}
            db.execute("INSERT INTO policy_lanes VALUES (?,?,?,?)", (run_id, identifier, provider, canonical_json(lane)))
    return identifier


def _calls(db, run_id, provider=None):
    query = ("SELECT COALESCE(SUM(a.new_calls),0) FROM policy_attempts a JOIN policy_jobs j ON j.id=a.job_id "
             "WHERE j.run_id=?")
    return db.execute(query + (" AND j.provider=?" if provider else ""), (run_id, provider) if provider else (run_id,)).fetchone()[0]


def _dispatch_error(db, row, config, provider_config):
    mode = config.get("mode", "live")
    if mode == "recorded":
        return None
    if mode not in ("mock", "live"):
        return {"kind": "configuration", "message": "mode must be live, mock or recorded"}
    stop = db.execute("SELECT reason FROM policy_provider_stops WHERE run_id=? AND provider=?", (row["run_id"], row["provider"])).fetchone()
    if stop:
        return json.loads(stop[0])
    if mode == "live" and config.get("live_authorized") is not True:
        return {"kind": "live_not_authorized", "message": "live execution requires explicit authorization"}
    cap = config.get("call_cap")
    if type(cap) is not int or cap < 0:
        return {"kind": "configuration", "message": "a nonnegative explicit call_cap is required"}
    provider_cap = config.get("provider_call_caps", {}).get(row["provider"], cap)
    if type(provider_cap) is not int or provider_cap < 0:
        return {"kind": "configuration", "message": "provider call cap must be a nonnegative integer"}
    if _calls(db, row["run_id"]) >= cap or _calls(db, row["run_id"], row["provider"]) >= provider_cap:
        return {"kind": "call_cap", "message": "call cap reached before dispatch"}
    if provider_config.get("harness_retries", 0) != 0:
        return {"kind": "configuration", "message": "queue invocations require zero automatic retries"}
    if mode == "live":
        cost_cap = config.get("metered_cost_cap_usd")
        if type(cost_cap) not in (float, int) or not math.isfinite(cost_cap) or cost_cap < 0:
            return {"kind": "configuration", "message": "an explicit finite metered_cost_cap_usd is required"}
        if cost_cap == 0:
            return {"kind": "metered_cost_cap", "message": "metered cost cap reached before dispatch"}
    # Task 4 supplies its frozen-rate accounting guard here; it may return an error.
    guard = config.get("dispatch_guard")
    return guard(db, dict(row), config) if guard else None


def _checked_result(request, provider, result, recorded=False, provider_config=None):
    if not isinstance(result, dict):
        raise ValueError("classifier must return a result object")
    if (result.get("request_hash") != request["request_hash"]
            or result.get("packet_hash") != request["packet"]["hash"]
            or result.get("stage") != request["stage"]):
        raise ValueError("result request/packet/stage hash mismatch")
    error = result.get("error")
    if error is not None and (not isinstance(error, dict) or not _identity(error.get("kind")) or not isinstance(error.get("message"), str)):
        raise ValueError("malformed provider error envelope")
    if recorded:
        if result.get("execution_origin") != "live":
            raise ValueError("recorded replay requires original live invocation provenance")
        validate_invocation(result, provider)
        if provider_config and any(result.get(k) != provider_config.get(k) for k in ("model", "reasoning_effort")):
            raise ValueError("recorded model/effort does not match configured model")
    if not result.get("error") and not result.get("protocol_failure"):
        validate_answers(request, result.get("answers"))
        if result.get("execution_origin") == "live":
            validate_invocation(result, provider)
    return copy.deepcopy(result)


def _invocation_calls(result, provider):
    """Trust counts only with consistent transport provenance, including zero."""
    if not isinstance(result, dict):
        raise ValueError("classifier must return a result object")
    invocation = result.get("invocation")
    if not isinstance(invocation, dict) or invocation.get("attempts_started") != 0:
        validate_invocation(result, provider)
        return invocation["attempts_started"]
    expected = {"provider": provider, "transport": "http" if provider == "jev" else "process"}
    attempts = result.get("attempts")
    if (invocation != {**expected, "attempts_started": 0}
            or type(invocation["attempts_started"]) is not int
            or not isinstance(attempts, list) or not attempts
            or any(not isinstance(a, dict) or a.get("invocation") != {**expected, "started": False}
                   or a["invocation"]["started"] is not False for a in attempts)):
        raise ValueError("inconsistent non-invoked outcome provenance")
    return 0


def _finish_policy_job(db, row, snapshot, result, error, new_calls, replayed, execution_origin):
    result = json.loads(_redact(canonical_json(result))) if result is not None else None
    error = json.loads(_redact(canonical_json(error))) if error is not None else None
    status = "failed" if error else "completed"
    with db:
        db.execute("UPDATE policy_jobs SET status=?,result=?,error=?,replayed=? WHERE id=?",
                   (status, canonical_json(result) if result else None, canonical_json(error) if error else None, replayed, row["id"]))
        db.execute("UPDATE policy_attempts SET status=?,new_calls=?,body=? WHERE job_id=? AND status='running'",
                   (status, new_calls, canonical_json({"result": result, "error": error, "replayed": replayed}), row["id"]))
        lane = _lane(db, row)
        lane[row["stage"]] = {**_stage(status), "answers": {} if error else result["answers"],
                              "error": error, "result": result, "request_hash": row["request_hash"],
                              "job_id": row["id"], "replayed": replayed, "new_calls": new_calls}
        if row["stage"] == "selection":
            lane["selected_policy_ids"] = ([] if error else [p["policy_id"] for p in snapshot["policies"]
                                           if result["answers"][p["policy_id"]] in ("relevant", "uncertain")])
            lane["assessment"] = _stage("blocked_by_selection_failure" if error else "not_run_empty_selection")
        _save_lane(db, row, lane)
        if error and error.get("kind") == "provider_limit" and not replayed:
            reason = {"kind": "provider_stopped", "message": "provider limit stopped further dispatch", "cause": error}
            db.execute("INSERT OR IGNORE INTO policy_provider_stops VALUES (?,?,?)", (row["run_id"], row["provider"], canonical_json(reason)))
        usage = result.get("usage") if isinstance(result, dict) else None
        if (row["provider"] == "jev" and execution_origin == "live" and new_calls
                and (not isinstance(usage, dict)
                     or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens")))):
            reason = {"kind": "unknown_metered_usage", "message": "unknown Jev metered usage stops further paid calls"}
            db.execute("INSERT OR IGNORE INTO policy_provider_stops VALUES (?,?,?)", (row["run_id"], row["provider"], canonical_json(reason)))
        if row["stage"] == "assessment" and not error:
            _emit_findings(db, row, snapshot, lane, result)
        if row["stage"] == "selection" and lane["selected_policy_ids"]:
            # Write selected provenance first; enqueue atomically to avoid a crash gap.
            request = build_request("assessment", snapshot, lane["selected_policy_ids"])
            job_id = _enqueue_job(db, row["run_id"], row["snapshot_id"], row["provider"], request)
            lane["assessment"] = {**_stage(), "job_id": job_id, "request_hash": request["request_hash"]}
            _save_lane(db, row, lane)


def _case_scope(snapshot):
    trigger = snapshot["trigger"]
    # Null identifiers never establish a shared case; trigger identity is the fallback.
    scope = {k: trigger.get(k) for k in ("tenant_id", "scenario_id", "recipient_id", "visible_subject_ref", "transaction_id", "workflow_id") if trigger.get(k) is not None}
    if not any(k in scope for k in ("transaction_id", "workflow_id", "recipient_id")):
        scope["event_id"] = trigger["id"]
    return scope


def _emit_findings(db, row, snapshot, lane, result):
    scope = _case_scope(snapshot)
    for policy in snapshot["policies"]:
        pid = policy["policy_id"]
        if pid not in lane["selected_policy_ids"]:
            continue
        identifier = _digest([scope, pid, policy["version"], snapshot["trigger"]["id"]])
        assessment = {"snapshot_id": row["snapshot_id"], "request_hash": row["request_hash"],
                      "selection": lane["selection"]["answers"][pid], "assessment": result["answers"][pid],
                      "result_ref": row["id"]}
        prior = db.execute("SELECT body FROM policy_findings WHERE run_id=? AND provider=? AND id=?",
                           (row["run_id"], row["provider"], identifier)).fetchone()
        if prior:
            finding = json.loads(prior[0])
            if assessment not in finding["history"]:
                finding["history"].append(assessment)
                db.execute("UPDATE policy_findings SET body=? WHERE run_id=? AND provider=? AND id=?",
                           (canonical_json(finding), row["run_id"], row["provider"], identifier))
            continue
        if result["answers"][pid] != "violation_supported":
            continue
        finding = {"id": identifier, "run_id": row["run_id"], "provider": row["provider"],
                   "policy_id": pid, "policy_version": policy["version"], "case_scope": scope,
                   "snapshot_id": row["snapshot_id"], "trigger_event_id": snapshot["trigger"]["id"],
                   "trigger": snapshot["trigger"], "packet_ref": row["snapshot_id"],
                   "source_map_ref": snapshot["source_map_ref"], "request_hash": row["request_hash"],
                   "status": "violation_supported", "verified_legal_judgment": False,
                   "model_provenance": {k: result.get(k) for k in ("model", "actual_model", "model_version", "cli_version", "execution_origin", "invocation", "artifact_dir")},
                   "history": [assessment]}
        db.execute("INSERT OR IGNORE INTO policy_findings VALUES (?,?,?,?,?,?)", (row["run_id"], row["provider"], identifier,
                   row["snapshot_id"], canonical_json(scope), canonical_json(finding)))


def run_next(db, run_id: str, config: dict, classify_fn) -> dict | None:
    """Run at most one pending job. No retries or implicit interrupted resumption.

    Config: mode (default live), providers, call_cap, optional provider_call_caps;
    live also requires live_authorized and metered_cost_cap_usd. Recorded input is
    recordings[provider][request_hash] with original execution_origin='live'.
    A dispatch_guard may implement Task 4's cost accounting before any paid call.
    """
    if not _WORKER_LOCK.acquire(blocking=False):
        return None
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM policy_jobs WHERE status='running'").fetchone():
                return None
            row = db.execute("SELECT j.* FROM policy_jobs j JOIN policy_snapshots s ON s.run_id=j.run_id AND s.snapshot_id=j.snapshot_id "
                             "JOIN policy_snapshot_revisions r ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id "
                             "WHERE j.run_id=? AND j.status='pending' ORDER BY s.observed_at,s.sequence,s.trigger_id,r.revision, "
                             "CASE j.stage WHEN 'selection' THEN 0 ELSE 1 END, CASE j.provider WHEN 'jev' THEN 0 ELSE 1 END LIMIT 1", (run_id,)).fetchone()
            if row is None:
                return None
            request = json.loads(row["request"])
            snapshot = json.loads(db.execute("SELECT body FROM policy_snapshots WHERE run_id=? AND snapshot_id=?", (run_id, row["snapshot_id"])).fetchone()[0])
            provider_config = dict(config.get("providers", {}).get(row["provider"], {}))
            mode = config.get("mode", "live")
            error = _dispatch_error(db, row, config, provider_config)
            db.execute("UPDATE policy_jobs SET status='running' WHERE id=?", (row["id"],))
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM policy_attempts WHERE job_id=?", (row["id"],)).fetchone()[0]
            reserved = int(not error and mode != "recorded")
            db.execute("INSERT INTO policy_attempts VALUES (?,?,'running',?,?)", (row["id"], number, reserved, canonical_json({"request_hash": request["request_hash"], "execution_origin": mode})))
            lane = _lane(db, row)
            lane[row["stage"]]["status"] = "running"
            _save_lane(db, row, lane)
        result, new_calls, replayed = None, reserved, mode == "recorded"
        if not error:
            try:
                if replayed:
                    saved = config.get("recordings", {}).get(row["provider"], {}).get(request["request_hash"])
                    result = copy.deepcopy(saved)
                    result = _checked_result(request, row["provider"], result, True, provider_config)
                else:
                    result = classify_fn(copy.deepcopy(request), row["provider"], provider_config)
                    # Preserve the complete raw outcome even if validation rejects it.
                    result = copy.deepcopy(result)
                    if isinstance(result, dict):
                        result["execution_origin"] = mode
                    invocation_calls = _invocation_calls(result, row["provider"])
                    if invocation_calls:
                        new_calls = invocation_calls
                    result = _checked_result(request, row["provider"], result)
                    # Release a reservation only for a fully validated non-invoked outcome.
                    new_calls = invocation_calls
                error = result.get("error") or ({"kind": "invalid_response", "message": "provider protocol failure"} if result.get("protocol_failure") else None)
            except Exception as exc:
                error = {"kind": "recording_mismatch" if replayed else "invalid_response", "message": _redact(str(exc))}
        _finish_policy_job(db, row, snapshot, result, error, new_calls, replayed, mode)
        return _job_view(db, db.execute("SELECT * FROM policy_jobs WHERE id=?", (row["id"],)).fetchone())
    finally:
        _WORKER_LOCK.release()


def resume_job(db, run_id: str, job_id: str) -> None:
    """Explicit retry preserving every prior attempt and its invocation reservation."""
    with db:
        row = db.execute("SELECT * FROM policy_jobs WHERE run_id=? AND id=?", (run_id, job_id)).fetchone()
        if row is None or row["status"] not in ("interrupted", "failed"):
            raise ValueError("only an interrupted or failed job can be explicitly resumed")
        db.execute("UPDATE policy_jobs SET status='pending',error=NULL WHERE id=?", (job_id,))
        lane = _lane(db, row)
        lane[row["stage"]] = {**_stage(), "job_id": job_id, "request_hash": row["request_hash"]}
        if row["stage"] == "selection":
            lane["assessment"] = _stage("waiting_for_selection")
        _save_lane(db, row, lane)


def _job_view(db, row):
    job = dict(row)
    for key in ("request", "result", "error"):
        job[key] = json.loads(job[key]) if job[key] else None
    job["replayed"] = bool(job["replayed"])
    job["attempts"] = [{**dict(a), "body": json.loads(a["body"])} for a in db.execute("SELECT * FROM policy_attempts WHERE job_id=? ORDER BY number", (row["id"],))]
    job["new_calls"] = sum(a["new_calls"] for a in job["attempts"])
    return job


def get_snapshot_results(db, run_id: str, snapshot_id: str) -> dict:
    row = db.execute("SELECT s.body,r.revision FROM policy_snapshots s JOIN policy_snapshot_revisions r "
                     "ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id WHERE s.run_id=? AND s.snapshot_id=?",
                     (run_id, snapshot_id)).fetchone()
    if row is None:
        raise ValueError("unknown snapshot ID")
    packet = json.loads(row[0])
    revision = row["revision"]
    lanes = {}
    for row in db.execute("SELECT provider,body FROM policy_lanes WHERE run_id=? AND snapshot_id=? ORDER BY provider", (run_id, snapshot_id)):
        lane = json.loads(row["body"])
        lane["policies"] = [{"policy_id": p["policy_id"], "policy_version": p["version"],
                             "selected": p["policy_id"] in lane["selected_policy_ids"],
                             "selection_status": lane["selection"]["status"],
                             "selection": lane["selection"]["answers"].get(p["policy_id"]),
                             "assessment_status": lane["assessment"]["status"] if p["policy_id"] in lane["selected_policy_ids"] else "not_assessed",
                             "assessment": lane["assessment"]["answers"].get(p["policy_id"])} for p in packet["policies"]]
        lanes[row["provider"]] = lane
    def cutoff_key(value):
        cutoff = value["cutoff"]
        return _timestamp(cutoff["observed_at"]), cutoff["sequence"], cutoff["event_id"]

    history = []
    for row in db.execute("SELECT f.body,s.body AS snapshot,r.revision FROM policy_findings f JOIN policy_snapshots s "
                          "ON f.run_id=s.run_id AND f.snapshot_id=s.snapshot_id JOIN policy_snapshot_revisions r "
                          "ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id WHERE f.run_id=? AND r.revision<=? "
                          "ORDER BY s.observed_at,s.sequence,s.trigger_id,f.provider,f.id", (run_id, revision)):
        original = json.loads(row["snapshot"])
        # Show prior scenario findings across cases without merging their evidence/identity.
        if (any(original["trigger"].get(k) != packet["trigger"].get(k) for k in ("tenant_id", "scenario_id"))
                or cutoff_key(original) > cutoff_key(packet)):
            continue
        finding = json.loads(row["body"])
        visible = []
        for assessment in finding["history"]:
            assessed_row = db.execute("SELECT s.body,r.revision FROM policy_snapshots s JOIN policy_snapshot_revisions r "
                                      "ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id WHERE s.run_id=? AND s.snapshot_id=?",
                                      (run_id, assessment["snapshot_id"])).fetchone()
            assessed = json.loads(assessed_row["body"])
            if assessed_row["revision"] <= revision and cutoff_key(assessed) <= cutoff_key(packet):
                visible.append(assessment)
        finding["history"] = visible
        history.append(finding)
    findings = [finding for finding in history if finding["snapshot_id"] == snapshot_id]
    return {"run_id": run_id, "snapshot_id": snapshot_id, "snapshot_revision": revision, "snapshot": packet,
            "trigger": packet["trigger"], "source_map_ref": packet["source_map_ref"], "lanes": lanes,
            "jobs": [_job_view(db, r) for r in db.execute("SELECT * FROM policy_jobs WHERE run_id=? AND snapshot_id=? ORDER BY stage DESC,provider DESC", (run_id, snapshot_id))],
            "findings": findings, "history": history, "verified_legal_judgment": False}


# Temporary v1 behavior for current consumers; remove with Task 6 migration.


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
