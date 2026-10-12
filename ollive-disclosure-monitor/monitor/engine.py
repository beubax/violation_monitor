"""Durable two-stage policy queue; model outcomes are assertions, not legal judgments."""

import copy
import hashlib
import json
import math
import sqlite3
import time
from uuid import UUID, uuid4
from datetime import timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from .data import _identity, _timestamp, canonical_json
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
        CREATE TABLE IF NOT EXISTS policy_scenario_finalizations (
            run_id TEXT NOT NULL, scenario_id TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY (run_id, scenario_id));
        CREATE TABLE IF NOT EXISTS policy_snapshot_context (
            run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY (run_id, snapshot_id));
        CREATE TABLE IF NOT EXISTS policy_signals_jobs (
            id TEXT PRIMARY KEY, run_id TEXT NOT NULL, scenario_id TEXT NOT NULL,
            selector TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL,
            UNIQUE (run_id, scenario_id, selector));
    """)
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    db.commit()
    if _WORKER_LOCK.acquire(blocking=False):
        try:
            with db:
                for row in db.execute("SELECT * FROM policy_jobs WHERE status='running'").fetchall():
                    error = {"kind": "interrupted", "message": "worker stopped; explicit resumption required"}
                    reservation = db.execute("SELECT body,new_calls FROM policy_attempts WHERE job_id=? AND status='running'",
                                             (row["id"],)).fetchone()
                    body = json.loads(reservation["body"]) if reservation else {}
                    if (row["provider"] == "jev" and reservation and reservation["new_calls"]
                            and body.get("execution_origin") == "live"):
                        reason = {"kind": "unknown_metered_usage", "message": "interrupted Jev invocation has unknown metered usage"}
                        db.execute("INSERT OR IGNORE INTO policy_provider_stops VALUES (?,?,?)",
                                   (row["run_id"], row["provider"], canonical_json(reason)))
                    replayed = body.get("execution_origin") == "recorded"
                    body.update(result=None, error=error, replayed=replayed,
                                reserved_calls=reservation['new_calls'] if reservation else 0)
                    db.execute("UPDATE policy_jobs SET status='interrupted', result=NULL,error=?,replayed=? WHERE id=?",
                               (canonical_json(error), replayed, row["id"]))
                    db.execute("UPDATE policy_attempts SET status='interrupted',body=? WHERE job_id=? AND status='running'",
                               (canonical_json(body), row["id"]))
                    lane = _lane(db, row)
                    lane[row["stage"]] = {**_stage("interrupted"), "error": error,
                        "job_id": row["id"], "request_hash": row["request_hash"], "replayed": replayed,
                        "new_calls": reservation["new_calls"] if reservation else 0}
                    if row['stage'] == 'selection':
                        lane['assessment'] = _stage('blocked_by_selection_failure')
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


def _snapshot_context(db, run_id, snapshot_id):
    row = db.execute('SELECT body FROM policy_snapshot_context WHERE run_id=? AND snapshot_id=?', (run_id, snapshot_id)).fetchone()
    return json.loads(row[0]) if row else {}


def _scenario_is_finalized(db, run_id, snapshot):
    if snapshot['schema_version'] != 'policy-snapshot-v3':
        return False
    return any(snapshot['scenario_ref'] == 'scenario-' + _digest(row['scenario_id'])
               for row in db.execute('SELECT scenario_id FROM policy_scenario_finalizations WHERE run_id=?', (run_id,)))


def _stage(status="pending"):
    return {"status": status, "answers": {}, "error": None, "result": None,
            "request_hash": None, "job_id": None, "replayed": False, "new_calls": 0}


def _enqueue_job(db, run_id, snapshot_id, provider, request):
    identifier = _digest([run_id, snapshot_id, provider, request["stage"]])
    db.execute("INSERT OR IGNORE INTO policy_jobs (id,run_id,snapshot_id,provider,stage,status,request_hash,request) "
               "VALUES (?,?,?,?,?,'pending',?,?)", (identifier, run_id, snapshot_id, provider,
               request["stage"], request["request_hash"], canonical_json(request)))
    return identifier


def enqueue_snapshot(db, run_id: str, snapshot: dict, *, scenario_id=None, source_mapping=None) -> str:
    """Persist an immutable snapshot/reference, then two independent selection jobs."""
    if not _identity(run_id) or snapshot.get("schema_version") not in ("policy-snapshot-v2", "policy-snapshot-v3"):
        raise ValueError("run ID and supported policy snapshot are required")
    if snapshot.get("hash") != _digest({k: v for k, v in snapshot.items() if k != "hash"}):
        raise ValueError("snapshot hash mismatch")
    request = build_request("selection", snapshot)
    identifier = snapshot["hash"]
    body = canonical_json(snapshot)
    context = {"scenario_id": scenario_id, "source_map": source_mapping}
    if snapshot['schema_version'] == 'policy-snapshot-v3' and scenario_id is not None and snapshot['scenario_ref'] != 'scenario-' + _digest(scenario_id):
        raise ValueError('snapshot scenario membership mismatch')
    if source_mapping is not None and snapshot['source_map_ref'] != 'source-map-' + _digest(source_mapping):
        raise ValueError('source mapping hash mismatch')
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        old = db.execute("SELECT body FROM policy_snapshots WHERE run_id=? AND snapshot_id=?", (run_id, identifier)).fetchone()
        if old:
            if old[0] != body:
                raise ValueError("immutable snapshot identity reused")
            if snapshot['schema_version'] == 'policy-snapshot-v3' and _snapshot_context(db, run_id, identifier) != context:
                raise ValueError('immutable snapshot context changed')
            return identifier
        if _scenario_is_finalized(db, run_id, snapshot):
            raise ValueError('scenario already finalized; use a new run')
        cutoff = snapshot["cutoff"]
        db.execute("INSERT INTO policy_snapshots VALUES (?,?,?,?,?,?)", (run_id, identifier, body,
                   _timestamp(cutoff["observed_at"]).astimezone(timezone.utc).isoformat(timespec="microseconds") if 'observed_at' in cutoff else '',
                   cutoff["sequence"], cutoff["event_id"]))
        db.execute('INSERT INTO policy_snapshot_context VALUES (?,?,?)', (run_id, identifier, canonical_json(context)))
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


def selection_union(snapshots: list[dict], provider: str) -> dict:
    """Successful routing evidence only; failed/pending selections remain gaps."""
    ordered = sorted(snapshots, key=lambda s: (s['snapshot']['cutoff']['sequence'], s['snapshot_id']))
    successful, failed, policy_ids = [], [], set()
    for item in ordered:
        selection = item['lanes'][provider]['selection']
        trigger_id = item['trigger']['id']
        if selection['status'] == 'completed':
            successful.append(trigger_id)
            policy_ids.update(pid for pid, answer in selection['answers'].items() if answer in ('relevant', 'uncertain'))
        else:
            failed.append(trigger_id)
    return {'policy_ids': sorted(policy_ids), 'successful_triggers': successful, 'failed_triggers': failed,
            'coverage_status': 'blocked' if not successful else 'partial' if failed else 'complete'}


def finalize_scenario(db, run_id: str, scenario_id: str, snapshot_ids: list[str], *, trace=None) -> dict:
    """Freeze union provenance once all incremental jobs are terminal."""
    if not _identity(scenario_id) or not snapshot_ids or len(set(snapshot_ids)) != len(snapshot_ids):
        raise ValueError('scenario identity and unique nonempty snapshot IDs required')
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        expected_ref = 'scenario-' + _digest(scenario_id)
        stored = {row['snapshot_id']: json.loads(row['body']) for row in db.execute(
            'SELECT snapshot_id,body FROM policy_snapshots WHERE run_id=?', (run_id,))}
        if any(sid not in stored or stored[sid].get('scenario_ref') != expected_ref for sid in snapshot_ids):
            raise ValueError('snapshot scenario membership mismatch')
        expected_ids = {sid for sid, packet in stored.items() if packet.get('scenario_ref') == expected_ref}
        if set(snapshot_ids) != expected_ids:
            raise ValueError('scenario snapshot set must include every stored snapshot')
        snapshots = [get_snapshot_results(db, run_id, sid) for sid in snapshot_ids]
        if any(job['status'] in ('pending', 'running') for s in snapshots for job in s['jobs']):
            raise ValueError('scenario incremental jobs are not terminal')
        state = {'schema_version': 'policy-scenario-finalization-v3', 'run_id': run_id, 'scenario_id': scenario_id,
                 'status': 'finalized', 'snapshot_ids': [s['snapshot_id'] for s in sorted(snapshots, key=lambda s: (s['snapshot']['cutoff']['sequence'], s['snapshot_id']))],
                 'unions': {provider: selection_union(snapshots, provider) for provider in PROVIDERS}}
        if trace is not None:
            from .data import normalize_trace, derive_trace_triggers, build_trace_snapshot
            trace = normalize_trace(trace)
            if trace['id'] != scenario_id:
                raise ValueError('full trace scenario identity mismatch')
            by_sequence = {event['sequence']: event for event in trace['events']}
            triggers = set(derive_trace_triggers(trace))
            if (len(triggers) != len(snapshot_ids) or
                    {by_sequence[stored[sid]['cutoff']['sequence']]['id'] for sid in snapshot_ids
                     if stored[sid]['cutoff']['sequence'] in by_sequence} != triggers):
                raise ValueError('full trace derived trigger set differs from finalized scenario')
            for sid in snapshot_ids:
                packet = stored[sid]
                registry = {'policies': packet['policies'], 'hash': packet['policy_hash'],
                            'selection_criteria': packet['selection_criteria'], 'assessment_criteria': packet['assessment_criteria']}
                rebuilt = build_trace_snapshot(trace, by_sequence[packet['cutoff']['sequence']]['id'], registry)
                if rebuilt != packet:
                    raise ValueError('full trace evidence prefix differs from finalized scenario')
            state['full_trace_hash'] = _digest(trace)
        state['hash'] = _digest(state)
        old = get_scenario_finalization(db, run_id, scenario_id)
        if old is not None and old != state:
            raise ValueError('immutable scenario finalization changed; use a new run')
        db.execute('INSERT OR IGNORE INTO policy_scenario_finalizations VALUES (?,?,?)', (run_id, scenario_id, canonical_json(state)))
    return state


def get_scenario_finalization(db, run_id: str, scenario_id: str) -> dict | None:
    row = db.execute('SELECT body FROM policy_scenario_finalizations WHERE run_id=? AND scenario_id=?', (run_id, scenario_id)).fetchone()
    return json.loads(row[0]) if row else None


def get_signals_jobs(db, run_id, scenario_id=None):
    query = 'SELECT body FROM policy_signals_jobs WHERE run_id=?'
    params = (run_id,)
    if scenario_id is not None:
        query += ' AND scenario_id=?'
        params += (scenario_id,)
    return [json.loads(row[0]) for row in db.execute(query + ' ORDER BY rowid', params)]


def _save_signals_job(db, job):
    job['execution_status'] = job.get('remote_outcome') or job['status']
    with db:
        db.execute('UPDATE policy_signals_jobs SET status=?,body=? WHERE id=?',
                   (job['status'], canonical_json(job), job['id']))
    return job


def enqueue_signals_jobs(db, run_id, scenario_id, trace, policies, config):
    """Freeze independent retrospective jobs after the incremental scenario lock."""
    from .signals import build_signals_request, build_spans
    from .data import normalize_trace, derive_trace_triggers, build_trace_snapshot
    final = get_scenario_finalization(db, run_id, scenario_id)
    if not final or final['status'] != 'finalized':
        raise ValueError('scenario must be finalized before Signals routing')
    registry = {p['policy_id']: p for p in policies}
    if len(registry) != len(policies):
        raise ValueError('duplicate policy IDs')
    trace = normalize_trace(trace)
    if trace['id'] != scenario_id:
        raise ValueError('Signals trace scenario identity mismatch')
    snapshots = []
    for identifier in final.get('snapshot_ids', []):
        row = db.execute('SELECT body FROM policy_snapshots WHERE run_id=? AND snapshot_id=?', (run_id, identifier)).fetchone()
        if row is None:
            raise ValueError('finalized Signals snapshot missing')
        snapshots.append(json.loads(row[0]))
    triggers = derive_trace_triggers(trace)
    by_sequence = {event['sequence']: event for event in trace['events']}
    full_trace_hash = final.get('full_trace_hash')
    if full_trace_hash is not None and full_trace_hash != _digest(trace):
        raise ValueError('Signals full trace differs from finalized scenario')
    if (not snapshots or len(triggers) != len(snapshots) or
            {by_sequence[event['cutoff']['sequence']]['id'] for event in snapshots if event['cutoff']['sequence'] in by_sequence} != set(triggers) or
            full_trace_hash is None and trace['events'][-1]['sequence'] != max(event['cutoff']['sequence'] for event in snapshots)):
        raise ValueError('Signals trace trigger set or evidence boundary differs from finalized scenario')
    for snapshot in snapshots:
        original_trigger = by_sequence[snapshot['cutoff']['sequence']]['id']
        frozen_registry = {'policies': policies, 'hash': snapshot['policy_hash'],
                           'selection_criteria': snapshot['selection_criteria'], 'assessment_criteria': snapshot['assessment_criteria']}
        rebuilt = build_trace_snapshot(trace, original_trigger, frozen_registry)
        if rebuilt != snapshot:
            raise ValueError('Signals trace evidence or source-policy bundle differs from finalized snapshot')
    with db:
        for selector in PROVIDERS:
            union = final['unions'][selector]
            if not set(union['policy_ids']) <= set(registry):
                raise ValueError('union contains unknown policy IDs')
            old = db.execute('SELECT body FROM policy_signals_jobs WHERE run_id=? AND scenario_id=? AND selector=?',
                             (run_id, scenario_id, selector)).fetchone()
            version = json.loads(old[0])['request']['schema_version'] if old else 'policy-signals-request-v5'
            request = build_signals_request(trace, [registry[pid] for pid in union['policy_ids'] if pid in registry], selector,
                                            contract_version=version)
            if old:
                saved = json.loads(old[0])
                if saved['request']['request_hash'] != request['request_hash'] or saved['finalization_hash'] != final['hash']:
                    raise ValueError('immutable Signals job changed')
                continue
            identifier = _digest([run_id, scenario_id, selector, 'signals'])
            trace_id = str(uuid4())
            spans, mapping = build_spans(trace, trace_id)
            status = ('disabled' if not config.get('enabled') else 'blocked' if union['coverage_status'] == 'blocked'
                      else 'skipped_empty' if not union['policy_ids'] else 'pending')
            job = {'schema_version': 'policy-signals-job-v3', 'id': identifier, 'run_id': run_id,
                   'scenario_id': scenario_id, 'selector': selector, 'lane': selector + '_signals', 'status': status,
                   'coverage_status': union['coverage_status'], 'union': copy.deepcopy(union),
                   'finalization_hash': final['hash'], 'request': request, 'trace_id': trace_id,
                   'trigger_name': spans[0]['name'], 'spans': spans, 'source_map': mapping,
                   'signal_id': config.get('signal_id'), 'signal_version': None,
                   'findings': [], 'raw_events': [], 'server_runs': [], 'execution_origin': config.get('mode', 'live'),
                   'client_submit_at': None, 'client_observed_at': None, 'error': None,
                   'cost': None, 'not_run': status in ('disabled', 'skipped_empty', 'blocked')}
            job.update(execution_status=status, remote_state='not_started', cleanup_state='not_required',
                       next_poll_at=None, slot_owned=False, upload_reserved=False)
            if version == 'policy-signals-request-v5':
                job.update(assessments=[], diagnostics=[])
            db.execute('INSERT INTO policy_signals_jobs VALUES (?,?,?,?,?,?)',
                       (identifier, run_id, scenario_id, selector, status, canonical_json(job)))
    return get_signals_jobs(db, run_id, scenario_id)


def _signals_transition(db, registry, run_id, config, client, job, action, clock=time.time):
    """One bounded transition. Unknown remote effects retain the global Signal lease.

    Restart never repeats a PATCH/POST with uncertain outcome. SQL reconciliation
    uses persisted UUIDs; unresolved ownership blocks reuse of that slot.
    """
    from .signals import normalize_signal_output
    from .policy_cost import estimate_signals_cost
    from .signals_pool import claim_slot, slot_owner, update_owner, reserve_upload, release_slot, signal_ids
    if not _WORKER_LOCK.acquire(blocking=False):
        return None
    try:
        if db.execute("SELECT 1 FROM policy_jobs WHERE status IN ('running','pending')").fetchone():
            return None
        if not job:
            return None
        now = clock()
        def save(status=None, **fields):
            job.update(fields)
            if status:
                job['status'] = status
            return _save_signals_job(db, job)
        def unresolved(reason):
            return save('unresolved', error=reason, client_observed_at=clock())
        if job['status'] == 'unresolved':
            return job
        if config.get('_legacy_deadline') and job.get('deadline_at') is not None and clock() >= job['deadline_at']:
            return unresolved('overall Signals deadline exceeded; remote state retained')
        if job['status'] == 'pending' and job['execution_origin'] == 'mock':
            return save('completed', mock_quality='not_model_accuracy', client_observed_at=now,
                        findings=[], cost=estimate_signals_cost(None))
        if action != 'collect' and (config.get('enabled') is not True or config.get('live_authorized') is not True or job['execution_origin'] != 'live'):
            if job['status'] != 'pending':
                return unresolved('live authorization changed after configuration; remote state retained')
            return save('blocked', error='explicit live Signals authorization required', not_run=True)
        try:
            ids = signal_ids(config)
            signal_id = job.get('signal_id')
            if signal_id and signal_id not in ids:
                raise ValueError('dedicated Signal ID changed')
        except (ValueError, TypeError, AttributeError):
            if job['status'] != 'pending':
                return unresolved('dedicated Signal ID changed after configuration')
            return save('blocked', error='user-supplied dedicated Signal UUID required', not_run=True)
        store_path = db.execute('PRAGMA database_list').fetchone()[2]
        store_path = str(Path(store_path).resolve()) if store_path else config.get('_memory_store', 'memory:' + str(id(db)))
        owner_identity = {'store_path': store_path, 'run_id': run_id, 'job_id': job['id'],
                          'trace_id': job['trace_id'], 'trigger_name': job['trigger_name'],
                          'request_hash': job['request']['request_hash']}
        if job['status'] == 'pending':
            cap = config.get('maximum_runs',0)
            used = registry.execute('SELECT count(*) FROM reservations WHERE store_path=? AND run_id=?', (store_path,run_id)).fetchone()[0]
            if type(cap) is not int or cap <= used:
                return save('blocked',error='Signals run cap invalid or exhausted',not_run=True)
            signal_id = claim_slot(registry, ids, {**owner_identity, 'observed_version': None, 'intent_version': None})
            if signal_id is None:
                return None
            save(signal_id=signal_id, slot_owned=True)
        owner = slot_owner(registry, signal_id)
        if not owner or any(owner.get(k) != v for k, v in owner_identity.items()):
            return unresolved('shared registry ownership missing or changed')
        if owner.get('configuration_intent') and not job.get('configuration_intent'):
            return unresolved('cross-store configuration intent requires reconciliation')
        if job.get('configuration_intent') and owner.get('configuration_intent') != job['configuration_intent']:
            return unresolved('cross-store configuration intent requires reconciliation')
        if job.get('signal_version') is not None and owner.get('signal_version') != job['signal_version']:
            return unresolved('cross-store configuration version requires reconciliation')
        if owner.get('upload_reserved') and job['status'] in ('pending', 'preflight', 'configured'):
            return unresolved('cross-store upload reservation requires reconciliation')
        path = '/v1/signals/' + signal_id
        def remote_request(method, path, body=None):
            bounded = action == 'submit' or config.get('_legacy_deadline')
            if bounded and clock() >= job['deadline_at']:
                raise TimeoutError('overall Signals deadline exceeded')
            result = client.request(method, path, body)
            if bounded and clock() >= job['deadline_at']:
                raise TimeoutError('overall Signals deadline exceeded during request')
            return result
        def safe_inventory(inventory):
            if not isinstance(inventory, list):
                return False
            for peer in inventory:
                if peer.get('id') == signal_id or peer.get('disabled') is True:
                    continue
                owned = slot_owner(registry, peer.get('id'))
                if not owned or not owned.get('configuration_intent') or not owned.get('signal_version'):
                    return False
                if (peer.get('version') != owned['signal_version'] or
                        any(peer.get(k) != v for k, v in owned['configuration_intent'].items()) or
                        peer.get('trigger', {}).get('spanNames') != [owned['trigger_name']] or
                        owned['trigger_name'] == job['trigger_name']):
                    return False
                # Inventory can omit configuration fields; require a full identity
                # read so a known peer never grants permission to an unknown config.
                actual_peer = remote_request('GET', '/v1/signals/' + peer['id'])
                if actual_peer.get('id') != peer['id'] or actual_peer.get('version') != owned['signal_version'] or any(
                        actual_peer.get(k) != v for k,v in owned['configuration_intent'].items()):
                    return False
            return True
        try:
            if job['status'] == 'pending':
                cap = config.get('maximum_runs', 0)
                deadline = config.get('wait_budget_seconds', config.get('deadline_seconds', 900))
                used = registry.execute('SELECT count(*) FROM reservations WHERE store_path=? AND run_id=?', (store_path,run_id)).fetchone()[0]
                if (type(cap) is not int or cap <= used or
                        type(deadline) not in (int, float) or not math.isfinite(deadline) or not 0 < deadline <= 3600):
                    return save('blocked', error='Signals run cap/deadline invalid or exhausted', not_run=True)
                save('preflight', deadline_at=now+deadline)
            if job['status'] == 'preflight':
                inventory = remote_request('GET', '/v1/signals')['signals']
                if not safe_inventory(inventory):
                    return save('blocked', error='other automatic Signals active or inventory unknown', not_run=True)
                signal = remote_request('GET', path)
                if signal.get('id') != signal_id or signal.get('disabled') is not True or type(signal.get('version')) is not int:
                    return save('blocked', error='dedicated Signal must be paused with a known version', not_run=True)
                patch = {'name': job['trigger_name'], 'prompt': job['request']['prompt'],
                         'structuredOutput': job['request']['structuredOutput'], 'trigger': {'type': 'spanName', 'spanNames': [job['trigger_name']]},
                         'filters': [], 'mode': 'realtime', 'sampleRate': None, 'disabled': False}
                update_owner(registry, signal_id, owner_identity, configuration_intent=patch,
                             observed_version=signal['version'], intent_version=signal['version'] + 1)
                save('configure_intent', configuration_intent=patch, prior_signal_version=signal['version'],
                     managed_model=signal.get('model'))
                updated = remote_request('PATCH', path, patch)
                if (updated.get('id') != signal_id or type(updated.get('version')) is not int or
                        updated['version'] != signal['version'] + 1 or
                        any(updated.get(k) != v for k, v in patch.items())):
                    return unresolved('configuration response did not confirm intended version/configuration')
                update_owner(registry, signal_id, owner_identity, signal_version=updated['version'])
                return save('configured', signal_version=updated['version'], managed_model=updated.get('model'), remote_state='configured')
            if job['status'] in ('configure_intent', 'configure_unknown'):
                actual = remote_request('GET', path)
                if (actual.get('id') != signal_id or type(actual.get('version')) is not int or
                        actual['version'] != owner.get('intent_version') or
                        any(actual.get(k) != v for k, v in job['configuration_intent'].items())):
                    return unresolved('unknown PATCH effect could not be reconciled')
                update_owner(registry, signal_id, owner_identity, signal_version=actual['version'])
                return save('configured', signal_version=actual['version'], managed_model=actual.get('model'), remote_state='configured')
            if job['status'] == 'configured':
                if now >= job['deadline_at']:
                    return unresolved('deadline exceeded before upload; configured Signal needs reconciliation')
                # Recheck account safety immediately before the irreversible upload.
                inventory = remote_request('GET', '/v1/signals')['signals']
                actual = remote_request('GET', path)
                if (not safe_inventory(inventory) or actual.get('id') != signal_id or
                        actual.get('version') != job['signal_version'] or
                        any(actual.get(k) != v for k, v in job['configuration_intent'].items())):
                    return unresolved('Signal/account configuration changed before upload')
                try:
                    reserved = reserve_upload(registry, signal_id, owner, config.get('maximum_runs'))
                except ValueError:
                    return unresolved('Signal ownership changed before upload reservation')
                if not reserved:
                    return unresolved('upload cap or prior reservation prevents upload')
                save('upload_intent', client_submit_at=clock(), upload_reserved=True, remote_state='upload_unknown',
                     next_poll_at=clock()+config.get('poll_interval_seconds', 15))
                response = remote_request('POST', '/v1/spans', job['spans'])
                expected = {(s['traceId'], s['spanId']) for s in job['spans']}
                if not isinstance(response, list) or {(s.get('traceId'), s.get('spanId')) for s in response} != expected:
                    return save('upload_unknown', error='upload acknowledgement incomplete')
                return save('observing', remote_state='observing')
            if action == 'collect' and job['status'] in ('upload_intent', 'upload_unknown', 'observing', 'awaiting_result'):
                save(next_poll_at=clock()+config.get('poll_interval_seconds',15))
                def query(table):
                    # UUIDs are parsed locally; table names are internal constants.
                    trace_id = str(UUID(job['trace_id']))
                    return remote_request('POST', '/v1/sql/query', {'query':
                        f"SELECT * FROM {table} WHERE trace_id = '{trace_id}' AND signal_id = '{signal_id}' LIMIT 1000"})['data']
                runs = query('signal_runs')
                if not isinstance(runs, list) or any(r.get('trace_id') != job['trace_id'] or r.get('signal_id') != signal_id for r in runs):
                    return unresolved('SQL returned an invalid remote run identity')
                save(server_runs=runs, client_observed_at=clock())
                if len(runs) > 1 or any(r.get('signal_version') != job['signal_version'] for r in runs):
                    return unresolved('unexpected duplicate run or Signal version mismatch')
                if not runs or runs[0].get('status') in ('PENDING', 'PROCESSING'):
                    return save('awaiting_result' if now >= job['deadline_at'] else 'observing',
                                remote_state='observing', next_poll_at=clock()+config.get('poll_interval_seconds',15))
                remote = runs[0]
                if remote.get('status') not in ('COMPLETED', 'FAILED'):
                    return unresolved('unknown server status')
                if not _identity(remote.get('run_id')):
                    return unresolved('terminal remote run identity missing or invalid')
                events = query('signal_events') if remote['status'] == 'COMPLETED' else []
                if not isinstance(events, list) or len(events) >= 1000 or any(
                        e.get('trace_id') != job['trace_id'] or e.get('signal_id') != signal_id or
                        e.get('run_id') != remote.get('run_id') or e.get('signal_version') != job['signal_version'] for e in events):
                    return unresolved('SQL returned an invalid event identity')
                save('pause_intent', remote_outcome='completed' if remote['status'] == 'COMPLETED' else 'failed',
                     remote_state=remote['status'].lower(), cleanup_state='pending',
                     **({'raw_events': copy.deepcopy(events)} if job['request']['schema_version'] != 'policy-signals-request-v3' else {}),
                     **(dict(findings=[], assessments=[], diagnostics=[])
                        if remote['status'] == 'FAILED' and job['request']['schema_version'] == 'policy-signals-request-v5'
                        else normalize_signal_output(events, job['source_map'], job['request']['policy_ids'],
                            contract_version=job['request']['schema_version'], event_aliases=job['request'].get('event_aliases'))),
                     cost=estimate_signals_cost(remote, config.get('rate_card'), job.get('managed_model')),
                     server_completed_at=remote.get('updated_at'), error=remote.get('error_message'))
                update_owner(registry, signal_id, owner_identity, remote_outcome=job['remote_outcome'])
                return job
            if action == 'cleanup' and job['status'] in ('pause_intent', 'pause_unknown'):
                actual = remote_request('GET', path)
                expected = {**job['configuration_intent'], 'disabled': True}
                def released(paused):
                    if (paused.get('id') != signal_id or type(paused.get('version')) is not int or
                            paused['version'] <= job['signal_version'] or any(paused.get(k) != v for k,v in expected.items())):
                        return unresolved('pause acknowledgement invalid or unrelated configuration')
                    update_owner(registry, signal_id, owner_identity, paused_version=paused['version'])
                    # Persist terminal local state before freeing the slot. A crash
                    # here conservatively retains ownership for cleanup recovery.
                    save(job['remote_outcome'], paused_signal_version=paused['version'], cleanup_state='confirmed', slot_owned=False)
                    release_slot(registry, signal_id, job['id'], paused['version'])
                    return job
                if actual.get('disabled') is True and all(actual.get(k) == v for k, v in expected.items()):
                    return released(actual)
                if actual.get('id') != signal_id or actual.get('version') != job['signal_version'] or any(actual.get(k) != v for k, v in job['configuration_intent'].items()):
                    return unresolved('Signal changed before safe pause')
                if job['status'] == 'pause_unknown' or owner.get('pause_intent'):
                    return unresolved('unknown pause effect; no repeated PATCH')
                update_owner(registry, signal_id, owner_identity, pause_intent=True)
                save('pause_unknown', cleanup_state='pause_intent')
                paused = remote_request('PATCH', path, {'disabled': True})
                if paused.get('disabled') is not True:
                    return unresolved('pause acknowledgement invalid')
                return released(paused)
        except Exception as error:
            # Persist bounded, credential-free diagnostics; never record transport error bodies.
            status = {'configure_intent': 'configure_unknown', 'upload_intent': 'upload_unknown',
                      'pause_intent': 'pause_unknown'}.get(job['status'], job['status'])
            if (action == 'submit' or config.get('_legacy_deadline')) and job.get('deadline_at') is not None and clock() >= job['deadline_at']:
                return unresolved('poll/reconciliation deadline exceeded after transport failure')
            return save(status, error='transport_or_schema_error:' + type(error).__name__, client_observed_at=clock())
        return job
    finally:
        _WORKER_LOCK.release()


def submit_next_signals(db, registry, run_id, config, client, clock=time.time):
    """Configure or upload one job. Slot exhaustion leaves pending jobs pending."""
    from .signals_pool import signal_ids
    signal_ids(config)
    jobs = get_signals_jobs(db, run_id)
    store_path = db.execute('PRAGMA database_list').fetchone()[2]
    store_path = str(Path(store_path).resolve()) if store_path else config.get('_memory_store', 'memory:' + str(id(db)))
    # Seed known legacy uploads into the same conservative reservation ledger.
    with registry:
        registry.executemany('INSERT OR IGNORE INTO reservations VALUES (?,?,?)',
                             [(store_path,run_id,j['id']) for j in jobs if j.get('client_submit_at') is not None])
    job = next((j for j in jobs if j['status'] in ('preflight','configure_intent','configure_unknown','configured')), None)
    job = job or next((j for j in jobs if j['status'] == 'pending'), None)
    return _signals_transition(db, registry, run_id, config, client, job, 'submit', clock) if job else None


def collect_due_signals(db, registry, run_id, config, client, clock=time.time):
    """Read-only remote collection for every due job, including overdue jobs."""
    jobs = [j for j in get_signals_jobs(db, run_id) if j['status'] in
            ('upload_intent','upload_unknown','observing','awaiting_result') and j.get('next_poll_at',0) <= clock()]
    return [result for j in sorted(jobs, key=lambda j: j.get('next_poll_at',0))
            if (result := _signals_transition(db, registry, run_id, config, client, j, 'collect', clock)) is not None]


def cleanup_signals(db, registry, run_id, config, client, clock=time.time):
    """Pause only the matching owned configuration with terminal remote evidence."""
    from .signals_pool import slot_owner, release_slot
    results = []
    for job in get_signals_jobs(db, run_id):
        if job.get('cleanup_state') == 'confirmed' and job['status'] in ('completed','failed'):
            owner = slot_owner(registry, job.get('signal_id'))
            if owner and owner.get('store_path') == str(Path(db.execute('PRAGMA database_list').fetchone()[2]).resolve()) and owner['job_id'] == job['id']:
                release_slot(registry, job['signal_id'], job['id'], job['paused_signal_version'])
        elif job['status'] in ('pause_intent','pause_unknown'):
            result = _signals_transition(db, registry, run_id, config, client, job, 'cleanup', clock)
            if result: results.append(result)
    return results


def run_next_signals(db, run_id, config, client, clock=time.time):
    """Compatibility scheduler over the same independent lifecycle transitions."""
    from .signals_pool import open_registry, DEFAULT_REGISTRY
    config = dict(config)
    # Archived callers used a short hard deadline; preserve those status reads.
    config['_legacy_deadline'] = 'deadline_seconds' in config and 'wait_budget_seconds' not in config
    if config['_legacy_deadline']:
        config.setdefault('poll_interval_seconds', 0)
    registry = open_registry(config.get('registry_path', DEFAULT_REGISTRY))
    try:
        pending_cleanup = cleanup_signals(db, registry, run_id, config, client, clock)
        if pending_cleanup: return pending_cleanup[0]
        collected = collect_due_signals(db, registry, run_id, config, client, clock)
        if collected:
            cleaned = cleanup_signals(db, registry, run_id, config, client, clock)
            return cleaned[0] if cleaned else collected[0]
        try:
            result = submit_next_signals(db, registry, run_id, config, client, clock)
            if result is None and config['_legacy_deadline']:
                return next((j for j in get_signals_jobs(db,run_id) if j['status'] == 'unresolved'), None)
            return result
        except ValueError:
            job = next((j for j in get_signals_jobs(db, run_id) if j['status'] == 'pending'), None)
            if job:
                job.update(status='blocked', error='user-supplied dedicated Signal UUID required', not_run=True)
                return _save_signals_job(db, job)
            raise
    finally:
        registry.close()


def _emit_findings(db, row, snapshot, lane, result):
    scope = _case_scope(snapshot)
    if snapshot['schema_version'] == 'policy-snapshot-v3':
        scope['scenario_id'] = _snapshot_context(db, row['run_id'], row['snapshot_id']).get('scenario_id') or row['snapshot_id']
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
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM policy_jobs WHERE run_id=? AND id=?", (run_id, job_id)).fetchone()
        if row is None or row["status"] not in ("interrupted", "failed"):
            raise ValueError("only an interrupted or failed job can be explicitly resumed")
        snapshot = json.loads(db.execute('SELECT body FROM policy_snapshots WHERE run_id=? AND snapshot_id=?',
                                        (run_id, row['snapshot_id'])).fetchone()[0])
        if _scenario_is_finalized(db, run_id, snapshot):
            raise ValueError('scenario already finalized; use a new run')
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
    context = _snapshot_context(db, run_id, snapshot_id) if packet['schema_version'] == 'policy-snapshot-v3' else {}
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
        return _timestamp(cutoff['observed_at']) if 'observed_at' in cutoff else '', cutoff["sequence"], cutoff["event_id"]

    history = []
    for row in db.execute("SELECT f.body,s.body AS snapshot,r.revision FROM policy_findings f JOIN policy_snapshots s "
                          "ON f.run_id=s.run_id AND f.snapshot_id=s.snapshot_id JOIN policy_snapshot_revisions r "
                          "ON r.run_id=s.run_id AND r.snapshot_id=s.snapshot_id WHERE f.run_id=? AND r.revision<=? "
                          "ORDER BY s.observed_at,s.sequence,s.trigger_id,f.provider,f.id", (run_id, revision)):
        original = json.loads(row["snapshot"])
        if original['schema_version'] != packet['schema_version']:
            continue
        if packet['schema_version'] == 'policy-snapshot-v3':
            original_context = _snapshot_context(db, run_id, json.loads(row['body'])['snapshot_id'])
            if (context.get('scenario_id') is None or original_context.get('scenario_id') != context['scenario_id']) and original['hash'] != packet['hash']:
                continue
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
    result = {"run_id": run_id, "snapshot_id": snapshot_id, "snapshot_revision": revision, "snapshot": packet,
            "trigger": packet["trigger"], "source_map_ref": packet["source_map_ref"], "lanes": lanes,
            "jobs": [_job_view(db, r) for r in db.execute("SELECT * FROM policy_jobs WHERE run_id=? AND snapshot_id=? ORDER BY stage DESC,provider DESC", (run_id, snapshot_id))],
            "findings": findings, "history": history, "verified_legal_judgment": False}
    if packet['schema_version'] == 'policy-snapshot-v3':
        result.update(context)
    return result
